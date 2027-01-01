"""Fresh review findings H1 and M1: a revision date edit can be undone, and edits are validated."""

from __future__ import annotations

import io
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any

import openpyxl

from tests.agent_replies import AgentModel
from tests.test_export import _export_request
from tests.test_review_and_files import TestReviewStorageAndFiles as _Harness
from tests.test_review_and_files import (
    _make_pdf_bytes,
    _reply_json,
    _sds_page,
    _wait_run_done,
)

TODAY = datetime.now(UTC).strftime("%m/%d/%Y")


class _ReviewCase(unittest.TestCase):
    _setup_app = _Harness._setup_app

    def start(self, rev_date: str | None = "2026-01-15") -> None:
        app, alice, _, _ = self._setup_app(
            lambda: AgentModel(replies=[
                _reply_json("Alpha", rev_date=rev_date),
            ])
        )
        self.app, self.alice = app, alice
        page = [line for line in _sds_page("Alpha", rev_date=rev_date or "") if line != "Revision date: "]
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request("POST", f"/api/batches/{batch}/files",
                      files=[("files", ("a.pdf", _make_pdf_bytes([page]), "application/pdf"))])
        self.run_id = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, self.run_id)
        row = alice.request("GET", f"/api/runs/{self.run_id}/review-records").json()["records"][0]
        self.record_id, self.version = row["record_id"], row["version"]

    def edit(self, field: str, value: Any, status: int = 200) -> dict[str, Any]:
        res = self.alice.request("POST", f"/api/records/{self.record_id}/edit",
                                 json_body={"field": field, "value": value, "version": self.version})
        self.assertEqual(res.status_code, status, f"{field}={value!r}: {res.text}")
        body = res.json()
        if status == 200:
            self.version = body["version"]
        return body

    def undo(self) -> dict[str, Any]:
        res = self.alice.request("POST", f"/api/records/{self.record_id}/undo", json_body={"version": self.version})
        self.assertEqual(res.status_code, 200, res.text)
        self.version = res.json()["version"]
        return res.json()

    def date_of(self, body: dict[str, Any]) -> str | None:
        current = body["current_record"]
        return current["revision_date"]["value"]


class RevisionDateEditTest(_ReviewCase):
    def test_the_exported_row_has_the_edited_date(self) -> None:
        self.start()
        self.edit("revision_date", "04/04/2025")
        res = self.alice.request("POST", f"/api/records/{self.record_id}/lifecycle",
                                 json_body={"lifecycle": "Approved", "note": "checked", "version": self.version})
        self.assertEqual(res.status_code, 200, res.text)
        export = _export_request(self.app, self.alice._cookies, self.run_id, mode="ready_only", fmt="xlsx")
        sheet = openpyxl.load_workbook(io.BytesIO(export.content))["Results"]
        row = {sheet.cell(1, c).value: sheet.cell(2, c).value for c in range(1, sheet.max_column + 1)}
        self.assertEqual(row["Revision Date (MM/DD/YYYY)"], "04/04/2025")

    def test_undo_restores_each_earlier_date(self) -> None:
        self.start()
        self.assertEqual(self.date_of(self.edit("revision_date", "04/04/2025")), "04/04/2025")
        self.assertIsNone(self.date_of(self.edit("revision_date", None)))
        self.assertEqual(self.date_of(self.undo()), "04/04/2025")
        self.assertEqual(self.date_of(self.undo()), "01/15/2026")


class EditValidationTest(_ReviewCase):
    def test_invalid_dates_are_refused(self) -> None:
        self.start()
        future = (datetime.now(UTC) + timedelta(days=2)).strftime("%m/%d/%Y")
        for value in ("not a date", "13/45/2026", "02/30/2025", "2025-04-04", "4/4/2025", "01/01/2099", future):
            self.edit("revision_date", value, status=400)
        detail = self.alice.request("GET", f"/api/records/{self.record_id}").json()
        self.assertEqual(self.date_of(detail), "01/15/2026")

    def test_today_and_an_emptied_date_are_accepted(self) -> None:
        self.start()
        self.assertEqual(self.date_of(self.edit("revision_date", TODAY)), TODAY)
        self.assertIsNone(self.date_of(self.edit("revision_date", "  ")))

    def test_only_a_known_jurisdiction_is_saved_in_its_standard_spelling(self) -> None:
        self.start()
        self.edit("jurisdiction", "Atlantis", status=400)
        for typed, saved in (("europe", "Europe"), ("EU", "Europe"), ("turkey", "Turkey"), (" Canada ", "Canada")):
            self.assertEqual(self.edit("jurisdiction", typed)["current_record"]["jurisdiction"]["value"], saved)
        self.assertIsNone(self.edit("jurisdiction", "")["current_record"]["jurisdiction"]["value"])


if __name__ == "__main__":
    unittest.main()
