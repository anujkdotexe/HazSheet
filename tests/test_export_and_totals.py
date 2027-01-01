"""Second code audit, medium findings (made-up data)."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api.runs import _merge_single_file_run_summary
from sds_core.extract.check_registry import list_check_metadata
from sds_core.reference import load_generic_labels
from sds_core.runtime.run.summary import BUDGET_STOP_MESSAGE
from sds_core.runtime.store.app_store import AppStore
from sds_core.runtime.store.state import StateStore

ROOT = Path(__file__).resolve().parent.parent


class TestAuditMedium(unittest.TestCase):

    def test_reference_folder_may_be_relative(self) -> None:
        self.assertEqual(load_generic_labels(Path("reference")), load_generic_labels())


    def test_syncing_unchanged_rows_does_not_query_each_record(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AppStore(Path(tmp) / "app.sqlite")
            row = {
                "record_id": "rec1", "run_id": "r1", "user_id": "u1", "unit_key": "k", "seq": 0, "file_id": "f",
                "file_name": "a.pdf", "page_from": 1, "page_to": 2, "record_json": '{"status": "Ready"}',
                "system_status": "Ready", "flagged_checks_json": "[]", "now_iso": "2026-01-01T00:00:00",
            }
            store.upsert_synced_review_record(**row)
            with patch.object(store, "_has_human_work", side_effect=AssertionError("queried")):
                store.upsert_synced_review_record(**row)
            store.close()

    def test_run_totals_include_a_single_file_rerun(self) -> None:
        def _summary(tokens: int, spend: object) -> dict:
            return {
                "files": [{"file_number": 1, "status": "Ready"}],
                "tokens": {"input_tokens": tokens, "output_tokens": 1},
                "spend_usd": spend, "spend_inr": spend, "http_requests": 2, "elapsed_seconds": 1.5,
            }

        merged = _merge_single_file_run_summary(_summary(100, 0.2), _summary(10, 0.05), file_number=1)
        self.assertEqual(merged["tokens"], {"input_tokens": 110, "output_tokens": 2})
        self.assertEqual(merged["spend_usd"], 0.25)
        self.assertEqual(merged["http_requests"], 4)
        self.assertEqual(merged["elapsed_seconds"], 3.0)
        self.assertEqual(
            _merge_single_file_run_summary(_summary(1, "unknown"), _summary(1, 0.05), file_number=1)["spend_usd"],
            "unknown",
        )

    def test_screen_wording_matches_what_the_server_sends(self) -> None:
        """The web matches some server wording with patterns; a rename on either side must fail here."""
        review = (ROOT / "web/src/pages/ReviewRecordPage.tsx").read_text(encoding="utf-8")
        block = re.search(r"const shortByCheck[^{]*\{(.*?)\};", review, re.DOTALL)
        self.assertIsNotNone(block)
        used = set(re.findall(r"^\s*(\w+):", block.group(1), re.MULTILINE))
        known = {m.get("check") or m.get("value") or m.get("key") or m.get("id") for m in list_check_metadata()}
        self.assertEqual(sorted(used - known), [])
        self.assertIn("boundaries are unclear \\(check", review)
        progress = (ROOT / "web/src/pages/RunProgressPage.tsx").read_text(encoding="utf-8")
        pattern = re.search(r"function isBudgetStop.*?return /(.*?)/i\.test", progress, re.DOTALL).group(1)
        self.assertRegex(BUDGET_STOP_MESSAGE, re.compile(pattern, re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
