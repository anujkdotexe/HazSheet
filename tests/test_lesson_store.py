"""Case memory lesson store and approve/disable/edit/rollback CLI (made-up data only)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from sds_core.memory import (
    LessonStoreError,
    active_lessons,
    add_lesson,
    approve_lesson,
    disable_lesson,
    edit_lesson,
    rollback_lesson,
)
from sds_core.reference import load_case_memory_settings

TODAY = date(2026, 12, 13)
PYTHON = sys.executable


def _sample_input(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "situation": {
            "field": "jurisdiction_evidence",
            "language": "English",
        },
        "what_to_do": "Check Section 15 for explicit OSHA 29 CFR 1910.1200 wording before extracting.",
        "example": "Quote: 'OSHA 29 CFR 1910.1200' -> supports United States.",
        "scope": "US SDS Section 15 jurisdiction doubts",
        "trace": "Made-up review: model quoted Section 15 OSHA header; reviewer confirmed United States.",
    }
    payload.update(overrides)
    return payload


class CaseMemoryReferenceTests(unittest.TestCase):
    def test_loader_reads_defaults_and_rejects_bad_settings(self) -> None:
        settings = load_case_memory_settings()
        self.assertEqual(settings["max_lessons_per_record"], 3)
        self.assertEqual(settings["max_what_to_do_chars"], 300)
        self.assertEqual(settings["max_example_chars"], 200)
        self.assertEqual(settings["max_trace_chars"], 300)
        self.assertEqual(settings["max_scope_chars"], 100)

        for bad_key in (
            "max_lessons_per_record",
            "max_what_to_do_chars",
            "max_example_chars",
            "max_trace_chars",
            "max_scope_chars",
        ):
            for bad_val in (0, -1, True, "3"):
                with tempfile.TemporaryDirectory() as tmp:
                    ref_dir = Path(tmp)
                    bad = dict(settings)
                    bad[bad_key] = bad_val
                    (ref_dir / "case_memory.json").write_text(json.dumps(bad), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_case_memory_settings(ref_dir)


class LessonStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "lessons.json"

    def test_missing_store_is_empty(self) -> None:
        self.assertEqual(active_lessons(self.store), [])

    def test_add_approve_edit_rollback_disable_and_versions(self) -> None:
        # Add creates v1 proposed with assigned L-0001
        v1 = add_lesson(_sample_input(), store_path=self.store, today=TODAY)
        self.assertEqual(v1["id"], "L-0001")
        self.assertEqual(v1["version"], 1)
        self.assertEqual(v1["status"], "proposed")
        self.assertIsNone(v1["approver"])
        self.assertEqual(active_lessons(self.store), [])

        # Approve v1 -> active
        v1_app = approve_lesson("L-0001", by="Reviewer A", store_path=self.store, today=TODAY)
        self.assertEqual(v1_app["status"], "active")
        self.assertEqual(v1_app["approver"], "Reviewer A")
        self.assertEqual([x["version"] for x in active_lessons(self.store)], [1])

        # Edit adds v2 proposed while v1 stays active
        v2 = edit_lesson("L-0001", _sample_input(what_to_do="Updated guidance text."), store_path=self.store, today=TODAY)
        self.assertEqual(v2["version"], 2)
        self.assertEqual(v2["status"], "proposed")
        self.assertEqual([x["version"] for x in active_lessons(self.store)], [1])

        # Approve v2 -> v2 becomes the only active version
        approve_lesson("L-0001", version=2, by="Reviewer B", store_path=self.store, today=TODAY)
        act = active_lessons(self.store)
        self.assertEqual(len(act), 1)
        self.assertEqual(act[0]["version"], 2)
        self.assertEqual(act[0]["what_to_do"], "Updated guidance text.")

        # Rollback --to 1 adds v3 proposed copied from v1; v2 stays active until v3 approved
        v3 = rollback_lesson("L-0001", to_version=1, store_path=self.store, today=TODAY)
        self.assertEqual(v3["version"], 3)
        self.assertEqual(v3["status"], "proposed")
        self.assertEqual(v3["what_to_do"], v1["what_to_do"])
        self.assertEqual([x["version"] for x in active_lessons(self.store)], [2])

        # Disable turns off all versions
        disable_lesson("L-0001", by="Reviewer B", store_path=self.store, today=TODAY)
        self.assertEqual(active_lessons(self.store), [])
        raw = json.loads(self.store.read_text(encoding="utf-8"))
        self.assertEqual(len(raw["lessons"]), 3)
        self.assertTrue(all(item["status"] == "disabled" for item in raw["lessons"]))

    def test_rejected_inputs(self) -> None:
        # Unknown extraction field
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(situation={"field": "nonexistent_field"}), store_path=self.store)

        # Disallowed situation key
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(situation={"field": "title", "check": "quote_supports_jurisdiction"}), store_path=self.store)

        # Missing required field
        bad_missing = _sample_input()
        del bad_missing["what_to_do"]
        with self.assertRaises(LessonStoreError):
            add_lesson(bad_missing, store_path=self.store)

        # Too long text
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(what_to_do="x" * 301), store_path=self.store)
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(example="x" * 201), store_path=self.store)
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(trace="x" * 301), store_path=self.store)
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(scope="x" * 101), store_path=self.store)

        # status or approver in input rejected
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(status="active"), store_path=self.store)
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(approver="Anyone"), store_path=self.store)

        # Approve without name / unknown id / unknown version
        add_lesson(_sample_input(), store_path=self.store)
        with self.assertRaises(LessonStoreError):
            approve_lesson("L-0001", by="", store_path=self.store)
        with self.assertRaises(LessonStoreError):
            approve_lesson("L-9999", by="Reviewer A", store_path=self.store)
        with self.assertRaises(LessonStoreError):
            approve_lesson("L-0001", version=99, by="Reviewer A", store_path=self.store)

    def test_damaged_store_is_not_overwritten_and_writes_are_atomic(self) -> None:
        self.store.write_text("{damaged json", encoding="utf-8")
        with self.assertRaises(LessonStoreError):
            active_lessons(self.store)
        with self.assertRaises(LessonStoreError):
            add_lesson(_sample_input(), store_path=self.store)
        self.assertEqual(self.store.read_text(encoding="utf-8"), "{damaged json")

        # Atomic write uses os.replace
        clean_store = self.root / "atomic.json"
        with patch("sds_core.memory.lessons.os.replace", wraps=os.replace) as mock_replace:
            add_lesson(_sample_input(), store_path=clean_store)
            self.assertEqual(mock_replace.call_count, 1)


class MemoryCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root / "lessons.json"

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [PYTHON, "-m", "sds_core.memory.cli", "--store", str(self.store), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_lifecycle_and_error_exit_codes_without_traceback(self) -> None:
        in_file = self.root / "corr.json"
        in_file.write_text(json.dumps(_sample_input()), encoding="utf-8")

        res_add = self._run_cli("add", "--file", str(in_file))
        self.assertEqual(res_add.returncode, 0, res_add.stderr)
        self.assertIn("L-0001", res_add.stdout)

        res_app = self._run_cli("approve", "L-0001", "--by", "Reviewer A")
        self.assertEqual(res_app.returncode, 0, res_app.stderr)

        res_list = self._run_cli("list")
        self.assertEqual(res_list.returncode, 0, res_list.stderr)
        self.assertIn("L-0001", res_list.stdout)

        res_show = self._run_cli("show", "L-0001")
        self.assertEqual(res_show.returncode, 0, res_show.stderr)
        self.assertIn("active", res_show.stdout)

        res_rb = self._run_cli("rollback", "L-0001", "--to", "1")
        self.assertEqual(res_rb.returncode, 0, res_rb.stderr)

        res_dis = self._run_cli("disable", "L-0001", "--by", "Reviewer A")
        self.assertEqual(res_dis.returncode, 0, res_dis.stderr)

        # User mistake -> non-zero exit, clear one-line error, no Traceback
        res_bad = self._run_cli("show", "L-9999")
        self.assertNotEqual(res_bad.returncode, 0)
        self.assertNotIn("Traceback", res_bad.stderr)
        self.assertTrue(res_bad.stderr.strip())

        res_no_by = self._run_cli("approve", "L-0001", "--by", "  ")
        self.assertNotEqual(res_no_by.returncode, 0)
        self.assertNotIn("Traceback", res_no_by.stderr)


if __name__ == "__main__":
    unittest.main()
