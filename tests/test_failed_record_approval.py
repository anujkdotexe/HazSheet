"""Wrong values must not reach Ready or be approved. All data is made up."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl

from app.api.app import create_app
from app.api.settings import AppSettings
from app.api.store import AppStore
from sds_core.extract import fields as f
from tests.agent_replies import AgentModel
from tests.test_export import _export_request
from tests.test_review_and_files import (
    _make_pdf_bytes,
    _reply_json,
    _sds_page,
    _wait_run_done,
)
from tests.test_run_budget import _AppClient

TODAY = date(2026, 12, 19)
NO_LABEL = "quote_no_field_label_check"


def _val(value: str, quote: str) -> f.Value:
    return f.Value(value=value, as_written=value, page=1, quote=quote)


def _record(**changes: Any) -> f.SdsRecord:
    rec = f.SdsRecord(
        file_name="demo.pdf",
        page_from=1,
        page_to=1,
        doc_type="SDS",
        title=_val("Demo Solvent", "Product name: Demo Solvent"),
        manufacturers=[_val("Demo Co", "Manufacturer: Demo Co")],
        suppliers=[_val("Demo Co", "Manufacturer: Demo Co")],
        languages=[_val("English", "Language: English")],
        jurisdiction=_val("United States", "OSHA 29 CFR 1910.1200 (United States)"),
        jurisdiction_source="section15_or_top",
        revision_date=f.Value(value="01/15/2025", as_written="01/15/2025", page=1, quote="Revision Date: 01/15/2025"),
        format_type="unclear",
        sections_found=3,
    )
    for name, value in changes.items():
        setattr(rec, name, value)
    return rec














class ApproveAndExportFailedTest(unittest.TestCase):
    def _run_app(self, replies: list[str]) -> tuple[Any, _AppClient, str, Path]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = AppSettings(data_dir=tmp / "app_data")
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.close()
        app = create_app(settings=settings, model_factory=lambda: AgentModel(replies=replies))
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        pdf = _make_pdf_bytes([_sds_page("Demo")])
        alice.request("POST", f"/api/batches/{batch}/files", files=[("files", ("demo.pdf", pdf, "application/pdf"))])
        run_id = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)
        return app, alice, run_id, settings.data_dir

    def test_failed_record_cannot_be_approved_and_is_exported_only_as_a_problem(self) -> None:
        app, alice, run_id, _ = self._run_app(["not json", "not json"])
        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        self.assertEqual(rec["system_status"], "Failed")
        self.assertNotIn("Approved", rec["allowed_transitions"])
        res = alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "looks fine", "version": rec["version"]},
        )
        self.assertEqual(res.status_code, 400, res.text)
        self.assertIn("cannot be approved", res.json()["detail"])
        for mode, listed in (("ready_only", 0), ("everything", 1)):
            out = _export_request(app, alice._cookies, run_id, mode=mode, fmt="xlsx")
            wb = openpyxl.load_workbook(io.BytesIO(out.content))
            summary = dict(wb["Run summary"].iter_rows(values_only=True))
            self.assertEqual(summary["Exported records"], 0, mode)
            self.assertEqual(summary["Failed"], listed, mode)
            self.assertEqual(wb["Needs Review"].max_row - 1, listed, mode)

    def test_edit_and_undo_keep_a_run_origin_from_the_original_record(self) -> None:
        _, alice, run_id, data_dir = self._run_app([_reply_json("Demo")])
        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        origin = {"reason": "checker agent rejected: Title", "check": "checker_agent_reject", "field": "Title", "mandatory": True}
        with closing(sqlite3.connect(data_dir / "app.sqlite")) as db, db:
            stored = json.loads(rec_json(db, rec["record_id"]))
            stored["review_origins"] = [origin]
            db.execute(
                "UPDATE review_records SET original_record_json = ?, current_record_json = ?, flagged_checks_json = ?"
                " WHERE record_id = ?",
                (json.dumps(stored), json.dumps(stored), json.dumps([origin]), rec["record_id"]),
            )
        url = f"/api/records/{rec['record_id']}"
        edited = alice.request("POST", f"{url}/edit", json_body={"field": "title", "value": "Demo 2", "version": rec["version"]}).json()
        undone = alice.request("POST", f"{url}/undo", json_body={"version": edited["version"]}).json()
        for result in (edited, undone):
            kept = [o for o in result["flagged_checks"] if o["check"] == "checker_agent_reject"]
            self.assertEqual([o["mandatory"] for o in kept], [True])


def rec_json(db: sqlite3.Connection, record_id: str) -> str:
    row = db.execute("SELECT current_record_json FROM review_records WHERE record_id = ?", (record_id,)).fetchone()
    return str(row[0])


if __name__ == "__main__":
    unittest.main()
