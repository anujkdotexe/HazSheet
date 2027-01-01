"""Tests for API routes: settings, delete data, and quality figures."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.a2a import A2A_PROTOCOL_VERSION, A2AServer
from sds_core.runtime.model import FakeModel
from sds_core.runtime.spend.monthly_ledger import MonthlyLedgerError, record_hosted_call
from tests.agent_replies import AgentModel


def _write_pdf(path: Path, text: str) -> None:
    """Create a minimal single-page PDF with made-up text."""
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, text)
    c.showPage()
    c.save()


def _fake_reply(title: str, quote: str) -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {"value": title, "as_written": title, "page": 1, "quote": quote, "basis": "explicit"},
            "manufacturers": [],
            "suppliers": [],
            "languages": [],
            "jurisdiction": {"value": "US", "as_written": "US", "page": 1, "quote": "US", "basis": "explicit"},
            "jurisdiction_source": None,
            "revision_date": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": 1,
            "format_type": "16-section",
            "incomplete": False,
            "sections_found": 1,
        }
    )


class TestTask22Api(unittest.TestCase):
    """Verify settings, delete-data, and quality figures APIs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()
        self.pdf1 = self.root / "alpha.pdf"
        _write_pdf(self.pdf1, "Alpha Solvent US CAS 123-45-6 Signal word: Warning Safety Data Sheet")

        with AppStore(self.data_dir / "app.sqlite") as store:
            store.set_password("owner", "correct-horse-battery")
            store.set_password("other", "second-user-password")

        self.settings = AppSettings(port=8000, data_dir=self.data_dir)
        self.ledger_path = self.root / "ledger.jsonl"

        def _default_fake() -> FakeModel:
            m = AgentModel(replies=[_fake_reply("Alpha Solvent", "Alpha Solvent")], model_name="gemini-3.8-flash")
            m.ledger_path = self.ledger_path
            return m

        self._model_factory = _default_fake
        self.app = create_app(self.settings, model_factory=lambda: self._model_factory())
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8000")
        self.client.__enter__()
        resp = self.client.post("/api/session", json={"password": "correct-horse-battery"})
        self.assertEqual(resp.status_code, 200, resp.text)

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self._tmp.cleanup()

    def _run_batch(self, pdf_paths: list[Path]) -> str:
        batch_id = self.client.post("/api/batches").json()["batch_id"]
        files = [("files", (p.name, p.read_bytes(), "application/pdf")) for p in pdf_paths]
        up = self.client.post(f"/api/batches/{batch_id}/files", files=files)
        self.assertIn(up.status_code, (200, 201), up.text)
        start = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True})
        self.assertEqual(start.status_code, 202, start.text)
        run_id = start.json()["run_id"]
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            st = self.client.get(f"/api/runs/{run_id}").json()
            if st["status"] in ("finished", "stopped", "failed"):
                return run_id
            time.sleep(0.05)
        self.fail(f"Run {run_id} did not finish")
        return run_id

    def test_settings_never_return_secrets_and_warn_on_unpriced_model(self) -> None:
        secret = "sk-super-secret-do-not-leak-999"
        env_patch = {
            "HOSTED_BASE_URL": "https://api.example.invalid/v1",
            "HOSTED_API_KEY": secret,
            "HOSTED_MODEL_NAME": "unlisted-custom-model",
            "HOSTED_PROFILE": "groq",
        }
        with patch.dict(os.environ, env_patch):
            res = self.client.get("/api/settings")
        self.assertEqual(res.status_code, 200, res.text)
        raw_text = res.text
        self.assertNotIn(secret, raw_text)
        self.assertNotIn("api_key", raw_text.lower())
        data = res.json()
        groq_prof = next(p for p in data["available_profiles"] if p["profile"] == "groq")
        self.assertTrue(groq_prof["configured"])
        self.assertFalse(groq_prof["has_pricing"])
        self.assertIsNotNone(groq_prof["pricing_warning"])

    def test_settings_describe_the_model_a_run_would_use(self) -> None:
        env = {
            "HOSTED_BASE_URL": "https://api.example.invalid/v1", "HOSTED_API_KEY": "made-up-key",
            "HOSTED_MODEL_NAME": "unlisted-custom-model", "GEMINI_BASE_URL": "https://gemini.example.invalid/v1",
            "GEMINI_API_KEY": "made-up-key", "Gemini_API_Key": "made-up-key", "GEMINI_MODEL_NAME": "gemini-3.8-flash",
        }
        nothing = Path(__file__).with_name("no_such.env")
        with patch.dict(os.environ, {**env, "HOSTED_PROFILE": ""}), patch(
            "sds_core.runtime.models.hosted_settings._DEFAULT_ENV_PATH", nothing
        ):
            # No saved profile: gemini, although another configured profile is listed first.
            data = self.client.get("/api/settings").json()
            self.assertEqual(
                (data["default_profile"], data["active_model_name"], data["has_pricing"], data["pricing_warning"]),
                ("gemini", "gemini-3.8-flash", True, None),
            )
            os.environ["HOSTED_PROFILE"] = "groq"
            data = self.client.get("/api/settings").json()
            self.assertEqual((data["active_model_name"], data["has_pricing"]), ("unlisted-custom-model", False))
            self.assertIn("unlisted-custom-model", data["pricing_warning"])
            saved = self.client.put("/api/settings", json={"model_profile": "gemini"}).json()
            self.assertEqual((saved["active_model_name"], saved["pricing_warning"]), ("gemini-3.8-flash", None))

    def test_saved_legacy_text_size_falls_back_to_default_on_read(self) -> None:
        user_id = self.client.get("/api/session").json()["user_id"]
        store = self.app.state.run_manager._store
        for legacy_size in ("medium", "large", "125", "150"):
            store.set_user_preferences(user_id, text_size=legacy_size, theme="dark", high_contrast=True)
            res = self.client.get("/api/settings")
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(
                res.json()["display"],
                {"text_size": "small", "theme": "dark", "high_contrast": True},
            )
            upd = self.client.put("/api/settings", json={"theme": "light"})
            self.assertEqual(upd.status_code, 200, upd.text)
            self.assertEqual(upd.json()["display"]["text_size"], "small")

    def test_settings_validation_per_user_isolation_and_enforcement(self) -> None:
        # Invalid values refused (including removed 125%/150% text sizes)
        for bad_size in ("huge", "medium", "large", "125", "150"):
            self.assertEqual(self.client.put("/api/settings", json={"text_size": bad_size}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"theme": "neon"}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"default_run_budget_usd": 0}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"monthly_limit_usd": -1}).status_code, 400)
        self.assertEqual(self.client.put("/api/settings", json={"model_profile": "unknown_prof"}).status_code, 400)

        # Valid update persists per-user display choices and app limits
        upd = self.client.put(
            "/api/settings",
            json={
                "text_size": "small",
                "theme": "dark",
                "high_contrast": True,
                "default_run_budget_usd": 0.5,
                "monthly_limit_usd": 1.0,
            },
        )
        self.assertEqual(upd.status_code, 200, upd.text)
        self.assertEqual(upd.json()["display"], {"text_size": "small", "theme": "dark", "high_contrast": True})
        self.assertEqual(upd.json()["default_run_budget_usd"], 0.5)
        self.assertEqual(upd.json()["monthly_limit_usd"], 1.0)

        # Other user has their own default display settings
        other_client = TestClient(self.app, base_url="http://127.0.0.1:8000")
        other_client.post("/api/session", json={"user_id": "other", "password": "second-user-password"})
        other_settings = other_client.get("/api/settings").json()
        self.assertEqual(other_settings["display"], {"text_size": "small", "theme": "light", "high_contrast": False})

        # Default run budget is applied to app runs when budget_usd is omitted
        run_id = self._run_batch([self.pdf1])
        run_detail = self.client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(run_detail["budget_usd"], 0.5)

        # Stored monthly_limit_usd is enforced on both app and A2A runs
        ledger_path = self.root / "ledger.jsonl"
        now_month = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ledger_path.write_text(
            json.dumps({"ts": now_month, "model": "gemini-3.8-flash", "cost_usd": 5.0, "cost_inr": 425.0}) + "\n",
            encoding="utf-8",
        )
        priced = AgentModel(replies=[_fake_reply("Alpha", "Alpha Solvent")], model_name="gemini-3.8-flash")
        priced.ledger_path = ledger_path
        self._model_factory = lambda: priced

        batch_id = self.client.post("/api/batches").json()["batch_id"]
        self.client.post(
            f"/api/batches/{batch_id}/files",
            files=[("files", (self.pdf1.name, self.pdf1.read_bytes(), "application/pdf"))],
        )
        app_refused = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True})
        self.assertEqual(app_refused.status_code, 409, app_refused.text)

        # Same monthly_limit_usd enforced by A2AServer reading the same AppStore
        a2a_server = A2AServer(
            host="127.0.0.1",
            port=0,
            input_dir=self.root,
            data_dir=self.data_dir,
            token="tok-22",
            model_factory=lambda: priced,
        )
        a2a_server.start()
        self.addCleanup(a2a_server.stop)
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "SendMessage",
                "params": {"message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"data": {"files": ["alpha.pdf"]}}]}},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{a2a_server.base_url}/",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer tok-22",
                "A2A-Version": A2A_PROTOCOL_VERSION,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            rpc_res = json.loads(resp.read().decode("utf-8"))
        self.assertIn("error", rpc_res)

    def test_delete_data_requires_confirm_refuses_while_running_and_clears_disk(self) -> None:
        run_id = self._run_batch([self.pdf1])
        run_dir = self.data_dir / "runs" / run_id
        self.assertTrue(run_dir.is_dir())

        ledger_path = self.root / "monthly_spend.jsonl"
        ledger_path.write_text(
            json.dumps({"ts": "2026-12-16T00:00:00Z", "model": "gemini-3.8-flash", "cost_usd": 0.5, "cost_inr": 42.5})
            + "\n",
            encoding="utf-8",
        )

        # Missing confirm -> 400
        self.assertEqual(self.client.post("/api/settings/delete-data", json={"confirm": False}).status_code, 400)

        # Confirmed delete clears runs, batches, and review data while keeping monthly ledger
        ok = self.client.post("/api/settings/delete-data", json={"confirm": True})
        self.assertEqual(ok.status_code, 200, ok.text)
        del_body = ok.json()
        self.assertEqual(set(del_body.keys()), {"deleted_runs", "monthly_ledger_preserved"})
        self.assertIsInstance(del_body["deleted_runs"], int)
        self.assertIs(del_body["monthly_ledger_preserved"], True)
        self.assertFalse(run_dir.exists())
        self.assertEqual(self.client.get("/api/runs").json()["runs"], [])
        self.assertTrue(ledger_path.is_file())

        # While a run is running -> 409
        entered = threading.Event()
        release = threading.Event()

        class BlockingFakeModel(AgentModel):
            def generate(self, messages: Any, **kwargs: Any) -> Any:
                entered.set()
                release.wait(timeout=5.0)
                return super().generate(messages, **kwargs)

        self._model_factory = lambda: BlockingFakeModel(replies=[_fake_reply("Alpha", "Alpha Solvent")])
        batch_id = self.client.post("/api/batches").json()["batch_id"]
        self.client.post(
            f"/api/batches/{batch_id}/files",
            files=[("files", (self.pdf1.name, self.pdf1.read_bytes(), "application/pdf"))],
        )
        running_id = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True}).json()["run_id"]
        self.assertTrue(entered.wait(timeout=10.0))
        try:
            refused = self.client.post("/api/settings/delete-data", json={"confirm": True})
            self.assertEqual(refused.status_code, 409, refused.text)
        finally:
            release.set()
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if self.client.get(f"/api/runs/{running_id}").json()["status"] != "running":
                    break
                time.sleep(0.05)

    def test_quality_figures_period_filter_and_not_enough_data(self) -> None:
        # Empty -> not_enough_data=True, invalid period -> 400
        self.assertEqual(self.client.get("/api/quality", params={"period": "bogus"}).status_code, 400)
        q_empty = self.client.get("/api/quality", params={"period": "7d"})
        self.assertEqual(q_empty.status_code, 200, q_empty.text)
        self.assertTrue(q_empty.json()["not_enough_data"])
        self.assertNotIn("accuracy", q_empty.text.lower())

        # Create 5 records in a run -> not_enough_data=False
        pdfs: list[Path] = []
        replies: list[str] = []
        for idx in range(5):
            p = self.root / f"doc_{idx}.pdf"
            _write_pdf(p, f"Solvent {idx} US CAS 123-45-{idx} Signal word: Warning Safety Data Sheet")
            pdfs.append(p)
            replies.append(_fake_reply(f"Solvent {idx}", f"Solvent {idx}"))
        self._model_factory = lambda: AgentModel(replies=replies)
        run_id = self._run_batch(pdfs)

        rows = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        rec0 = self.client.get(f"/api/records/{rows[0]['record_id']}").json()
        self.client.post(
            f"/api/records/{rows[0]['record_id']}/lifecycle",
            json={"lifecycle": "Approved", "version": rec0["version"], "note": "Verified"},
        )
        rec1 = self.client.get(f"/api/records/{rows[1]['record_id']}").json()
        self.client.post(
            f"/api/records/{rows[1]['record_id']}/lifecycle",
            json={"lifecycle": "Sent back", "version": rec1["version"], "note": "Needs supplier fix"},
        )

        q_full = self.client.get("/api/quality", params={"period": "30d"})
        self.assertEqual(q_full.status_code, 200, q_full.text)
        body = q_full.json()
        self.assertFalse(body["not_enough_data"])
        self.assertEqual(body["total_records"], 5)
        self.assertEqual(body["approved_without_edit_count"], 1)
        self.assertEqual(body["sent_back_count"], 1)
        self.assertNotIn("accuracy", q_full.text.lower())

    def test_m2_env_limit_cannot_be_raised_by_saved_settings(self) -> None:
        self.client.put("/api/settings", json={"monthly_limit_usd": 5.0})
        with patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "1.0"}):
            res = self.client.get("/api/settings")
            self.assertEqual(res.status_code, 200, res.text)
            data = res.json()
            self.assertEqual(data["monthly_limit_usd"], 1.0)
            self.assertEqual(data["stored_monthly_limit_usd"], 5.0)
            self.assertEqual(data["env_monthly_limit_usd"], 1.0)
            self.assertTrue(data["capped_by_env"])

            now_month = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self.ledger_path.write_text(
                json.dumps({"ts": now_month, "model": "gemini-3.8-flash", "cost_usd": 2.0, "cost_inr": 170.0})
                + "\n",
                encoding="utf-8",
            )
            batch_id = self.client.post("/api/batches").json()["batch_id"]
            self.client.post(
                f"/api/batches/{batch_id}/files",
                files=[("files", (self.pdf1.name, self.pdf1.read_bytes(), "application/pdf"))],
            )
            refused = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True})
            self.assertEqual(refused.status_code, 409, refused.text)

    def test_m1_per_call_saved_monthly_limit_mid_run_and_strict_ledger(self) -> None:
        # Strict ledger failure with ONLY saved limit_usd (no SDS_MONTHLY_LIMIT_USD in env)
        with (
            patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": ""}),
            self.assertRaises(MonthlyLedgerError),
        ):
            record_hosted_call(
                ledger_path=self.root,
                model_name="gemini-3.8-flash",
                prompt_tokens=10,
                completion_tokens=5,
                thinking_tokens=0,
                estimated=False,
                outcome="ok",
                limit_usd=1.0,
            )

        # Mid-run per-call limit: pass at start (0.0 spent < 1.0), then exceed before file 2
        self.client.put("/api/settings", json={"monthly_limit_usd": 1.0})
        self.ledger_path.write_text("", encoding="utf-8")
        pdf2 = self.root / "beta.pdf"
        _write_pdf(pdf2, "Beta Cleaner US CAS 234-56-7 Signal word: Danger Safety Data Sheet")
        ledger_path = self.ledger_path

        class MidRunSpendFakeModel(AgentModel):
            def __init__(self) -> None:
                super().__init__(
                    replies=[
                        _fake_reply("Alpha Solvent", "Alpha Solvent"),
                        _fake_reply("Beta Cleaner", "Beta Cleaner"),
                    ],
                    model_name="gemini-3.8-flash",
                )
                self.ledger_path = ledger_path
                self._calls = 0

            def generate(self, messages: Any, **kwargs: Any) -> Any:
                self._calls += 1
                res = super().generate(messages, **kwargs)
                if self._calls == 1:
                    now_month = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    self.ledger_path.write_text(
                        json.dumps({"ts": now_month, "model": "gemini-3.8-flash", "cost_usd": 5.0, "cost_inr": 425.0})
                        + "\n",
                        encoding="utf-8",
                    )
                return res

        self._model_factory = MidRunSpendFakeModel
        run_id = self._run_batch([self.pdf1, pdf2])
        run_status = self.client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(run_status["status"], "stopped", run_status)

    def test_resume_and_rerun_persist_default_budget_from_preferences(self) -> None:
        # Start a run with no budget anywhere -> budget_usd stays None
        self._model_factory = lambda: AgentModel(replies=[_fake_reply("Alpha", "Alpha Solvent")], model_name="gemini-3.8-flash")
        run_id = self._run_batch([self.pdf1])
        run_detail = self.client.get(f"/api/runs/{run_id}").json()
        self.assertIsNone(run_detail["budget_usd"])

        # Set a default run budget in preferences
        upd = self.client.put("/api/settings", json={"default_run_budget_usd": 0.25})
        self.assertEqual(upd.status_code, 200, upd.text)

        # Resume with no explicit budget -> persists default_run_budget_usd (0.25)
        res_resume = self.client.post(f"/api/runs/{run_id}/resume", json={"confirm": True})
        self.assertEqual(res_resume.status_code, 202, res_resume.text)
        deadline = time.time() + 10.0
        while time.time() < deadline:
            st = self.client.get(f"/api/runs/{run_id}").json()
            if st["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(self.client.get(f"/api/runs/{run_id}").json()["budget_usd"], 0.25)

        # Clear run budget on a fresh run and test single-file rerun persisting default_run_budget_usd
        self.client.put("/api/settings", json={"clear_default_run_budget": True})
        run_id_2 = self._run_batch([self.pdf1])
        self.assertIsNone(self.client.get(f"/api/runs/{run_id_2}").json()["budget_usd"])
        file_id = self.client.get(f"/api/runs/{run_id_2}").json()["files"][0]["file_id"]

        self.client.put("/api/settings", json={"default_run_budget_usd": 0.4})
        res_rerun = self.client.post(
            f"/api/runs/{run_id_2}/files/{file_id}/rerun",
            json={"replace_edits": True, "confirm": True},
        )
        self.assertEqual(res_rerun.status_code, 202, res_rerun.text)
        deadline = time.time() + 10.0
        while time.time() < deadline:
            st = self.client.get(f"/api/runs/{run_id_2}").json()
            if st["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(self.client.get(f"/api/runs/{run_id_2}").json()["budget_usd"], 0.4)

        # Explicit budget_usd still wins over default_run_budget_usd
        res_explicit = self.client.post(f"/api/runs/{run_id_2}/resume", json={"budget_usd": 0.9, "confirm": True})
        self.assertEqual(res_explicit.status_code, 202, res_explicit.text)
        deadline = time.time() + 10.0
        while time.time() < deadline:
            st = self.client.get(f"/api/runs/{run_id_2}").json()
            if st["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(self.client.get(f"/api/runs/{run_id_2}").json()["budget_usd"], 0.9)
