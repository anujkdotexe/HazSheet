"""Small leftover defects from the code audits, each with made-up data."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.api import activity_text, matching
from app.api.runs import _add_run_totals
from sds_core.a2a.rpc_errors import A2ARpcError
from sds_core.a2a.rpc_service import RpcService


class ListTasksPageSizeTest(unittest.TestCase):
    def test_a_page_size_that_is_not_a_number_is_an_invalid_request(self) -> None:
        service = RpcService(SimpleNamespace(runs_dir=Path("unused")))
        with self.assertRaises(A2ARpcError) as caught:
            service.list_tasks({"pageSize": "ten"})
        self.assertIn("pageSize", str(caught.exception))


class RerunTimingTest(unittest.TestCase):
    def test_a_rerun_adds_its_time_to_the_run_timing(self) -> None:
        before = {"timing": {"parallel_files": 3, "elapsed_seconds": 10.0, "file_seconds_total": 25.0}}
        rerun = {"timing": {"parallel_files": 1, "elapsed_seconds": 2.0, "file_seconds_total": 2.0}}
        merged = _add_run_totals(before, rerun)
        self.assertEqual(
            merged["timing"], {"parallel_files": 3, "elapsed_seconds": 12.0, "file_seconds_total": 27.0}
        )


class ContactPagesTest(unittest.TestCase):
    def _texts(self, page_from: int, page_to: int) -> list[str]:
        row = {"run_id": "r", "file_id": "f", "record_id": "x", "page_from": page_from, "page_to": page_to}
        read = {"ok": True, "pages": [{"text": "one"}, {"text": "two"}, {"text": "three"}]}
        with (
            patch.object(matching, "_resolve_owned_run_pdf", return_value=(None, Path("made_up.pdf"))),
            patch.object(matching, "read_pdf", return_value=read),
        ):
            return matching._page_texts(None, Path("unused"), row, "owner")

    def test_a_record_without_a_page_range_is_the_whole_file(self) -> None:
        self.assertEqual(self._texts(0, 0), ["one", "two", "three"])
        self.assertEqual(self._texts(2, 3), ["two", "three"])


class ActivityDetailWordingTest(unittest.TestCase):
    def test_details_hold_no_internal_names(self) -> None:
        details = [
            activity_text.edited_field("revision_date"),
            activity_text.export_choice("ready_unapproved", "xlsx"),
            activity_text.rerun_choice("take_new"),
            activity_text.repeat_decision("different"),
            activity_text.filing_prepared("add_revision"),
            activity_text.filing_done("new_document", "D-0002", True),
        ]
        self.assertNotIn("_", json.dumps(details))


if __name__ == "__main__":
    unittest.main()
