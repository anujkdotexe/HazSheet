"""Fresh review findings (re-run conflicts, opened rows, exports, Stop, budget resume). Made-up data only."""

from __future__ import annotations

import io
import json
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import openpyxl

from sds_core.runtime.model import FakeModel
from sds_core.runtime.models.hosted_http import HostedWaitTooLongError
from sds_core.runtime.spend.budget import BudgetExceededError
from tests import test_review_and_files as trf
from tests.agent_replies import AgentModel
from tests.test_review_and_files import (
    _AppClient,
    _make_pdf_bytes,
    _reply_json,
    _sds_page,
    _wait_run_done,
)

_READY = json.dumps({"status": "Ready", "doubts": []})


def _replies() -> FakeModel:
    return AgentModel(replies=[_reply_json("Alpha"), _READY])


def _stopped() -> HostedWaitTooLongError:
    return HostedWaitTooLongError(
        status_code=429, limit_type="stopped", wait_seconds=30.0, max_wait_seconds=60.0, message="Stopped by request"
    )


def _doubtful_reply() -> str:
    return _reply_json("Alpha", quote_product="Product name: Something else")


class _AppCase(unittest.TestCase):
    _setup_app = trf.TestReviewStorageAndFiles._setup_app

    def _one_record(self) -> tuple[Any, _AppClient, str, dict[str, Any], Path]:
        app, alice, _, data_dir = self._setup_app(_replies)
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{batch}/files",
            files=[("files", ("a.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)
        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        return app, alice, run_id, rec, data_dir

    def _newer_output(self, data_dir: Path, run_id: str, title: str) -> None:
        path = data_dir / "runs" / run_id / "records.json"
        records = json.loads(path.read_text(encoding="utf-8"))
        records[0]["title"]["value"] = title
        path.write_text(json.dumps(records), encoding="utf-8")

    def _get(self, alice: _AppClient, rec_id: str) -> dict[str, Any]:
        return alice.request("GET", f"/api/records/{rec_id}").json()

    def _edit(self, alice: _AppClient, rec: dict[str, Any], title: str) -> dict[str, Any]:
        res = alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/edit",
            json_body={"field": "title", "value": title, "version": rec["version"]},
        )
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def _export(self, alice: _AppClient, run_id: str, mode: str, fmt: str) -> bytes:
        res = alice.request("POST", f"/api/runs/{run_id}/export", json_body={"mode": mode, "format": fmt})
        self.assertEqual(res.status_code, 200, res.text)
        return res.content


def _sheet(xlsx: bytes, name: str) -> list[tuple[Any, ...]]:
    wb = openpyxl.load_workbook(io.BytesIO(xlsx), read_only=True)
    rows = list(wb[name].iter_rows(values_only=True)) if name in wb.sheetnames else []
    wb.close()
    return rows


class RerunConflictTest(_AppCase):
    def _conflict(self) -> tuple[_AppClient, str, dict[str, Any], Path]:
        _, alice, run_id, rec, data_dir = self._one_record()
        self._edit(alice, rec, "My title")
        self._newer_output(data_dir, run_id, "New title")
        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        self.assertTrue(rec["rerun_conflict"])
        return alice, run_id, rec, data_dir

    def _resolve(self, alice: _AppClient, rec: dict[str, Any], choice: str, version: int | None = None) -> Any:
        return alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/rerun",
            json_body={"choice": choice, "version": rec["version"] if version is None else version},
        )

    def test_every_export_holds_a_conflicted_row_out_and_says_why(self) -> None:
        alice, run_id, _, _ = self._conflict()
        for mode in ("ready_only", "ready_unapproved", "everything"):
            book = self._export(alice, run_id, mode, "xlsx")
            self.assertEqual(len(_sheet(book, "Results")), 1, mode)
            held = _sheet(book, "Not exported")
            self.assertEqual(held[1][0], "a.pdf", mode)
            self.assertIn("re-run", str(held[1][-1]), mode)
        archive = zipfile.ZipFile(io.BytesIO(self._export(alice, run_id, "everything", "zip")))
        self.assertEqual(archive.namelist(), ["results.xlsx"])

    def test_keep_my_version_clears_the_flag_and_stays_cleared(self) -> None:
        alice, run_id, rec, _ = self._conflict()
        self.assertEqual(self._resolve(alice, rec, "keep", rec["version"] - 1).status_code, 409)
        kept = self._resolve(alice, rec, "keep").json()
        self.assertFalse(kept["rerun_conflict"])
        self.assertEqual(kept["current_record"]["title"]["value"], "My title")
        self.assertEqual(kept["events"][-1]["event_type"], "rerun_resolved")
        again = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        self.assertFalse(again["rerun_conflict"])

    def test_take_new_replaces_the_row_and_old_edits_cannot_be_undone_onto_it(self) -> None:
        alice, _, rec, _ = self._conflict()
        taken = self._resolve(alice, rec, "take_new").json()
        self.assertFalse(taken["rerun_conflict"])
        self.assertEqual(taken["current_record"]["title"]["value"], "New title")
        self.assertEqual(taken["lifecycle"], "Not reviewed")
        undo = alice.request("POST", f"/api/records/{rec['record_id']}/undo", json_body={"version": taken["version"]})
        self.assertEqual(undo.status_code, 400, undo.text)

    def test_a_row_the_newer_run_dropped_can_be_removed_from_export(self) -> None:
        _, alice, run_id, rec, data_dir = self._one_record()
        self._edit(alice, rec, "My title")
        path = data_dir / "runs" / run_id / "records.json"
        records = json.loads(path.read_text(encoding="utf-8"))
        records[0]["file_id"], records[0]["file_hash"], records[0]["file_name"] = "", "", "other.pdf"
        path.write_text(json.dumps(records), encoding="utf-8")
        rows = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        old = next(r for r in rows if r["record_id"] == rec["record_id"])
        self.assertTrue(old["rerun_conflict"])
        self.assertIsNone(old["rerun_record"])
        removed = self._resolve(alice, old, "take_new").json()
        self.assertFalse(removed["rerun_conflict"])
        self.assertTrue(removed["rerun_removed"])
        held = _sheet(self._export(alice, run_id, "everything", "xlsx"), "Not exported")
        self.assertEqual(len(held), 2)
        back = self._resolve(alice, removed, "keep").json()
        self.assertFalse(back["rerun_removed"])

    def test_an_exported_row_is_read_only(self) -> None:
        _, alice, run_id, rec, data_dir = self._one_record()
        alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "version": rec["version"], "note": "ok"},
        )
        self._export(alice, run_id, "ready_only", "xlsx")
        self._newer_output(data_dir, run_id, "New title")
        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        self.assertTrue(rec["rerun_conflict"])
        self.assertEqual(self._resolve(alice, rec, "keep").status_code, 400)


