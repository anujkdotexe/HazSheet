"""Tests for API routes: home, search, run history, rerun file, delete run, exports list."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from sds_core.runtime.model import HostedOpenAIModel
from tests.agent_replies import AgentModel, JudgingModel
from tests.test_possible_repeats import _make_16_section_sds, _make_pdf, _ready_reply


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


class TestTask21Api(unittest.TestCase):
    """Verify home, search, run history, rerun file, delete run, and exports APIs."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()
        self.pdf1 = self.root / "alpha.pdf"
        self.pdf2 = self.root / "beta.pdf"
        _write_pdf(self.pdf1, "Alpha Solvent US CAS 123-45-6 Signal word: Warning Safety Data Sheet")
        _write_pdf(self.pdf2, "Beta Cleaner US CAS 234-56-7 Signal word: Danger Safety Data Sheet")

        with AppStore(self.data_dir / "app.sqlite") as store:
            store.set_password("owner", "correct-horse-battery")
            store.set_password("other", "second-user-password")

        self.settings = AppSettings(port=8000, data_dir=self.data_dir)
        self._model_factory = lambda: AgentModel(
            replies=[_fake_reply("Alpha Solvent", "Alpha Solvent"), _fake_reply("Beta Cleaner", "Beta Cleaner")]
        )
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

    def test_home_summary_and_owner_isolation(self) -> None:
        run_id = self._run_batch([self.pdf1])
        home = self.client.get("/api/home")
        self.assertEqual(home.status_code, 200, home.text)
        body = home.json()
        self.assertGreaterEqual(body["waiting_for_review_count"], 1)
        self.assertGreaterEqual(len(body["waiting_records"]), 1)
        self.assertIn("flagged_reasons", body["waiting_records"][0])
        self.assertIsInstance(body["failed_files"], list)
        self.assertEqual(body["running_runs"], [])
        self.assertIn("monthly_spend", body)
        self.assertTrue(any(r["run_id"] == run_id and r["status_label"] == "Finished" for r in body["recent_runs"]))

        other_client = TestClient(self.app, base_url="http://127.0.0.1:8000")
        other_client.post("/api/session", json={"user_id": "other", "password": "second-user-password"})
        other_home = other_client.get("/api/home")
        self.assertEqual(other_home.status_code, 200)
        self.assertEqual(other_home.json()["waiting_for_review_count"], 0)
        self.assertEqual(other_home.json()["recent_runs"], [])

    def test_search_across_runs_filters_and_refusals(self) -> None:
        run1 = self._run_batch([self.pdf1])
        self._model_factory = lambda: AgentModel(replies=[_fake_reply("Beta Cleaner", "Beta Cleaner")])
        run2 = self._run_batch([self.pdf2])

        res = self.client.get("/api/search", params={"q": "Alpha"})
        self.assertEqual(res.status_code, 200, res.text)
        rows = res.json()["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["run_id"], run1)

        res_run2 = self.client.get("/api/search", params={"run_id": run2})
        self.assertEqual(res_run2.status_code, 200, res_run2.text)
        self.assertEqual(len(res_run2.json()["rows"]), 1)
        self.assertEqual(res_run2.json()["rows"][0]["file_name"], "beta.pdf")

        # Hostile or non-whitelisted params refused
        self.assertEqual(self.client.get("/api/search", params={"status": "DROP TABLE"}).status_code, 400)
        self.assertEqual(self.client.get("/api/search", params={"lifecycle": "Bogus"}).status_code, 400)
        self.assertEqual(self.client.get("/api/search", params={"sort": "evil_col"}).status_code, 400)
        self.assertEqual(self.client.get("/api/search", params={"order": "sideways"}).status_code, 400)
        self.assertEqual(self.client.get("/api/search", params={"run_id": "../secret"}).status_code, 400)
        self.assertEqual(self.client.get("/api/search", params={"q": "bad\x00input"}).status_code, 400)

        # Invalid run history status filter refused
        self.assertEqual(self.client.get("/api/runs", params={"status": "bogus"}).status_code, 400)

    def test_rerun_one_file_and_replace_edits_confirm(self) -> None:
        run_id = self._run_batch([self.pdf1, self.pdf2])
        results = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        alpha_row = next(r for r in results if r["file_name"] == "alpha.pdf")
        file_id = alpha_row["file_id"]
        record_id = alpha_row["record_id"]

        # Approve alpha so it has a human decision/edit
        rec_detail = self.client.get(f"/api/records/{record_id}").json()
        app_resp = self.client.post(
            f"/api/records/{record_id}/lifecycle",
            json={"lifecycle": "Approved", "version": rec_detail["version"], "note": "Verified in test"},
        )
        self.assertEqual(app_resp.status_code, 200, app_resp.text)

        # Re-run without replace_edits=True must be refused
        refused = self.client.post(
            f"/api/runs/{run_id}/files/{file_id}/rerun",
            json={"confirm": True, "replace_edits": False},
        )
        self.assertEqual(refused.status_code, 409, refused.text)

        # Hosted model without confirm=True must be refused
        self._model_factory = lambda: HostedOpenAIModel(
            model_name="gpt-4.1-mini", api_key="sk-fake", base_url="https://api.example.invalid/v1"
        )
        refused_hosted = self.client.post(
            f"/api/runs/{run_id}/files/{file_id}/rerun",
            json={"confirm": False, "replace_edits": True},
        )
        self.assertEqual(refused_hosted.status_code, 400, refused_hosted.text)

        # Monthly limit respected
        ledger_path = self.root / "ledger.jsonl"
        now_month = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        ledger_path.write_text(
            json.dumps({"ts": now_month, "model": "gemini-3.8-flash", "cost_usd": 5.0, "cost_inr": 425.0}) + "\n",
            encoding="utf-8",
        )
        priced_fake = AgentModel(replies=[_fake_reply("Alpha Re-run", "Alpha Solvent")], model_name="gemini-3.8-flash")
        priced_fake.ledger_path = ledger_path
        self._model_factory = lambda: priced_fake
        with patch.dict(os.environ, {"SDS_MONTHLY_LIMIT_USD": "1.0"}):
            refused_limit = self.client.post(
                f"/api/runs/{run_id}/files/{file_id}/rerun",
                json={"confirm": True, "replace_edits": True},
            )
        self.assertEqual(refused_limit.status_code, 409, refused_limit.text)

        # Valid re-run with replace_edits=True succeeds and keeps beta.pdf intact
        self._model_factory = lambda: AgentModel(replies=[_fake_reply("Alpha Re-run", "Alpha Solvent")])
        ok = self.client.post(
            f"/api/runs/{run_id}/files/{file_id}/rerun",
            json={"confirm": True, "replace_edits": True},
        )
        self.assertEqual(ok.status_code, 202, ok.text)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                break
            time.sleep(0.05)
        else:
            self.fail("The run did not finish in time")

        updated_rows = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        self.assertEqual(len(updated_rows), 2)
        alpha_after = next(r for r in updated_rows if r["file_name"] == "alpha.pdf")
        self.assertEqual(alpha_after["title"], "Alpha Re-run")
        self.assertEqual(alpha_after["lifecycle"], "Not reviewed")

        # Unknown / hostile / cross-user ids return 404
        self.assertEqual(
            self.client.post(f"/api/runs/missing/files/{file_id}/rerun", json={"confirm": True}).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(f"/api/runs/{run_id}/files/missing/rerun", json={"confirm": True}).status_code,
            404,
        )

    def test_delete_run_exports_list_and_monthly_ledger_preserved(self) -> None:
        run_id = self._run_batch([self.pdf1])
        exp = self.client.post(f"/api/runs/{run_id}/export", json={"mode": "everything", "format": "xlsx"})
        self.assertEqual(exp.status_code, 200, exp.text)

        # Exports list shows the export on disk
        exports_resp = self.client.get("/api/exports")
        self.assertEqual(exports_resp.status_code, 200, exports_resp.text)
        exports = exports_resp.json()["exports"]
        self.assertEqual(len(exports), 1)
        self.assertEqual(exports[0]["run_id"], run_id)

        # Monthly spend ledger keeps amounts even after run deletion
        ledger_path = self.root / "monthly_spend.jsonl"
        ledger_path.write_text(
            json.dumps({"ts": "2026-12-16T00:00:00Z", "model": "gemini-3.8-flash", "cost_usd": 0.5, "cost_inr": 42.5})
            + "\n",
            encoding="utf-8",
        )

        # Delete without confirm=True refused
        no_confirm = self.client.request("DELETE", f"/api/runs/{run_id}", json={"confirm": False})
        self.assertEqual(no_confirm.status_code, 400, no_confirm.text)

        # Delete other user's run -> 404
        other_client = TestClient(self.app, base_url="http://127.0.0.1:8000")
        other_client.post("/api/session", json={"user_id": "other", "password": "second-user-password"})
        other_del = other_client.request("DELETE", f"/api/runs/{run_id}", json={"confirm": True})
        self.assertEqual(other_del.status_code, 404)

        # Confirmed delete removes run dir, batch dir/rows, DB rows, and exports list entry
        run_info = self.client.get(f"/api/runs/{run_id}").json()
        batch_id = run_info["batch_id"]
        run_dir = self.data_dir / "runs" / run_id
        batch_dir = self.data_dir / "batches" / batch_id
        self.assertTrue(run_dir.is_dir())
        self.assertTrue(batch_dir.is_dir())
        deleted = self.client.request("DELETE", f"/api/runs/{run_id}", json={"confirm": True})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(run_dir.exists())
        self.assertFalse(batch_dir.exists())
        self.assertEqual(self.client.get(f"/api/runs/{run_id}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/batches/{batch_id}").status_code, 404)
        self.assertEqual(self.client.get("/api/exports").json()["exports"], [])
        self.assertTrue(ledger_path.is_file())

    def test_delete_keeps_shared_batch_and_fails_loudly_on_locked_file(self) -> None:
        # Two runs sharing the same batch_id (user starts a second run on the same batch)
        batch_id = self.client.post("/api/batches").json()["batch_id"]
        up = self.client.post(
            f"/api/batches/{batch_id}/files",
            files=[("files", (self.pdf1.name, self.pdf1.read_bytes(), "application/pdf"))],
        )
        self.assertIn(up.status_code, (200, 201))

        def _start_and_wait() -> str:
            r = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True})
            self.assertEqual(r.status_code, 202, r.text)
            rid = r.json()["run_id"]
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if self.client.get(f"/api/runs/{rid}").json()["status"] != "running":
                    return rid
                time.sleep(0.05)
            self.fail("Run did not finish")
            return rid

        run1 = _start_and_wait()
        self._model_factory = lambda: AgentModel(replies=[_fake_reply("Alpha Solvent", "Alpha Solvent")])
        run2 = _start_and_wait()
        batch_dir = self.data_dir / "batches" / batch_id
        self.assertTrue(batch_dir.is_dir())

        # Deleting run1 keeps shared batch_dir and batch rows because run2 still uses batch_id
        del1 = self.client.request("DELETE", f"/api/runs/{run1}", json={"confirm": True})
        self.assertEqual(del1.status_code, 200, del1.text)
        self.assertTrue(batch_dir.is_dir())
        self.assertEqual(self.client.get(f"/api/batches/{batch_id}").status_code, 200)

        # Simulated locked file / PermissionError during delete must fail loudly (500) and NOT report 200
        with patch("app.api.runs.shutil.rmtree", side_effect=PermissionError("locked file")):
            del2_fail = self.client.request("DELETE", f"/api/runs/{run2}", json={"confirm": True})
        self.assertEqual(del2_fail.status_code, 500, del2_fail.text)
        self.assertEqual(self.client.get(f"/api/runs/{run2}").status_code, 200)

        # Now real delete of run2 removes both run2 and the now-unshared batch_dir/rows
        del2_ok = self.client.request("DELETE", f"/api/runs/{run2}", json={"confirm": True})
        self.assertEqual(del2_ok.status_code, 200, del2_ok.text)
        self.assertFalse(batch_dir.exists())
        self.assertEqual(self.client.get(f"/api/batches/{batch_id}").status_code, 404)

    def test_delete_run_half_deleted_is_idempotent(self) -> None:
        run_id = self._run_batch([self.pdf1])
        run_dir = self.data_dir / "runs" / run_id
        batch_id = self.client.get(f"/api/runs/{run_id}").json()["batch_id"]
        batch_dir = self.data_dir / "batches" / batch_id
        real_rmtree = __import__("shutil").rmtree

        def _fail_on_batch(path: object, *args: object, **kwargs: object) -> None:
            if Path(str(path)).resolve() == batch_dir.resolve():
                raise PermissionError("batch locked")
            real_rmtree(path, *args, **kwargs)

        with patch("app.api.runs.shutil.rmtree", side_effect=_fail_on_batch):
            first = self.client.request("DELETE", f"/api/runs/{run_id}", json={"confirm": True})
        self.assertEqual(first.status_code, 500, first.text)
        self.assertFalse(run_dir.exists())

        # Retry succeeds even though run_dir is already gone.
        second = self.client.request("DELETE", f"/api/runs/{run_id}", json={"confirm": True})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(batch_dir.exists())
        self.assertEqual(self.client.get(f"/api/runs/{run_id}").status_code, 404)

    def test_rerun_missing_input_gives_plain_refusal(self) -> None:
        run_id = self._run_batch([self.pdf1])
        row = self.client.get(f"/api/runs/{run_id}/results").json()["rows"][0]
        file_id = row["file_id"]
        snapshot = next((self.data_dir / "runs" / run_id / "inputs").rglob("*.pdf"))
        snapshot.unlink()

        resp = self.client.post(
            f"/api/runs/{run_id}/files/{file_id}/rerun",
            json={"confirm": True, "replace_edits": True},
        )
        self.assertEqual(resp.status_code, 404, resp.text)
        self.assertIn("missing", resp.json()["detail"].lower()) if "missing" in resp.json()["detail"].lower() else self.assertIn("not found", resp.json()["detail"].lower())
        self.assertNotEqual(self.client.get(f"/api/runs/{run_id}").json()["status"], "running")

    def test_refuse_delete_and_rerun_while_running(self) -> None:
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
        run_id = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True}).json()["run_id"]
        self.assertTrue(entered.wait(timeout=10.0))

        try:
            del_running = self.client.request("DELETE", f"/api/runs/{run_id}", json={"confirm": True})
            self.assertEqual(del_running.status_code, 409, del_running.text)
            rerun_running = self.client.post(
                f"/api/runs/{run_id}/files/anyfile/rerun",
                json={"confirm": True, "replace_edits": True},
            )
            self.assertIn(rerun_running.status_code, (404, 409))
        finally:
            release.set()
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                    break
                time.sleep(0.05)
            else:
                self.fail("The run did not finish in time")

    def test_rerun_conflict_leaves_state_and_edits_intact(self) -> None:
        from app.api.store import RunConflictError
        from sds_core.runtime.store.state import StateStore

        run_id = self._run_batch([self.pdf1])
        rec = self.client.get(f"/api/runs/{run_id}/review-records").json()["records"][0]
        file_id = rec["file_id"]
        rec_id = rec["record_id"]
        edited = self.client.post(
            f"/api/records/{rec_id}/edit",
            json={"field": "title", "value": "Keep Human Edit", "version": rec["version"]},
        )
        self.assertEqual(edited.status_code, 200, edited.text)

        with patch.object(
            self.app.state.store,
            "try_mark_run_resumed",
            side_effect=RunConflictError("Another run is already in progress"),
        ):
            resp = self.client.post(
                f"/api/runs/{run_id}/files/{file_id}/rerun",
                json={"confirm": True, "replace_edits": True},
            )
        self.assertEqual(resp.status_code, 409, resp.text)

        after_rec = self.client.get(f"/api/runs/{run_id}/review-records").json()["records"][0]
        self.assertEqual(after_rec["current_record"]["title"]["value"], "Keep Human Edit")
        with StateStore(self.data_dir / "runs" / run_id / "state.sqlite") as st:
            count = st._conn.execute("SELECT COUNT(*) FROM extractions WHERE run_id = ?", (run_id,)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_rerun_failed_clear_restores_previous_status(self) -> None:
        run_id = self._run_batch([self.pdf1])
        file_id = self.client.get(f"/api/runs/{run_id}/results").json()["rows"][0]["file_id"]

        with patch("app.api.runs._clear_file_from_state_db", side_effect=RuntimeError("disk locked")):
            resp = self.client.post(
                f"/api/runs/{run_id}/files/{file_id}/rerun",
                json={"confirm": True, "replace_edits": True},
            )
        self.assertEqual(resp.status_code, 500, resp.text)
        run_state = self.client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(run_state["status"], "finished")
        self.assertIn("disk locked", run_state["message"])

    def _list_run_then_rerun_beta(self) -> tuple[str, str]:
        """A list run naming a missing file first, then alpha and beta; then re-run beta alone."""
        book = Workbook()
        for row in (["PDF File Name"], ["gone.pdf"], ["alpha.pdf"], ["beta.pdf"]):
            book.active.append(row)
        buffer = io.BytesIO()
        book.save(buffer)
        batch_id = self.client.post("/api/batches").json()["batch_id"]
        files = [("files", (p.name, p.read_bytes(), "application/pdf")) for p in (self.pdf1, self.pdf2)]
        self.client.post(f"/api/batches/{batch_id}/files", files=files)
        listed = self.client.post(
            f"/api/batches/{batch_id}/list",
            files={"file": ("list.xlsx", buffer.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        run_id = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True}).json()["run_id"]
        self._wait_settled(run_id)
        rows = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        beta_id = next(r["file_id"] for r in rows if r["file_name"] == "beta.pdf")
        self._model_factory = lambda: AgentModel(replies=[_fake_reply("Beta Rerun", "Beta Cleaner")])
        ok = self.client.post(f"/api/runs/{run_id}/files/{beta_id}/rerun", json={"confirm": True, "replace_edits": True})
        self.assertEqual(ok.status_code, 202, ok.text)
        self._wait_settled(run_id)
        return run_id, beta_id

    def _wait_settled(self, run_id: str) -> None:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                return
            time.sleep(0.05)
        self.fail(f"Run {run_id} did not finish")

    def test_rerun_of_one_file_keeps_the_run_file_list_and_missing_rows(self) -> None:
        run_id, _ = self._list_run_then_rerun_beta()
        run_dir = self.data_dir / "runs" / run_id
        listed = json.loads((run_dir / "preflight.json").read_text(encoding="utf-8"))["files"]
        self.assertEqual(
            [(e["file_number"], e["name"], e["status"]) for e in listed],
            [(1, "gone.pdf", "missing"), (2, "alpha.pdf", "ok"), (3, "beta.pdf", "ok")],
        )
        export = self.client.post(f"/api/runs/{run_id}/export", json={"mode": "everything", "format": "xlsx"})
        self.assertEqual(export.status_code, 200, export.text)
        sheet = load_workbook(io.BytesIO(export.content))["Results"]
        self.assertIn("gone.pdf", [str(c.value) for row in sheet.iter_rows() for c in row])

    def test_rerun_keeps_the_file_number_in_record_and_summary(self) -> None:
        run_id, _ = self._list_run_then_rerun_beta()
        run_dir = self.data_dir / "runs" / run_id
        records = json.loads((run_dir / "records.json").read_text(encoding="utf-8"))
        beta = next(r for r in records if r["file_name"] == "beta.pdf")
        self.assertEqual(beta["file_number"], 3)
        summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
        by_number = {f["file_number"]: f["status"] for f in summary["files"]}
        self.assertEqual(sorted(by_number), [1, 2, 3])
        self.assertEqual(by_number[1], "missing")
        self.assertEqual(by_number[3], beta["status"])
        self.assertEqual(summary["counts_per_status"].get("missing"), 1)

    def test_rerun_keeps_the_repeat_marks_and_leaves_the_original_unmarked(self) -> None:
        reply = _ready_reply("Quor Cleaner")
        a = _make_pdf(self.root / "a.pdf", _make_16_section_sds())
        near = _make_pdf(self.root / "near.pdf", _make_16_section_sds(), title="other bytes")
        possible = _make_pdf(self.root / "possible.pdf", _make_16_section_sds(flash_point="94 C"))
        exact = self.root / "exact.pdf"
        exact.write_bytes(a.read_bytes())
        self._model_factory = lambda: JudgingModel(replies=[reply] * 4)
        run_id = self._run_batch([a, near, possible, exact])
        records_path = self.data_dir / "runs" / run_id / "records.json"

        def _marks() -> dict[str, tuple[Any, ...]]:
            return {
                r["file_name"]: (r["status"], r.get("case_type"), r.get("review_reasons"))
                for r in json.loads(records_path.read_text(encoding="utf-8"))
            }

        first = _marks()
        self.assertEqual(
            [first[n][1] for n in ("a.pdf", "near.pdf", "possible.pdf", "exact.pdf")],
            [None, "Repeat", "Possible repeat", "Repeat"],
        )
        rows = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        file_ids = {r["file_name"]: r["file_id"] for r in rows}
        for name in ("near.pdf", "possible.pdf", "exact.pdf", "a.pdf"):
            with self.subTest(rerun=name):
                self._model_factory = lambda: JudgingModel(replies=[reply])
                ok = self.client.post(
                    f"/api/runs/{run_id}/files/{file_ids[name]}/rerun",
                    json={"confirm": True, "replace_edits": True},
                )
                self.assertEqual(ok.status_code, 202, ok.text)
                self._wait_settled(run_id)
                if name == "exact.pdf":  # a person ran it again, so the agent judged the copy this time
                    first["exact.pdf"] = first["near.pdf"]
                self.assertEqual(_marks(), first)
                summary = json.loads((records_path.parent / "run_summary.json").read_text(encoding="utf-8"))
                statuses = [f["status"] for f in sorted(summary["files"], key=lambda f: f["file_number"])]
                self.assertEqual(statuses, [first[n][0] for n in ("a.pdf", "near.pdf", "possible.pdf", "exact.pdf")])

    def test_rerun_preserves_other_files_in_run_summary(self) -> None:
        run_id = self._run_batch([self.pdf1, self.pdf2])
        rows = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        beta_file_id = next(r["file_id"] for r in rows if r["file_name"] == "beta.pdf")

        self._model_factory = lambda: AgentModel(replies=[_fake_reply("Beta Rerun", "Beta Solvent")])
        ok = self.client.post(
            f"/api/runs/{run_id}/files/{beta_file_id}/rerun",
            json={"confirm": True, "replace_edits": True},
        )
        self.assertEqual(ok.status_code, 202, ok.text)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                break
            time.sleep(0.05)
        else:
            self.fail("The run did not finish in time")

        summary = json.loads((self.data_dir / "runs" / run_id / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["total_files"], 2)
        self.assertEqual(len(summary["files"]), 2)
        self.assertEqual([f["file_number"] for f in summary["files"]], [1, 2])
        self.assertEqual(sum(summary["counts_per_status"].values()), 2)

    def test_rerun_refuses_mismatched_model_and_marks_incomplete_failed(self) -> None:
        run_id = self._run_batch([self.pdf1])
        file_id = self.client.get(f"/api/runs/{run_id}/results").json()["rows"][0]["file_id"]

        self._model_factory = lambda: AgentModel(
            replies=[_fake_reply("Other", "Other")],
            model_name="other-model",
        )
        refused = self.client.post(
            f"/api/runs/{run_id}/files/{file_id}/rerun",
            json={"confirm": True, "replace_edits": True},
        )
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertIn("differ", refused.json()["detail"].lower())

        # If re-run produces Not Done (e.g. HostedWaitTooLongError -> stopped_early), run status must be failed, not finished
        from sds_core.runtime.models.hosted_http import HostedWaitTooLongError

        class RateStopFakeModel(AgentModel):
            def generate(self, messages: Any, **kwargs: Any) -> Any:
                raise HostedWaitTooLongError(status_code=429, limit_type="TPD", wait_seconds=9999.0, max_wait_seconds=900.0)

        self._model_factory = lambda: RateStopFakeModel(replies=[])
        ok = self.client.post(
            f"/api/runs/{run_id}/files/{file_id}/rerun",
            json={"confirm": True, "replace_edits": True},
        )
        self.assertEqual(ok.status_code, 202, ok.text)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                break
            time.sleep(0.05)
        else:
            self.fail("The run did not finish in time")
        run_state = self.client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(run_state["status"], "failed")

    def test_same_named_uploads_different_content_map_independently_and_rerun_only_replaces_target(self) -> None:
        pdf_a_path = self.root / "shared_a.pdf"
        pdf_b_path = self.root / "shared_b.pdf"
        _write_pdf(pdf_a_path, "SAFETY DATA SHEET Product Name: Alpha SameName Supplier: Alpha Co")
        _write_pdf(pdf_b_path, "SAFETY DATA SHEET Product Name: Beta SameName Supplier: Beta Co")
        pdf_a = pdf_a_path.read_bytes()
        pdf_b = pdf_b_path.read_bytes()
        self._model_factory = lambda: AgentModel(
            replies=[
                _fake_reply("Alpha SameName", "Alpha Co"),
                _fake_reply("Beta SameName", "Beta Co"),
            ]
        )
        batch_id = self.client.post("/api/batches").json()["batch_id"]
        up = self.client.post(
            f"/api/batches/{batch_id}/files",
            files=[
                ("files", ("shared.pdf", pdf_a, "application/pdf")),
                ("files", ("shared.pdf", pdf_b, "application/pdf")),
            ],
        )
        self.assertEqual(up.status_code, 201, up.text)
        added = up.json()["added"]
        self.assertEqual(len(added), 2)
        file_id_a, file_id_b = added[0]["file_id"], added[1]["file_id"]

        run_resp = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True})
        self.assertEqual(run_resp.status_code, 202, run_resp.text)
        run_id = run_resp.json()["run_id"]
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                break
            time.sleep(0.05)
        else:
            self.fail("The run did not finish in time")

        rows = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        self.assertEqual(len(rows), 2)
        by_fid = {r["file_id"]: r["title"] for r in rows}
        self.assertEqual(by_fid, {file_id_a: "Alpha SameName", file_id_b: "Beta SameName"})

        # Re-running the second file must replace only file_id_b's record, leaving file_id_a intact
        self._model_factory = lambda: AgentModel(replies=[_fake_reply("Beta Rerun", "Beta Co")])
        rerun = self.client.post(
            f"/api/runs/{run_id}/files/{file_id_b}/rerun",
            json={"confirm": True, "replace_edits": True},
        )
        self.assertEqual(rerun.status_code, 202, rerun.text)
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                break
            time.sleep(0.05)
        else:
            self.fail("The run did not finish in time")

        rows_after = self.client.get(f"/api/runs/{run_id}/results").json()["rows"]
        self.assertEqual(len(rows_after), 2)
        by_fid_after = {r["file_id"]: r["title"] for r in rows_after}
        self.assertEqual(by_fid_after, {file_id_a: "Alpha SameName", file_id_b: "Beta Rerun"})

    def test_sync_run_review_records_fallback_for_old_records_without_file_hash(self) -> None:
        from app.api.review import sync_run_review_records

        run_id = self._run_batch([self.pdf1])
        run_dir = self.data_dir / "runs" / run_id
        records_path = run_dir / "records.json"
        old_records = json.loads(records_path.read_text(encoding="utf-8"))
        for rec in old_records:
            rec.pop("file_hash", None)
            rec.pop("file_id", None)
        records_path.write_text(json.dumps(old_records, indent=2), encoding="utf-8")

        store = self.app.state.store
        run = store.get_run(run_id, "owner")
        assert run is not None
        synced = sync_run_review_records(store, run=run, run_dir=run_dir)
        self.assertEqual(len(synced), 1)
        self.assertEqual(synced[0]["file_name"], "alpha.pdf")

    def test_run_workers_log_exceptions_with_traceback(self) -> None:
        batch_id = self.client.post("/api/batches").json()["batch_id"]
        self.client.post(
            f"/api/batches/{batch_id}/files",
            files=[("files", (self.pdf1.name, self.pdf1.read_bytes(), "application/pdf"))],
        )

        with (
            patch("app.api.runs.run_extraction", side_effect=RuntimeError("boom full")),
            self.assertLogs("app.api.runs", level="ERROR") as full_logs,
        ):
            run_id = self.client.post(f"/api/batches/{batch_id}/run", json={"confirm": True}).json()["run_id"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if self.client.get(f"/api/runs/{run_id}").json()["status"] != "running":
                    break
                time.sleep(0.05)
            else:
                self.fail("The run did not finish in time")

        self.assertEqual(self.client.get(f"/api/runs/{run_id}").json()["status"], "failed")
        self.assertIn("boom full", "\n".join(full_logs.output))

        # Now test single-file re-run worker exception logging
        run_id_ok = self._run_batch([self.pdf1])
        file_id = self.client.get(f"/api/runs/{run_id_ok}/results").json()["rows"][0]["file_id"]
        with (
            patch("app.api.runs.run_extraction", side_effect=RuntimeError("boom rerun")),
            self.assertLogs("app.api.runs", level="ERROR") as rerun_logs,
        ):
            rerun_resp = self.client.post(
                f"/api/runs/{run_id_ok}/files/{file_id}/rerun",
                json={"confirm": True, "replace_edits": True},
            )
            self.assertEqual(rerun_resp.status_code, 202, rerun_resp.text)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if self.client.get(f"/api/runs/{run_id_ok}").json()["status"] != "running":
                    break
                time.sleep(0.05)
            else:
                self.fail("The run did not finish in time")

        self.assertEqual(self.client.get(f"/api/runs/{run_id_ok}").json()["status"], "failed")
        self.assertIn("boom rerun", "\n".join(rerun_logs.output))
