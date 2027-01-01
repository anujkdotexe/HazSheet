"""Tests for per-run USD/INR spending stop across pipeline paths and app API."""

from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import anyio
import httpx
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.runtime.model import ModelResponse, ModelTimeoutError
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.spend.budget import BudgetExceededError
from tests.agent_replies import AgentModel, submit_reply


def _make_sds_pdf(product_name: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 740, "SAFETY DATA SHEET")
    c.drawString(72, 720, "Section 1: Identification")
    c.drawString(72, 560, "Section 2: Hazards identification")
    c.drawString(72, 540, "Section 3: Composition")
    c.drawString(72, 700, f"Product name: {product_name}")
    c.drawString(72, 680, "Supplier: Example Chem Ltd")
    c.drawString(72, 660, "Revision date: 2026-01-15")
    c.drawString(72, 640, "English")
    c.drawString(72, 620, "Section 15: Regulatory information")
    c.drawString(72, 600, "OSHA 29 CFR 1910.1200 (United States)")
    c.showPage()
    c.save()
    return buf.getvalue()


def _valid_reply_json(title: str, quote: str, *, clearable_jurisdiction: bool = False) -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {
                "value": title,
                "as_written": title,
                "page": 1,
                "quote": quote,
                "basis": "explicit",
            },
            "manufacturers": [],
            "suppliers": [
                {
                    "value": "Example Chem Ltd",
                    "as_written": "Example Chem Ltd",
                    "page": 1,
                    "quote": "Supplier: Example Chem Ltd",
                    "basis": "explicit",
                }
            ],
            "languages": [
                {
                    "value": "English",
                    "as_written": "English",
                    "page": 1,
                    "quote": "English",
                    "basis": "explicit",
                }
            ],
            "jurisdiction": {
                "value": "United States",
                "as_written": "United States",
                "page": 1,
                "quote": (
                    "Section 15: Regulatory information"
                    if clearable_jurisdiction
                    else "OSHA 29 CFR 1910.1200 (United States)"
                ),
                "basis": "explicit",
            },
            "jurisdiction_source": "section15_or_top",
            "revision_date": {
                "value": "2026-01-15",
                "as_written": "2026-01-15",
                "page": 1,
                "quote": "Revision date: 2026-01-15",
                "basis": "explicit",
            },
            "version_number": {
                "value": None,
                "as_written": None,
                "page": None,
                "quote": None,
                "basis": "explicit",
            },
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": [],
        }
    )


def _check_draft(reply: str) -> str:
    """The agent checking a draft of the record instead of submitting it."""
    return json.dumps({**json.loads(submit_reply(reply)), "tool": "check_draft"})


class _ScriptedPricedModel(AgentModel):
    """Fake model using a priced model_name and scripted responses/failures/thinking tokens."""

    def __init__(
        self,
        steps: list[dict[str, Any]],
        *,
        model_name: str = "gemini-3.8-flash",
    ) -> None:
        super().__init__(replies=[], model_name=model_name)
        self._steps = list(steps)
        self.calls_made = 0

    def generate(self, messages: list[dict[str, Any]], **_kwargs: Any) -> ModelResponse:
        self.calls_made += 1
        step = self._steps.pop(0)
        if step.get("transient_retry"):
            hook = getattr(self, "transient_retry_hook", None)
            if hook is not None:
                hook(1, 3, "HTTP 503", 0.0)
        if "raise" in step:
            raise step["raise"]
        return ModelResponse(
            text=submit_reply(str(step["text"])),
            input_tokens=step.get("input_tokens"),
            output_tokens=step.get("output_tokens"),
            thinking_tokens=step.get("thinking_tokens"),
            model_name=self.model_name,
        )


class _AppClient:
    def __init__(self, app: object) -> None:
        self._app = app
        self._cookies: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, object] | None = None,
        files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
    ) -> httpx.Response:
        async def _send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://127.0.0.1:8000",
                cookies=self._cookies,
            ) as client:
                resp = await client.request(method, path, json=json_body, files=files)
                for k, v in resp.cookies.items():
                    self._cookies[k] = v
                return resp

        return anyio.run(_send)

    def sign_in(self, user_id: str, password: str) -> None:
        resp = self.request("POST", "/api/session", json_body={"user_id": user_id, "password": password})
        if resp.status_code != 200:
            raise AssertionError(f"Sign-in failed: {resp.status_code} {resp.text}")


