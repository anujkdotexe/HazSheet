"""Agent limits, hosted error handling, trace and export privacy, and smaller fixes. Made-up data only."""

from __future__ import annotations

import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

from sds_core.a2a.task_worker import _status_per_file
from sds_core.a2a.tasks import cancel_orphaned_task
from sds_core.memory import add_lesson, approve_lesson, disable_lesson
from sds_core.memory.lessons import DEFAULT_LESSONS_PATH
from sds_core.runtime import pdf_to_excel
from sds_core.runtime.models.hosted import HostedOpenAIModel
from sds_core.runtime.models.hosted_http import (
    HostedHttpError,
    HostedWaitTooLongError,
    _extract_limit_info,
)
from sds_core.runtime.store.app_store import AppStore
from sds_core.runtime.store.state import StateStore
from sds_core.runtime.trace import sanitize_trace_event


def _hosted(ledger: Path) -> HostedOpenAIModel:
    return HostedOpenAIModel(
        base_url="https://example.invalid/v1",
        api_key="made-up",
        model_name="made-up-model",
        ledger_path=ledger,
    )


class _Body(BytesIO):
    headers: ClassVar[dict[str, str]] = {}

    def __exit__(self, *args: object) -> None:
        self.close()


class HostedErrorTest(unittest.TestCase):
    def test_a_200_body_that_is_not_json_is_recorded_and_raised_as_a_service_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.jsonl"
            model = _hosted(ledger)
            with patch.object(model._opener, "open", return_value=_Body(b"<html>busy</html>")), self.assertRaises(
                HostedHttpError
            ):
                model.generate([{"role": "user", "content": "made up"}], {"type": "object"})
            row = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual((row["outcome"], row["estimated"]), ("bad_body", True))

    def test_stop_ends_a_rate_limit_wait(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            model = _hosted(Path(td) / "ledger.jsonl")
            model.stop_check = lambda: True
            with patch("time.sleep") as slept, self.assertRaises(HostedWaitTooLongError):
                model._wait(30.0)
            slept.assert_not_called()

    def test_only_whole_daily_codes_count_as_a_daily_limit(self) -> None:
        self.assertEqual(_extract_limit_info("Limit hit, see the dailyreport page for httpd", None)[0], "rate_limit")
        self.assertEqual(_extract_limit_info("Rate limit reached on tokens per day (TPD)", None)[0], "TPD")
        self.assertEqual(_extract_limit_info("requests per day exceeded", None)[0], "RPD")


class PdfToExcelCapTest(unittest.TestCase):
    def test_a_run_without_a_cap_or_no_cap_is_refused_before_anything_starts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "made_up.pdf"
            pdf.write_bytes(b"%PDF-1.4 made up")
            with patch.object(pdf_to_excel, "run_single_pdf_helper") as run:
                self.assertEqual(pdf_to_excel.main([str(pdf)]), 1)
                run.assert_not_called()
                run.return_value = {"cancelled": True}
                pdf_to_excel.main([str(pdf), "--budget-usd", "1.5"])
                self.assertEqual(run.call_args.kwargs["budget_usd"], 1.5)


class PrivacyTest(unittest.TestCase):
    def test_agent_decision_summaries_drop_unsafe_json_keys(self) -> None:
        event = {
            "event_type": "tool_call",
            "arguments_summary": json.dumps({"pages": [1], "note": "Made Up Secret"}),
            "result_summary": json.dumps({"value": "Made Up Secret"}),
        }
        out, _ = sanitize_trace_event(event)
        self.assertNotIn("Made Up Secret", json.dumps(out))
        plain, _ = sanitize_trace_event({"event_type": "tool_call", "result_summary": "returned pages [1]"})
        self.assertEqual(plain["result_summary"], "returned pages [1]")


class SmallerFixTest(unittest.TestCase):
    def test_a_retried_upload_is_saved_once_and_bad_theme_reads_as_light(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AppStore(Path(td) / "app.sqlite")
            try:
                batch = store.create_batch("u")["batch_id"]
                first = {"file_id": "f1", "name": "a.pdf", "size_bytes": 3, "sha256": "h"}
                store.add_batch_files(batch, "u", [first])
                again = store.add_batch_files(batch, "u", [{**first, "file_id": "f2"}])
                self.assertEqual(again[0]["file_id"], "f1")
                self.assertEqual(store.batch_totals(batch, "u")[0], 1)
                store.set_user_preferences("u", text_size="small", theme="neon", high_contrast=False)
                self.assertEqual(store.get_user_preferences("u")["theme"], "light")
            finally:
                store.close()

    def test_split_file_records_keep_their_listed_file_number(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            files = [{"name": "a.pdf", "file_number": 1}, {"name": "b.pdf", "file_number": 2}]
            (run_dir / "preflight.json").write_text(json.dumps({"files": files}), encoding="utf-8")
            records = [{"file_name": "a.pdf"}, {"file_name": "a.pdf"}, {"file_name": "b.pdf"}]
            _, per_file = _status_per_file(records, run_dir)
        self.assertEqual([f["file_number"] for f in per_file], [1, 1, 2])

    def test_a_crashed_task_can_be_cancelled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run1"
            run_dir.mkdir()
            with StateStore(run_dir / "state.sqlite") as state:
                state.start_session("run1", {"a2a_task_id": "task1"})
            task = cancel_orphaned_task(Path(td), "task1")
            self.assertEqual(task["status"]["state"], "TASK_STATE_CANCELED")
            self.assertTrue((run_dir / "STOP").is_file())

    def test_disabling_a_lesson_keeps_the_approver(self) -> None:
        self.assertTrue(DEFAULT_LESSONS_PATH.is_absolute())
        payload = {
            "situation": {"field": "title"}, "what_to_do": "made up", "example": "made up",
            "scope": "made up", "trace": "made up",
        }
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "lessons.json"
            lesson = add_lesson(payload, store_path=path)
            approve_lesson(lesson["id"], by="alice", store_path=path)
            disabled = disable_lesson(lesson["id"], by="bob", store_path=path)
        self.assertEqual((disabled[0]["approver"], disabled[0]["disabled_by"]), ("alice", "bob"))


if __name__ == "__main__":
    unittest.main()
