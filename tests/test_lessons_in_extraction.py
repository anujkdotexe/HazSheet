"""Approved case memory lessons passed to extraction calls as guidance (off by default)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from sds_core.memory import (
    add_lesson,
    approve_lesson,
    disable_lesson,
    select_lessons_for_document,
)
from sds_core.runtime import excel_cli, runner
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel
from tests.test_possible_repeats import _make_16_section_sds, _make_pdf, _ready_reply

TODAY = date(2026, 12, 13)


def _lesson_payload(
    *,
    field: str = "title",
    language: str | None = "English",
    what_to_do: str = "Check Product name line on page 1.",
    example: str = "Product name: Example Chem",
    scope: str = "English SDS titles",
    trace: str = "Made-up review trace.",
) -> dict[str, object]:
    sit: dict[str, object] = {"field": field}
    if language is not None:
        sit["language"] = language
    return {
        "situation": sit,
        "what_to_do": what_to_do,
        "example": example,
        "scope": scope,
        "trace": trace,
    }


class CaseMemorySelectionAndPromptTests(unittest.TestCase):
    def test_selection_filters_proposed_disabled_language_orders_and_caps_at_3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "lessons.json"
            # L-0001: English, older
            l1 = add_lesson(_lesson_payload(field="title", language="English", what_to_do="G1"), store_path=store, today=date(2026, 12, 1))
            approve_lesson(l1["id"], by="Rev", store_path=store, today=date(2026, 12, 2))
            # L-0002: language-agnostic, newer
            l2 = add_lesson(_lesson_payload(field="suppliers", language=None, what_to_do="G2"), store_path=store, today=date(2026, 12, 1))
            approve_lesson(l2["id"], by="Rev", store_path=store, today=date(2026, 12, 10))
            # L-0003: English, newest
            l3 = add_lesson(_lesson_payload(field="revision_date", language="English", what_to_do="G3"), store_path=store, today=date(2026, 12, 1))
            approve_lesson(l3["id"], by="Rev", store_path=store, today=date(2026, 12, 12))
            # L-0004: Spanish (must not match English)
            l4 = add_lesson(_lesson_payload(field="title", language="Spanish", what_to_do="G4"), store_path=store, today=date(2026, 12, 1))
            approve_lesson(l4["id"], by="Rev", store_path=store, today=date(2026, 12, 12))
            # L-0005: English, proposed only (must not be selected)
            add_lesson(_lesson_payload(field="numbers", language="English", what_to_do="G5"), store_path=store, today=date(2026, 12, 12))
            # L-0006: English, disabled (must not be selected)
            l6 = add_lesson(_lesson_payload(field="version_number", language="English", what_to_do="G6"), store_path=store, today=date(2026, 12, 1))
            approve_lesson(l6["id"], by="Rev", store_path=store, today=date(2026, 12, 11))
            disable_lesson(l6["id"], by="Rev", store_path=store, today=date(2026, 12, 12))
            # L-0007: language-agnostic, older than L-0002 (4th eligible -> capped out)
            l7 = add_lesson(_lesson_payload(field="languages", language=None, what_to_do="G7"), store_path=store, today=date(2026, 12, 1))
            approve_lesson(l7["id"], by="Rev", store_path=store, today=date(2026, 12, 5))

            from sds_core.memory import active_lessons

            selected = select_lessons_for_document(active_lessons(store), ("English",))
            # Order: language-specific first (L-0003 newest 12-12, L-0001 12-02), then generic (L-0002 12-10); max 3.
            self.assertEqual([x["id"] for x in selected], ["L-0003", "L-0001", "L-0002"])



class CaseMemoryPipelineTests(unittest.TestCase):
    def test_memory_off_vs_on_trace_prompt_version_reuse_key_and_quote_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = _make_pdf(root / "doc.pdf", _make_16_section_sds())
            store = root / "lessons.json"
            l1 = add_lesson(
                _lesson_payload(
                    field="title",
                    language="English",
                    what_to_do="Read Product name on page 1.",
                    example="Copied From Lesson Not In PDF",
                ),
                store_path=store,
                today=TODAY,
            )
            approve_lesson(l1["id"], by="Reviewer A", store_path=store, today=TODAY)

            db_path = root / "state.db"
            # 1. Memory OFF (default)
            m_off = AgentModel([_ready_reply("Quor Cleaner")])
            recs_off = run_extraction(
                [pdf],
                m_off,
                db_path=db_path,
                run_dir=root / "run_off",
                run_id="r_shared",
                today=TODAY,

            )
            self.assertEqual(recs_off[0]["status"], "Ready")
            self.assertNotIn("APPROVED GUIDANCE", m_off.calls[0][0]["content"])

            # 2. Memory ON with same run_id & db_path -> must NOT reuse the memory-off result!
            m_on = AgentModel([_ready_reply("Quor Cleaner")])
            recs_on = run_extraction(
                [pdf],
                m_on,
                db_path=db_path,
                run_dir=root / "run_on",
                run_id="r_shared",
                today=TODAY,

                use_memory=True,
                lesson_store=store,
            )
            self.assertEqual(len(m_on.calls), 1)
            self.assertIn("APPROVED GUIDANCE", m_on.calls[0][0]["content"])
            self.assertIn("L-0001", m_on.calls[0][0]["content"])
            self.assertEqual(recs_on[0]["status"], "Ready")

            trace_lines = [
                json.loads(ln)
                for ln in (root / "run_on" / "trace.jsonl").read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
            mem_rows = [row for row in trace_lines if row.get("step") == "case_memory"]
            self.assertEqual(len(mem_rows), 1)
            self.assertIn("L-0001 v1", mem_rows[0].get("lesson_ids") or [])

            # 3. Disable lesson -> reuse key changes, so model is called again and guidance absent
            disable_lesson("L-0001", by="Reviewer A", store_path=store, today=TODAY)
            m_dis = AgentModel([_ready_reply("Quor Cleaner")])
            run_extraction(
                [pdf],
                m_dis,
                db_path=db_path,
                run_dir=root / "run_dis",
                run_id="r_shared",
                today=TODAY,

                use_memory=True,
                lesson_store=store,
            )
            self.assertEqual(len(m_dis.calls), 1)
            self.assertNotIn("APPROVED GUIDANCE", m_dis.calls[0][0]["content"])

            # 4. Quote check holds a model reply that copies a lesson's example value not in the PDF
            copied_reply = json.loads(_ready_reply("Quor Cleaner"))
            copied_reply["title"] = {
                "value": "Copied From Lesson Not In PDF",
                "as_written": "Copied From Lesson Not In PDF",
                "page": 1,
                "quote": "Product name: Copied From Lesson Not In PDF",
                "basis": "explicit",
            }
            recs_copied = run_extraction(
                [pdf],
                AgentModel([json.dumps(copied_reply)]),
                run_dir=root / "run_copied",
                run_id="r_copied",
                today=TODAY,

                use_memory=True,
                lesson_store=store,
            )
            self.assertEqual(recs_copied[0]["status"], "Needs Review")
            self.assertTrue(any("quote not found" in r for r in recs_copied[0]["review_reasons"]))

    def test_damaged_store_with_memory_on_raises_at_run_start_and_cli_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = _make_pdf(root / "doc.pdf", _make_16_section_sds())
            bad_store = root / "bad_lessons.json"
            bad_store.write_text("{damaged", encoding="utf-8")

            with self.assertRaises(ValueError):
                run_extraction(
                    [pdf],
                    AgentModel([]),
                    run_dir=root / "run_bad",
                    run_id="r_bad",
                    today=TODAY,
                    use_memory=True,
                    lesson_store=bad_store,
                )

            # Verify CLI parsers accept --memory and --lesson-store
            good_store = root / "good_lessons.json"
            l1 = add_lesson(_lesson_payload(), store_path=good_store, today=TODAY)
            approve_lesson(l1["id"], by="Rev", store_path=good_store, today=TODAY)
            with patch(
                "sds_core.runtime.runner.OllamaLocalModel.from_env",
                return_value=AgentModel([_ready_reply("Quor Cleaner")]),
            ):
                rc = runner.main([
                    str(pdf),
                    "--model", "local",
                    "--run-dir", str(root / "cli_run"),
                    "--run-id", "r_cli",
                    "--memory",
                    "--lesson-store", str(good_store),
                ])
            self.assertEqual(rc, 0)
            self.assertTrue(hasattr(excel_cli, "run_excel_pipeline"))


if __name__ == "__main__":
    unittest.main()