class TestRunBudget(unittest.TestCase):
    def test_budget_validation_and_unlisted_model_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = tdir / "a.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))
            priced = _ScriptedPricedModel([{"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 100, "output_tokens": 50}])
            unlisted = _ScriptedPricedModel([], model_name="unlisted-model-xyz")

            for bad_budget in (0, 0.0, -5.0, "abc", True):
                with self.assertRaises((ValueError, TypeError)):
                    run_extraction([p1], priced, run_dir=tdir / "r_bad", budget_usd=bad_budget)  # type: ignore[arg-type]

            with self.assertRaises(ValueError):
                run_extraction([p1], unlisted, run_dir=tdir / "r_unlisted", budget_usd=1.0)

            self.assertEqual(priced.calls_made, 0)
            self.assertEqual(unlisted.calls_made, 0)

            # With no budget set, unlisted model runs normally.
            unlisted_ok = _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 100, "output_tokens": 50},
                ],
                model_name="unlisted-model-xyz",
            )
            recs = run_extraction(
                [p1],
                unlisted_ok,
                db_path=tdir / "r_ok" / "state.sqlite",
                run_dir=tdir / "r_ok",
            )
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["status"], "Ready")

    def test_budget_stop_mid_file_keeps_the_checked_draft_in_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = tdir / "f1.pdf"
            p2 = tdir / "f2.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))
            p2.write_bytes(_make_sds_pdf("Beta"))
            model = _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 4000, "output_tokens": 1000, "thinking_tokens": 2000},
                    {"text": _check_draft(_valid_reply_json("Beta", "Product name: Beta")), "input_tokens": 8000, "output_tokens": 2000},
                ]
            )
            run_dir = tdir / "run_mid"
            recs = run_extraction(
                [p1, p2],
                model,
                db_path=run_dir / "state.sqlite",
                run_dir=run_dir,
                run_id="run_mid",
                budget_usd=0.038,
            )
            self.assertEqual(model.calls_made, 2)
            self.assertIn(recs[0]["status"], ("Ready", "Needs Review"))
            # D4: the paid work on file 2 is kept in review, never Ready, with what stopped it named.
            self.assertEqual(recs[1]["status"], "Needs Review")
            self.assertIn("The spending limit ended the work", recs[1]["review_reasons"])
            self.assertEqual(recs[1]["title"]["value"], "Beta")

            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["budget_stopped"])
            self.assertFalse(summary["stopped_early"])
            calls_usage = json.loads((run_dir / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(len(calls_usage), 2)

    def test_budget_stops_between_the_agents_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = tdir / "steps.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))
            read = json.dumps({"tool": "get_pages", "pages": [1], "reason": "need details"})
            model = _ScriptedPricedModel(
                [
                    {"text": read, "input_tokens": 10000, "output_tokens": 3000},
                    {"text": read, "input_tokens": 10000, "output_tokens": 3000},
                ]
            )
            run_dir = tdir / "run_steps"
            recs = run_extraction(
                [p1],
                model,
                db_path=run_dir / "state.sqlite",
                run_dir=run_dir,
                run_id="run_steps",
                budget_usd=0.020,
            )
            self.assertEqual(model.calls_made, 1)
            self.assertEqual(recs[0]["status"], "Not Done")
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["budget_stopped"])

    # The size of each request is fixed here: the caps below are about what was spent, not how long the prompt is.
    @mock.patch("sds_core.runtime.spend.budget.estimate_prompt_tokens", return_value=2000)
    def test_thinking_retries_transient_errors_counted_and_resume_with_higher_budget(self, _estimate) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = tdir / "f1.pdf"
            p2 = tdir / "f2.pdf"
            p3 = tdir / "f3.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))
            p2.write_bytes(_make_sds_pdf("Beta"))
            p3.write_bytes(_make_sds_pdf("Gamma"))

            run_dir = tdir / "run_res"
            m1 = _ScriptedPricedModel(
                [
                    {"text": "not json", "input_tokens": 2000, "output_tokens": 500, "thinking_tokens": 500, "transient_retry": True},
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 2000, "output_tokens": 500},
                    {"raise": ModelTimeoutError(limit_kind="total", limit_seconds=1.0, partial_text="", output_tokens=0, elapsed_seconds=1.0)},
                    {"text": _valid_reply_json("Gamma", "Product name: Gamma"), "input_tokens": 2000, "output_tokens": 500},
                ]
            )
            # File 1: call1 ($0.00525) + transient_retry (~$0.0067) + call2 ($0.003375) = ~$0.0153
            # File 2: timeout error (~$0.0067) -> total ~$0.0220 -> File 3 blocked by budget_usd=0.033!
            recs1 = run_extraction(
                [p1, p2, p3],
                m1,
                db_path=run_dir / "state.sqlite",
                run_dir=run_dir,
                run_id="run_res",
                budget_usd=0.033,
            )
            self.assertEqual(recs1[0]["status"], "Ready")
            self.assertEqual(recs1[1]["status"], "Failed")
            self.assertEqual(recs1[2]["status"], "Not Done")
            calls1 = json.loads((run_dir / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertTrue(any(c.get("estimated") for c in calls1))
            spent1 = sum(float(c["cost_usd"]) for c in calls1)

            # Resuming with budget <= spent1 must be refused before any call!
            m_low = _ScriptedPricedModel([])
            with self.assertRaises(BudgetExceededError):
                run_extraction(
                    [p1, p2, p3],
                    m_low,
                    db_path=run_dir / "state.sqlite",
                    run_dir=run_dir,
                    run_id="run_res",
                    budget_usd=spent1,
                )
            self.assertEqual(m_low.calls_made, 0)

            # Resume with higher budget -> File 1 skipped, File 2 & File 3 complete, total spend = sum of all calls.
            m2 = _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Beta", "Product name: Beta"), "input_tokens": 2000, "output_tokens": 500},
                    {"text": _valid_reply_json("Gamma", "Product name: Gamma"), "input_tokens": 2000, "output_tokens": 500},
                ]
            )
            recs2 = run_extraction(
                [p1, p2, p3],
                m2,
                db_path=run_dir / "state.sqlite",
                run_dir=run_dir,
                run_id="run_res",
                budget_usd=1.0,
            )
            self.assertEqual(m2.calls_made, 2)
            self.assertEqual([r["status"] for r in recs2], ["Ready", "Ready", "Ready"])
            calls2 = json.loads((run_dir / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(len(calls2), len(calls1) + 2)
            summary2 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(summary2["spend_usd"], sum(float(c["cost_usd"]) for c in calls2), places=9)

    def test_app_budget_start_resume_and_spend_usd_inr(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        data_dir = Path(tmp) / "app_data"
        settings = AppSettings(data_dir=data_dir)
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.close()

        phase = [1]

        def _factory() -> _ScriptedPricedModel:
            if phase[0] == 1:
                return _ScriptedPricedModel(
                    [
                        {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 10000, "output_tokens": 4000},
                    ]
                )
            return _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Beta", "Product name: Beta"), "input_tokens": 2000, "output_tokens": 500},
                ]
            )

        app = create_app(settings=settings, model_factory=_factory)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")

        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b1}/files",
            files=[
                ("files", ("f1.pdf", _make_sds_pdf("Alpha"), "application/pdf")),
                ("files", ("f2.pdf", _make_sds_pdf("Beta"), "application/pdf")),
            ],
        )

        # Invalid budgets rejected (400 / 422).
        for bad in (0, -1.0, "abc", True):
            r_bad = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True, "budget_usd": bad})
            self.assertIn(r_bad.status_code, (400, 422))

        start = alice.request("POST", f"/api/batches/{b1}/run", json_body={"confirm": True, "budget_usd": 0.026})
        self.assertEqual(start.status_code, 202, start.text)
        run_id = start.json()["run_id"]

        deadline = time.monotonic() + 15.0
        stopped: dict[str, Any] = {}
        while time.monotonic() < deadline:
            r = alice.request("GET", f"/api/runs/{run_id}").json()
            if r["status"] != "running":
                stopped = r
                break
            time.sleep(0.05)
        self.assertEqual(stopped["status"], "stopped")
        self.assertIn("spend", stopped["message"].lower())
        self.assertGreater(stopped["spend_usd"], 0.0)
        self.assertGreater(stopped["spend_inr"], 0.0)
        self.assertAlmostEqual(stopped["budget_usd"], 0.026)
        self.assertGreater(stopped["budget_inr"], 0.0)

        # Resume with already-used-up budget -> refused before starting!
        r_low = alice.request(
            "POST",
            f"/api/runs/{run_id}/resume",
            json_body={"confirm": True, "budget_usd": stopped["spend_usd"]},
        )
        self.assertIn(r_low.status_code, (400, 409))

        # Resume with higher budget -> finishes f2.pdf.
        phase[0] = 2
        r_res = alice.request(
            "POST",
            f"/api/runs/{run_id}/resume",
            json_body={"confirm": True, "budget_usd": 1.0},
        )
        self.assertEqual(r_res.status_code, 202, r_res.text)
        deadline = time.monotonic() + 15.0
        final: dict[str, Any] = {}
        while time.monotonic() < deadline:
            r = alice.request("GET", f"/api/runs/{run_id}").json()
            if r["status"] != "running":
                final = r
                break
            time.sleep(0.05)
        self.assertEqual(final["status"], "finished")
        self.assertGreater(final["spend_usd"], stopped["spend_usd"])

    def test_no_budget_records_calls_and_unlisted_model_reports_unknown(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        if True:
            tdir = Path(tmp)
            p1 = tdir / "nb.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))

            # 1) Priced model without budget_usd still records calls_usage.json & spend_usd.
            run_dir = tdir / "run_nobudget"
            m1 = _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 5000, "output_tokens": 1000},
                ]
            )
            recs = run_extraction(
                [p1],
                m1,
                db_path=run_dir / "state.sqlite",
                run_dir=run_dir,
                run_id="run_nb",
                budget_usd=None,
            )
            self.assertEqual(recs[0]["status"], "Ready")
            calls = json.loads((run_dir / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(len(calls), 1)
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertGreater(summary["spend_usd"], 0.0)
            self.assertGreater(summary["spend_inr"], 0.0)

            # Later resume with budget below already-spent must refuse before any call.
            m_res = _ScriptedPricedModel([])
            with self.assertRaises(BudgetExceededError):
                run_extraction(
                    [p1],
                    m_res,
                    db_path=run_dir / "state.sqlite",
                    run_dir=run_dir,
                    run_id="run_nb",
                    budget_usd=summary["spend_usd"] * 0.5,
                )
            self.assertEqual(m_res.calls_made, 0)

            # 2) Unlisted model without budget records tokens with null cost and app reports "unknown".
            data_dir = tdir / "app_data"
            settings = AppSettings(data_dir=data_dir)
            store = AppStore(settings.data_dir / "app.sqlite")
            store.set_password("alice", "AlicePass123!")
            store.close()
            app = create_app(
                settings=settings,
                model_factory=lambda: _ScriptedPricedModel(
                    [
                        {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 120, "output_tokens": 45},
                    ],
                    model_name="unlisted-custom-model",
                ),
            )
            self.addCleanup(app.state.store.close)
            self.addCleanup(app.state.run_manager.join_all)
            client = _AppClient(app)
            client.sign_in("alice", "AlicePass123!")
            b_id = client.request("POST", "/api/batches").json()["batch_id"]
            up = client.request(
                "POST",
                f"/api/batches/{b_id}/files",
                files=[("files", ("a.pdf", _make_sds_pdf("Alpha"), "application/pdf"))],
            )
            self.assertEqual(up.status_code, 201, up.text)
            start = client.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True})
            self.assertEqual(start.status_code, 202, start.text)
            app_run_id = start.json()["run_id"]
            deadline = time.monotonic() + 15.0
            final: dict[str, Any] = {}
            while time.monotonic() < deadline:
                r = client.request("GET", f"/api/runs/{app_run_id}").json()
                if r["status"] != "running":
                    final = r
                    break
                time.sleep(0.05)
            self.assertEqual(final["status"], "finished")
            self.assertEqual(final["spend_usd"], "unknown")
            self.assertEqual(final["spend_inr"], "unknown")

            app_calls = json.loads((settings.data_dir / "runs" / app_run_id / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(len(app_calls), 1)
            self.assertEqual(app_calls[0]["prompt_tokens"], 120)
            self.assertEqual(app_calls[0]["completion_tokens"], 45)
            self.assertIsNone(app_calls[0]["cost_usd"])
            app_summary = json.loads((settings.data_dir / "runs" / app_run_id / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(app_summary["spend_usd"], "unknown")
            self.assertEqual(app_summary["spend_inr"], "unknown")

    def test_cli_resume_used_up_budget_exits_cleanly_without_traceback(self) -> None:
        import io
        from contextlib import redirect_stderr
        from unittest.mock import patch

        from sds_core.runtime import runner
        from sds_core.runtime.store.state import StateStore

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = tdir / "cli.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))
            run_dir = tdir / "cli_run"
            m1 = _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 10000, "output_tokens": 3000},
                ]
            )
            run_extraction(
                [p1],
                m1,
                db_path=run_dir / "state.sqlite",
                run_dir=run_dir,
                run_id="cli_run",
                budget_usd=None,
            )

            m_resume = _ScriptedPricedModel([])
            err_buf = io.StringIO()
            with (
                patch.object(runner, "build_model_from_cli_args", return_value=m_resume),
                redirect_stderr(err_buf),
            ):
                    rc = runner.main(
                        [
                            str(p1),
                            "--model",
                            "local",
                            "--run-id",
                            "cli_run",
                            "--run-dir",
                            str(run_dir),
                            "--db",
                            str(run_dir / "state.sqlite"),
                            "--budget-usd",
                            "0.001",
                        ]
                    )
            self.assertNotEqual(rc, 0)
            self.assertEqual(m_resume.calls_made, 0)
            err_text = err_buf.getvalue()
            self.assertIn("Spending limit reached", err_text)
            self.assertNotIn("Traceback", err_text)
            with StateStore(run_dir / "state.sqlite") as st:
                sess = st.get_session("cli_run")
                self.assertIsNotNone(sess)
                self.assertEqual(sess["status"], "finished")

    def test_model_transient_retry_hook_restored_after_run_and_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = tdir / "h1.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))
            orig_calls: list[int] = []

            def orig_hook(retry_n: int, max_retries: int, reason: str, wait_s: float) -> None:
                orig_calls.append(retry_n)

            model = _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 100, "output_tokens": 50},
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 100, "output_tokens": 50, "transient_retry": True},
                ]
            )
            model.transient_retry_hook = orig_hook

            r1_dir = tdir / "r1"
            run_extraction([p1], model, db_path=r1_dir / "state.sqlite", run_dir=r1_dir, run_id="r1", budget_usd=1.0)
            self.assertIs(model.transient_retry_hook, orig_hook)
            r1_calls_before = json.loads((r1_dir / "calls_usage.json").read_text(encoding="utf-8"))

            r2_dir = tdir / "r2"
            run_extraction([p1], model, db_path=r2_dir / "state.sqlite", run_dir=r2_dir, run_id="r2", budget_usd=1.0)
            self.assertIs(model.transient_retry_hook, orig_hook)
            r1_calls_after = json.loads((r1_dir / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertEqual(len(r1_calls_after), len(r1_calls_before))

            # Error path (missing file with raise_if_none_runnable=True) also restores hook.
            with self.assertRaises(RuntimeError):
                run_extraction(
                    [tdir / "does_not_exist.pdf"],
                    model,
                    db_path=tdir / "r3" / "state.sqlite",
                    run_dir=tdir / "r3",
                    run_id="r3",
                    raise_if_none_runnable=True,
                    budget_usd=1.0,
                )
            self.assertIs(model.transient_retry_hook, orig_hook)

    def test_estimate_uses_max_of_1500_and_largest_seen_out_plus_thinking(self) -> None:
        from sds_core.runtime.spend.budget import RunSpendTracker

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            p1 = tdir / "e1.pdf"
            p2 = tdir / "e2.pdf"
            p1.write_bytes(_make_sds_pdf("Alpha"))
            p2.write_bytes(_make_sds_pdf("Beta"))
            run_dir = tdir / "run_est"
            # File 1 (extractor): 1000 in, 2000 out + 3000 thinking = 5000 out+thinking.
            # Cost of Call 1 at gemini-3.6-flash ($0.50/1M in, $3.00/1M out):
            # (1000 * 0.50 + 5000 * 3.00) / 1e6 = $0.0155.
            # Next call estimate with 5000 out+thinking: >= $0.0150 (vs $0.0045 at 1500).
            # Budget $0.025 allows File 1 ($0.0155) + would allow 1500 est ($0.020),
            # but MUST block File 2 when est uses 5000 ($0.0155 + >$0.015 > $0.025)!
            m1 = _ScriptedPricedModel(
                [
                    {"text": _valid_reply_json("Alpha", "Product name: Alpha"), "input_tokens": 1000, "output_tokens": 2000, "thinking_tokens": 3000},
                    {"text": _valid_reply_json("Beta", "Product name: Beta"), "input_tokens": 1000, "output_tokens": 500},
                ]
            )
            recs = run_extraction(
                [p1, p2],
                m1,
                db_path=run_dir / "state.sqlite",
                run_dir=run_dir,
                run_id="run_est",
                budget_usd=0.025,
            )
            self.assertEqual(m1.calls_made, 1)
            self.assertEqual(recs[0]["status"], "Ready")
            self.assertEqual(recs[1]["status"], "Not Done")

            # On resume, tracker loads max out+thinking = 5000 from calls_usage.json.
            tracker = RunSpendTracker(run_dir=run_dir, model_name=m1.model_name, budget_usd=1.0)
            _, est_out, _, _ = tracker.estimate_call([{"role": "user", "content": "hi"}])
            self.assertEqual(est_out, 5000)

    def test_budgeted_model_zero_usage_with_text_estimates_and_empty_stays_zero(self) -> None:
        from sds_core.runtime.models.base import ModelResponse
        from sds_core.runtime.spend.budget import BudgetModelWrapper, RunSpendTracker

        class _StaticRepliesModel:
            model_name = "gemini-3.8-flash"
            transient_retry_hook = None

            def __init__(self, responses: list[ModelResponse]) -> None:
                self._responses = list(responses)

            def generate(self, messages: list[dict[str, object]], **kwargs: object) -> ModelResponse:
                return self._responses.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run_zero"
            run_dir.mkdir()
            tracker = RunSpendTracker(run_dir=run_dir, model_name="gemini-3.8-flash", budget_usd=1.0)
            inner = _StaticRepliesModel([
                ModelResponse(text="MadeUp Solvent", model_name="gemini-3.8-flash", input_tokens=0, output_tokens=0),
                ModelResponse(text="", model_name="gemini-3.8-flash", input_tokens=0, output_tokens=0),
                ModelResponse(text="ok", model_name="gemini-3.8-flash", input_tokens=10, output_tokens=5),
            ])
            bm = BudgetModelWrapper(inner, tracker)
            bm.generate([{"role": "user", "content": "Find title"}])
            bm.generate([{"role": "user", "content": "Empty"}])
            bm.generate([{"role": "user", "content": "Normal"}])

            calls = json.loads((run_dir / "calls_usage.json").read_text(encoding="utf-8"))
            self.assertTrue(calls[0]["estimated"])
            self.assertEqual(calls[0]["outcome"], "ok_no_usage")
            self.assertGreater(calls[0]["cost_usd"], 0.0)
            self.assertFalse(calls[1]["estimated"])
            self.assertEqual(calls[1]["cost_usd"], 0.0)
            self.assertFalse(calls[2]["estimated"])
            self.assertEqual(calls[2]["prompt_tokens"], 10)
            self.assertEqual(calls[2]["completion_tokens"], 5)

    def test_budgeted_model_estimate_uses_generation_overrides_max_tokens_and_meter_correction_inr_only(self) -> None:
        from sds_core.runtime.models.base import ModelResponse
        from sds_core.runtime.spend.budget import (
            DEFAULT_ESTIMATE_OUTPUT_AND_THINKING_TOKENS,
            BudgetModelWrapper,
            RunSpendTracker,
            compute_call_costs,
            load_model_pricing_rates,
        )

        seen_max: list[object] = []

        class _SimpleModel:
            model_name = "gemini-3.8-flash"
            transient_retry_hook = None

            def generate(self, messages: list[dict[str, object]], **kwargs: object) -> ModelResponse:
                return ModelResponse(text="ok", model_name="gemini-3.8-flash", input_tokens=10, output_tokens=5)

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run_gen"
            run_dir.mkdir()
            tracker = RunSpendTracker(run_dir=run_dir, model_name="gemini-3.8-flash", budget_usd=10.0)
            bm = BudgetModelWrapper(
                _SimpleModel(),
                tracker,
                monthly_check=lambda _msgs, mt: seen_max.append(mt),
            )
            bm.generate([{"role": "user", "content": "hi"}], generation_overrides={"max_tokens": 4000})
            bm.generate([{"role": "user", "content": "hi"}])

            self.assertEqual(seen_max, [4000, None])
            _, est_default, _, _ = tracker.estimate_call([{"role": "user", "content": "hi"}])
            self.assertEqual(est_default, DEFAULT_ESTIMATE_OUTPUT_AND_THINKING_TOKENS)

            rates = load_model_pricing_rates("gemini-3.8-flash")
            assert rates is not None
            usd, inr = compute_call_costs(1_000_000, 0, 0, rates)
            self.assertAlmostEqual(usd, rates["input_usd_per_1m"] * rates["meter_correction"], places=6)
            self.assertAlmostEqual(inr, usd * rates["inr_per_usd"], places=6)

            # Missing meter_correction defaults to 1.0.
            usd_no_mc, inr_no_mc = compute_call_costs(
                1_000_000, 0, 0, {"input_usd_per_1m": 0.75, "output_usd_per_1m": 3.75, "inr_per_usd": 85.0}
            )
            self.assertAlmostEqual(usd_no_mc, 0.75, places=6)
            self.assertAlmostEqual(inr_no_mc, 0.75 * 85.0, places=6)

    def test_corrupt_usage_file_raises_monthly_ledger_error(self) -> None:
        from sds_core.runtime.spend.budget import _read_usage_rows
        from sds_core.runtime.spend.monthly_ledger import MonthlyLedgerError

        with tempfile.TemporaryDirectory() as tmp:
            usage_path = Path(tmp) / "usage.json"
            usage_path.write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(MonthlyLedgerError) as ctx:
                _read_usage_rows(usage_path)
            self.assertIn(str(usage_path), str(ctx.exception))

    def test_cap_0_10_stops_on_corrected_usd_and_precheck_matches(self) -> None:
        from app.api.precheck import _estimate_cost
        from sds_core.eval.cost import load_pricing
        from sds_core.runtime.spend.budget import BudgetExceededError, RunSpendTracker

        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run_cap"
            run_dir.mkdir()
            # 120,000 input tokens at $0.75/1M = $0.090 uncorrected, $0.108 corrected (x1.2).
            tracker = RunSpendTracker(run_dir=run_dir, model_name="gemini-3.8-flash", budget_usd=0.10)
            tracker.record_call(
                prompt_tokens=120_000,
                completion_tokens=0,
                thinking_tokens=0,
                estimated=False,
                outcome="ok",
            )
            self.assertAlmostEqual(tracker.spent_usd, 0.108, places=6)
            self.assertAlmostEqual(tracker.spent_inr, 0.108 * 85.0, places=4)
            with self.assertRaises(BudgetExceededError):
                _, _, est_usd, _ = tracker.estimate_call([{"role": "user", "content": "next"}])
                tracker.check_before_call(est_usd)

            pricing = load_pricing()
            est = _estimate_cost(model_name="gemini-3.8-flash", input_tokens=120_000, output_tokens=0, pricing=pricing)
            self.assertAlmostEqual(est["cost_usd"], 0.108, places=6)
            self.assertAlmostEqual(est["cost_inr"], round(0.108 * 85.0, 4), places=4)


if __name__ == "__main__":
    unittest.main()