class OpenedRowTest(_AppCase):
    def test_a_row_only_opened_takes_the_new_result(self) -> None:
        app, alice, run_id, rec, data_dir = self._one_record()
        opened = alice.request("POST", f"/api/records/{rec['record_id']}/open").json()
        self.assertFalse(app.state.store.file_has_human_edits(run_id, opened_file_id(app, run_id), "alice"))
        self._newer_output(data_dir, run_id, "New title")
        rows = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        self.assertFalse(rows[0]["rerun_conflict"])
        self.assertEqual(rows[0]["current_record"]["title"]["value"], "New title")
        self.assertGreater(rows[0]["version"], opened["version"])

    def test_a_row_with_a_lifecycle_decision_is_kept(self) -> None:
        app, alice, run_id, rec, data_dir = self._one_record()
        alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Sent back", "version": rec["version"], "note": "look again"},
        )
        self.assertTrue(app.state.store.file_has_human_edits(run_id, opened_file_id(app, run_id), "alice"))
        self._newer_output(data_dir, run_id, "New title")
        rows = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        self.assertTrue(rows[0]["rerun_conflict"])


def opened_file_id(app: Any, run_id: str) -> str:
    return str(app.state.store.get_run(run_id, "alice")["files"][0]["file_id"])


class EverythingZipTest(_AppCase):
    def test_failed_files_are_in_the_zip_with_their_real_lifecycle(self) -> None:
        _, alice, _, _ = self._setup_app(lambda: AgentModel(replies=["not json", "not json"]))
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{batch}/files",
            files=[("files", ("a.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)
        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        self.assertEqual(rec["system_status"], "Failed")
        alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Sent back", "version": rec["version"], "note": "rescan"},
        )
        archive = zipfile.ZipFile(io.BytesIO(self._export(alice, run_id, "everything", "zip")))
        self.assertEqual(len([n for n in archive.namelist() if n.startswith("pdfs/")]), 1)
        header, row = _sheet(archive.read("results.xlsx"), "Results")[:2]
        self.assertEqual(row[header.index("Review state")], "Sent back")
        self.assertEqual(row[header.index("Review note")], "rescan")


class BudgetMessageTest(_AppCase):
    def test_a_budget_stop_message_is_the_one_the_screen_reads(self) -> None:
        def _over(*args: Any, **kwargs: Any) -> Any:
            raise BudgetExceededError(spent_usd=1.0, budget_usd=1.0, estimated_next_usd=1.0)

        _, alice, _, _ = self._setup_app(_replies)
        batch = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{batch}/files",
            files=[("files", ("a.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf"))],
        )
        with patch("app.api.runs.run_extraction", _over):
            run_id = alice.request("POST", f"/api/batches/{batch}/run", json_body={"confirm": True}).json()["run_id"]
            run = _wait_run_done(alice, run_id)
        self.assertEqual(run["message"], "Spending limit reached.")


if __name__ == "__main__":
    unittest.main()
