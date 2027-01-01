"""Confirmation and cap on hosted paths, one model resolver, gate floor."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sds_core.a2a.app import A2AServer
from sds_core.a2a.rpc_errors import A2ARpcError
from sds_core.a2a.rpc_service import (
    RpcService,
    _snapshot_files_for_app_run,
    _validate_model_and_caps,
)
from sds_core.runtime.models.hosted_settings import (
    resolve_configured_model_host,
    resolve_configured_model_name,
)
from sds_core.runtime.spend.budget import (
    BudgetModelWrapper,
    RunSpendTracker,
)
from tests.agent_replies import AgentModel
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401
from tests.test_export import TestExport, _reply_json, _wait_run_done
from tests.test_review_and_files import _make_pdf_bytes, _sds_page
from tests.test_run_budget import _ScriptedPricedModel


class _Hosted(AgentModel):
    is_hosted = True

    def check_ready(self, **_kwargs: Any) -> None:
        return


def _quiet(func: Any, *args: Any) -> tuple[int, str]:
    err = io.StringIO()
    with redirect_stderr(err), redirect_stdout(err):
        try:
            code = func(*args)
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, err.getvalue()


class TestHostedNeedsConfirmationAndCap(unittest.TestCase):


    def test_a2a_needs_a_cap_for_any_hosted_model(self) -> None:
        model = _Hosted(replies=[])
        with self.assertRaisesRegex(A2ARpcError, "No spending cap"):
            _validate_model_and_caps(model, confirm=True, budget_usd=None)
        with self.assertRaisesRegex(A2ARpcError, "confirm"):
            _validate_model_and_caps(model, confirm=False, budget_usd=1.0)
    def test_a2a_ignores_no_cap_and_wants_a_budget(self) -> None:
        params = {"message": {"messageId": "m", "role": "ROLE_USER",
                              "parts": [{"data": {"files": ["a.pdf"], "confirm": True, "no_cap": True}}]}}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.pdf").write_bytes(_make_pdf_bytes([_sds_page("Alpha")]))
            server = A2AServer(host="127.0.0.1", port=0, input_dir=tmp, runs_dir=Path(tmp) / "runs",
                               token="made-up-token", model_factory=lambda: _Hosted(replies=[]))
            with self.assertRaisesRegex(A2ARpcError, "No spending cap"):
                RpcService(server).send_message(params, 1)


    def test_a2a_snapshot_keeps_two_files_with_the_same_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sources = []
            for folder, body in (("a", b"one"), ("b", b"two")):
                (root / folder).mkdir()
                (root / folder / "same.pdf").write_bytes(body)
                sources.append(root / folder / "same.pdf")
            copied, records = _snapshot_files_for_app_run(sources, root / "run")
            self.assertEqual([p.read_bytes() for p in copied], [b"one", b"two"])
            self.assertEqual(len({r["rel_input_path"] for r in records}), 2)

    def test_app_start_needs_a_cap_or_an_explicit_no_cap(self) -> None:
        app_case = TestExport()
        self.addCleanup(app_case.doCleanups)
        replies = [_reply_json("Alpha")]
        app, alice, bob = app_case._setup_app(lambda: _Hosted(replies=list(replies)))
        app.state.store.set_role("alice", "admin")
        for path in ("/api/batches/x/run", "/api/runs/x/resume", "/api/runs/x/retry-failed",
                     "/api/runs/x/files/y/rerun", "/api/records/x/lesson", "/api/records/x/matching/compare"):
            user = bob.request("POST", path, json_body={"confirm": True, "no_cap": True} if "matching" not in path
                               else {"no_cap": True})
            self.assertEqual(user.status_code, 403, (path, user.text))
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        content = _make_pdf_bytes([_sds_page("Alpha")])
        alice.request("POST", f"/api/batches/{batch}/files", files=[("files", ("a.pdf", content, "application/pdf"))])
        refused = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True})
        self.assertEqual(refused.status_code, 400, refused.text)
        self.assertIn("No spending cap", refused.json()["detail"])
        started = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True, "no_cap": True})
        self.assertEqual(started.status_code, 202, started.text)
        run_id = started.json()["run_id"]
        _wait_run_done(alice, run_id)
        self.assertTrue(alice.request("GET", f"/api/runs/{run_id}").json()["needs_no_cap"])
        for action in ("resume", "retry-failed"):
            again = alice.request("POST", f"/api/runs/{run_id}/{action}", json_body={"confirm": True})
            self.assertIn("No spending cap", again.json()["detail"], again.text)


class TestOneModelResolver(unittest.TestCase):
    def test_saved_profile_and_gemini_default_decide_name_and_host(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text(
                "GEMINI_MODEL_NAME=g-model\nHOSTED_MODEL_NAME=q-model\n"
                "GEMINI_BASE_URL=https://g.example.test/v1\nHOSTED_BASE_URL=https://q.example.test/v1\n",
                encoding="utf-8",
            )
            names = ("HOSTED_PROFILE", "GEMINI_MODEL_NAME", "HOSTED_MODEL_NAME", "GEMINI_BASE_URL", "HOSTED_BASE_URL")
            clean = {k: v for k, v in os.environ.items() if k not in names}
            with patch.dict(os.environ, clean, clear=True):
                self.assertEqual(resolve_configured_model_name(env), "g-model")
                self.assertEqual(resolve_configured_model_name(env, profile="groq"), "q-model")
                self.assertEqual(resolve_configured_model_host(env), "g.example.test")
                self.assertEqual(resolve_configured_model_host(env, profile="groq"), "q.example.test")


class TestSpendRecords(unittest.TestCase):
    def test_one_retry_then_success_is_two_rows_one_per_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model = _ScriptedPricedModel([{"text": "{}", "input_tokens": 10, "output_tokens": 5, "transient_retry": True}])
            tracker = RunSpendTracker(run_dir=Path(tmp), model_name=model.model_name, budget_usd=5.0)
            BudgetModelWrapper(model, tracker).generate([{"role": "user", "content": "hi"}])
            rows = json.loads((Path(tmp) / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertEqual([r["outcome"] for r in rows], ["transient_retry", "ok"])


if __name__ == "__main__":
    unittest.main()
