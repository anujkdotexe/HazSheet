"""Refuse lessons on fields without a quote check."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sds_core.memory import (
    LessonStoreError,
    active_lessons,
    add_lesson,
    approve_lesson,
    disable_lesson,
    edit_lesson,
    list_lessons,
    rollback_lesson,
    select_lessons_for_document,
    show_lesson,
)
from sds_core.reference import load_case_memory_settings
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel
from tests.test_possible_repeats import _make_16_section_sds, _make_pdf, _ready_reply

TODAY = date(2026, 12, 13)
REFUSED_FIELDS = (
    "container",
    "doc_type",
    "format_type",
    "has_exposure_scenario",
    "incomplete",
    "revision_date_kind",
    "sections_found",
    "starting_page",
    "doubts",
)


def _payload(field: str) -> dict[str, object]:
    return {
        "situation": {"field": field, "language": "English"},
        "what_to_do": "Check the printed label on page 1.",
        "example": "Label: Example",
        "scope": "English SDS",
        "trace": "Made-up trace.",
    }


class UnquotedFieldRefusalTests(unittest.TestCase):
    def test_refused_fields_rejected_at_add_and_edit_while_allowed_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "lessons.json"
            for field in REFUSED_FIELDS:
                with self.assertRaises(LessonStoreError) as ctx:
                    add_lesson(_payload(field), store_path=store, today=TODAY)
                self.assertIn("no quote check", str(ctx.exception))

            # Allowed field still works, and edit to a refused field is rejected
            entry = add_lesson(_payload("title"), store_path=store, today=TODAY)
            approve_lesson(entry["id"], by="Rev", store_path=store, today=TODAY)
            with self.assertRaises(LessonStoreError) as ctx2:
                edit_lesson(entry["id"], _payload("doc_type"), store_path=store, today=TODAY)
            self.assertIn("no quote check", str(ctx2.exception))

    def test_stored_unquoted_lesson_loads_lists_disables_never_approves_or_selects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "lessons.json"
            store.write_text(
                json.dumps(
                    {
                        "lessons": [
                            {
                                "id": "L-0001",
                                "version": 1,
                                "status": "active",
                                "situation": {"field": "doc_type", "language": "English"},
                                "what_to_do": "Old unquoted lesson.",
                                "example": "SDS",
                                "scope": "Old store",
                                "trace": "Made-up trace.",
                                "approver": "Old Rev",
                                "created": "2026-12-01",
                                "date": "2026-12-01",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            # list / show work on stored unquoted lesson
            listed = list_lessons(store)
            self.assertEqual(len(listed), 1)
            self.assertEqual(len(show_lesson("L-0001", store_path=store)), 1)

            # select_lessons_for_document never returns it
            self.assertEqual(select_lessons_for_document(active_lessons(store), ("English",)), [])

            # prompt stays byte-identical to memory off
            pdf = _make_pdf(root / "doc.pdf", _make_16_section_sds())
            m_off = AgentModel([_ready_reply("Quor Cleaner")])
            run_extraction([pdf], m_off, run_dir=root / "off", run_id="r_off", today=TODAY)
            m_on = AgentModel([_ready_reply("Quor Cleaner")])
            run_extraction(
                [pdf],
                m_on,
                run_dir=root / "on",
                run_id="r_on",
                today=TODAY,

                use_memory=True,
                lesson_store=store,
            )
            pat = re.compile(r"<(/?)sds_document_[0-9a-f]+>")
            self.assertEqual(
                pat.sub(r"<\1sds_document_NONCE>", m_on.calls[0][0]["content"]),
                pat.sub(r"<\1sds_document_NONCE>", m_off.calls[0][0]["content"]),
            )
            self.assertNotIn("APPROVED GUIDANCE", m_on.calls[0][0]["content"])

            # approve and rollback+approve are refused
            with self.assertRaises(LessonStoreError):
                approve_lesson("L-0001", version=1, by="Rev", store_path=store, today=TODAY)
            rb = rollback_lesson("L-0001", to_version=1, store_path=store, today=TODAY)
            with self.assertRaises(LessonStoreError):
                approve_lesson("L-0001", version=rb["version"], by="Rev", store_path=store, today=TODAY)

            # disable still works
            disabled = disable_lesson("L-0001", by="Rev", store_path=store, today=TODAY)
            self.assertTrue(all(item["status"] == "disabled" for item in disabled))

    def test_loader_rejects_bad_fields_without_quote_check(self) -> None:
        base_cfg = json.loads(Path("reference/case_memory.json").read_text(encoding="utf-8"))
        for bad_val in ([], "doc_type", [123], ["not_a_schema_field"]):
            with tempfile.TemporaryDirectory() as tmp:
                ref_dir = Path(tmp)
                bad_cfg = dict(base_cfg)
                bad_cfg["fields_without_quote_check"] = bad_val
                (ref_dir / "case_memory.json").write_text(json.dumps(bad_cfg), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_case_memory_settings(ref_dir)


if __name__ == "__main__":
    unittest.main()
