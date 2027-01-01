"""A near-identical copy of an earlier file (same cleaned text, other bytes) is a repeat.

Made-up PDFs (reportlab), FakeModel only, no hosted call. Exact byte repeats stay Task 123 and 138 (test_same_content).
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import openpyxl
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.runtime.excel_cli import run_excel_pipeline
from sds_core.runtime.model import FakeModel
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.state import compute_file_hash
from tests.agent_replies import JudgingModel
from tests.test_extractor_runner import (
    _create_all_scan_pdf,
    _create_mixed_scan_pdf,
    _good_reply_json,
)
from tests.test_kits import COVER, MAKER, PART_A, PART_B, REPLIES, _reply, _sds
from tests.test_same_content import _FailingModel, _WaitModel

TODAY = date(2026, 12, 9)
REPEAT = "Repeat"
NEAR_NOTE = "Near-identical to "
EXACT_NOTE = "Same file as "
CHECK = "near_duplicate_check"
BASE = _sds("Quor Cleaner", "01/25/2024")
REPLY = _reply("Quor Cleaner", "01/25/2024")
_SHORT = f"SAFETY DATA SHEET\nProduct Name: Quor Cleaner\nSDS No: ZB-1\nRevision Date: 01/25/2024\nManufacturer: {MAKER}"


def _reason(first_name: str) -> str:
    return f"Repeats {first_name}"


def _notes(rec: dict, prefix: str) -> list[str]:
    return [d for d in rec.get("doubts", []) if d.startswith(prefix)]


def _checks(rec: dict) -> list[str]:
    """The check names of a row's review origins."""
    return [o.get("check", "") for o in rec.get("review_origins", [])]


def _is_near_repeat(rec: dict, first_name: str) -> bool:
    """A Needs Review row the agent called a repeat of first_name, with the note naming that file."""
    return (
        rec["status"] == "Needs Review"
        and rec.get("case_type") == REPEAT
        and any(_reason(first_name) in reason for reason in rec["review_reasons"])
    )


class NearDuplicateTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _pdf(self, name: str, pages: list[str], *, x: int = 54, top: int = 740, step: int = 14, tag: str = "") -> Path:
        """A made-up PDF; layout and metadata can differ so the bytes differ while the text stays."""
        path = self.root / name
        pdf = canvas.Canvas(str(path), pagesize=letter)
        pdf.setTitle(tag or name)
        pdf.setAuthor(f"author of {name}")
        for text in pages:
            for row, line in enumerate(text.splitlines()):
                pdf.drawString(x, top - step * row, line)
            pdf.showPage()
        pdf.save()
        return path

    def _footers(self, a: str, b: str) -> list[str]:
        return [BASE[0].replace("Page 1 of 2", a), BASE[1].replace("Page 2 of 2", b)]

    def _run(self, paths: list[Path], model: FakeModel, *, run_id: str = "r1", with_state: bool = True, **kw):
        return run_extraction(
            paths,
            model,
            run_dir=(self.root / "run") if with_state else None,
            run_id=run_id,
            today=TODAY,

            **kw,
        )

    def _summary(self) -> dict:
        return json.loads((self.root / "run" / "run_summary.json").read_text(encoding="utf-8"))

    def _preflight(self) -> dict:
        return json.loads((self.root / "run" / "preflight.json").read_text(encoding="utf-8"))

    def test_same_text_other_bytes_is_a_near_duplicate_judged_by_the_agent(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", BASE, x=60, step=15)
        self.assertNotEqual(compute_file_hash(a), compute_file_hash(b))
        model = JudgingModel([REPLY])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r["file_name"] for r in recs], ["a.pdf", "b.pdf"])
        self.assertIsNone(recs[0].get("case_type"))
        self.assertEqual(_notes(recs[0], NEAR_NOTE) + _notes(recs[0], EXACT_NOTE), [])
        self.assertNotIn(CHECK, [o["check"] for o in recs[0]["review_origins"]])
        self.assertTrue(_is_near_repeat(recs[1], "a.pdf"))
        self.assertEqual(recs[1]["title"], recs[0]["title"])  # values copied so a person can compare
        summary = self._summary()
        self.assertEqual((summary["total_files"], summary["reused_count"], summary["repeat_copy_count"]), (2, 0, 1))
        pf = self._preflight()
        self.assertEqual((pf["counts"]["same_content"], pf["counts"]["near_duplicate"]), (0, 1))
        self.assertEqual(pf["files"][1]["same_content_as"], 1)
        self.assertTrue(pf["files"][1]["near_duplicate"])

    def test_the_near_copy_is_judged_with_or_without_saved_state(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", BASE, x=70)
        for with_state in (True, False):
            recs = self._run([a, b], JudgingModel([REPLY]), run_id=f"s{with_state}", with_state=with_state)
            self.assertEqual([r["status"] for r in recs][1], "Needs Review")
            self.assertTrue(_is_near_repeat(recs[1], "a.pdf"))

    def test_the_first_name_listed_is_the_original_in_either_order(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", BASE, x=70)
        recs = self._run([b, a], JudgingModel([REPLY]))
        self.assertEqual([r["file_name"] for r in recs], ["b.pdf", "a.pdf"])
        self.assertIsNone(recs[0].get("case_type"))
        self.assertTrue(_is_near_repeat(recs[1], "b.pdf"))

    def test_page_numbers_and_footers_that_differ_still_match(self) -> None:
        a = self._pdf("a.pdf", BASE)
        variants = [
            self._pdf("b.pdf", self._footers("Page 1 of 3", "Page 2 of 3")),
            self._pdf("c.pdf", self._footers("1/2", "2/2")),
            self._pdf("d.pdf", self._footers("1", "2")),
            self._pdf("e.pdf", self._footers("PAGE 1 OF 9", "page 2")),
        ]
        model = JudgingModel([REPLY])
        recs = self._run([a, *variants], model)
        self.assertEqual(len(model.calls), 5)
        self.assertEqual([r.get("case_type") for r in recs], [None, REPEAT, REPEAT, REPEAT, REPEAT])
        self.assertTrue(all(_is_near_repeat(r, "a.pdf") for r in recs[1:]))

    def test_one_changed_word_is_not_a_repeat(self) -> None:
        a = self._pdf("a.pdf", BASE)
        changed = [BASE[0].replace("3. COMPOSITION", "3. COMPOSITIONS"), BASE[1]]
        b = self._pdf("b.pdf", changed)
        model = JudgingModel([REPLY, REPLY])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r.get("case_type") for r in recs], [None, None])
        self.assertEqual([_notes(r, NEAR_NOTE) for r in recs], [[], []])
        self.assertNotIn(_reason("a.pdf"), recs[1]["review_reasons"])
        self.assertNotIn("near_duplicate_check", _checks(recs[1]))

    def test_one_changed_digit_is_not_a_repeat(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", [BASE[0].replace("01/25/2024", "01/26/2024"), BASE[1]])
        model = JudgingModel([REPLY, _reply("Quor Cleaner", "01/26/2024")])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r.get("case_type") for r in recs], [None, None])

    def test_a_changed_number_alone_on_a_line_in_the_middle_of_a_page_is_not_a_repeat(self) -> None:
        """A table cell that holds only a number is content: it is not mistaken for a page number."""
        def with_cell(value: str) -> list[str]:
            lines = BASE[0].splitlines()
            return ["\n".join([*lines[:3], value, *lines[3:]]), BASE[1]]

        a = self._pdf("a.pdf", with_cell("30"))
        b = self._pdf("b.pdf", with_cell("35"))
        model = JudgingModel([REPLY, REPLY])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r.get("case_type") for r in recs], [None, None])
        self.assertTrue(all("near_duplicate_check" not in _checks(r) for r in recs))

    def test_a_footer_with_other_text_is_not_cleaned_so_it_is_not_a_match(self) -> None:
        """Only standalone page-number lines are removed: a footer with a name in it that differs is a real difference."""
        a = self._pdf("a.pdf", self._footers("Example Co - Page 1 of 2", "Example Co - Page 2 of 2"))
        b = self._pdf("b.pdf", self._footers("Example Co - Page 1 of 3", "Example Co - Page 2 of 3"))
        model = JudgingModel([REPLY, REPLY])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r.get("case_type") for r in recs], [None, None])


    def test_very_short_text_is_not_a_repeat(self) -> None:
        a = self._pdf("a.pdf", [_SHORT])
        b = self._pdf("b.pdf", [_SHORT], x=70)
        self.assertNotEqual(compute_file_hash(a), compute_file_hash(b))
        model = JudgingModel([REPLY, REPLY])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r.get("case_type") for r in recs], [None, None])
        self.assertTrue(all("near_duplicate_check" not in _checks(r) for r in recs))

    def test_an_exact_copy_and_a_near_copy_are_each_handled_once(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self.root / "b.pdf"
        b.write_bytes(a.read_bytes())
        c = self._pdf("c.pdf", BASE, x=66)
        model = JudgingModel([REPLY])
        recs = self._run([a, b, c], model)
        self.assertEqual(len(model.calls), 2)  # the exact copy takes the rows; the near copy is read
        self.assertEqual([d for d in _notes(recs[1], EXACT_NOTE) if ":" not in d], [EXACT_NOTE + "a.pdf"])
        self.assertEqual(_notes(recs[1], NEAR_NOTE), [])
        self.assertIn(EXACT_NOTE + "a.pdf", " ".join(recs[1]["review_reasons"]))
        self.assertTrue(_is_near_repeat(recs[2], "a.pdf"))
        pf = self._preflight()["counts"]
        self.assertEqual((pf["same_content"], pf["near_duplicate"]), (1, 1))

    def test_a_near_copy_of_a_near_copy_points_at_the_first_file(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", BASE, x=60)
        c = self._pdf("c.pdf", self._footers("1/9", "2/9"))
        recs = self._run([a, b, c], JudgingModel([REPLY]))
        self.assertTrue(_is_near_repeat(recs[1], "a.pdf") and _is_near_repeat(recs[2], "a.pdf"))

    def test_kit_near_copy_keeps_its_own_kit_id_and_is_marked(self) -> None:
        a = self._pdf("a.pdf", [COVER, *PART_A, *PART_B])
        b = self._pdf("b.pdf", [COVER, *PART_A, *PART_B], x=60)
        model = JudgingModel(REPLIES * 2)
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 8)
        self.assertEqual([r["kit_role"] for r in recs], ["Component", "Component", "Kit"] * 2)
        self.assertEqual([r.get("case_type") for r in recs], [None] * 3 + [REPEAT] * 3)
        first_ids, second_ids = {r["kit_id"] for r in recs[:3]}, {r["kit_id"] for r in recs[3:]}
        self.assertEqual((len(first_ids), len(second_ids)), (1, 1))
        self.assertEqual(first_ids, {f"KIT-{compute_file_hash(a)[:8]}"})
        self.assertEqual(second_ids, {f"KIT-{compute_file_hash(b)[:8]}-2"})
        self.assertTrue(all(_is_near_repeat(r, "a.pdf") for r in recs[3:]))
        self.assertEqual(self._summary()["kit_count"], 2)

    def test_resume_of_a_finished_run_marks_again_and_makes_no_call(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", BASE, x=60)
        self._run([a, b], JudgingModel([REPLY]))
        model = JudgingModel([REPLY])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 0)
        self.assertEqual([r["status"] for r in recs][1], "Needs Review")
        self.assertTrue(_is_near_repeat(recs[1], "a.pdf"))
        summary = self._summary()
        self.assertEqual((summary["total_files"], summary["reused_count"], summary["repeat_copy_count"]), (2, 2, 1))

    def test_resume_of_a_stopped_run_keeps_all_rows_and_marks_the_copy(self) -> None:
        a = self._pdf("a.pdf", BASE)
        z = self._pdf("z.pdf", [t.replace("Quor Cleaner", "Vim Grease") for t in BASE])
        b = self._pdf("b.pdf", BASE, x=60)
        listed = [a, z, b]
        first = self._run(listed, _WaitModel([REPLY, _reply("Vim Grease", "01/25/2024")], fail_on=2))
        self.assertEqual([r["status"] for r in first][1], "Not Done")
        self.assertEqual(first[2]["status"], "Not Done")
        model = JudgingModel([_reply("Vim Grease", "01/25/2024"), REPLY])
        second = self._run(listed, model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r.get("case_type") for r in second], [None, None, REPEAT])
        self.assertTrue(_is_near_repeat(second[2], "a.pdf"))

    def test_a_not_done_near_copy_stays_not_done_and_is_tagged(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", BASE, x=60)
        recs = self._run([a, b], _WaitModel([REPLY], fail_on=1))
        self.assertEqual([r["status"] for r in recs], ["Not Done", "Not Done"])
        self.assertEqual([r.get("case_type") for r in recs], [None, None])
        self.assertEqual(_notes(recs[1], NEAR_NOTE), [NEAR_NOTE + "a.pdf"])
        self.assertNotIn(_reason("a.pdf"), recs[1]["review_reasons"])

    def test_a_failed_original_leaves_the_near_copy_to_the_agent(self) -> None:
        a = self._pdf("a.pdf", BASE)
        b = self._pdf("b.pdf", BASE, x=60)
        model = _FailingModel([_good_reply_json()], fail={1})
        recs = self._run([a, b], model)
        self.assertEqual(model.seen, 2)
        self.assertEqual([r["status"] for r in recs], ["Failed", "Needs Review"])
        self.assertEqual([r.get("case_type") for r in recs], [None, REPEAT])
        self.assertEqual(_notes(recs[1], NEAR_NOTE), [NEAR_NOTE + "a.pdf"])

    def test_a_not_an_sds_near_copy_stays_not_an_sds_and_is_tagged(self) -> None:
        lines = (
            "General Commercial Shipping Notice\n"
            "This commercial shipping document describes standard delivery terms, payment schedules,\n"
            "and warehouse pickup instructions for general freight shipments and returned goods.\n"
            "Carriers collect parcels from the loading dock between eight in the morning and noon."
        )
        reply = json.loads(_good_reply_json())
        reply["doc_type"] = "Other"
        a = self._pdf("memo.pdf", [lines])
        b = self._pdf("memo_copy.pdf", [lines], x=70)
        model = JudgingModel([json.dumps(reply)])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([r["status"] for r in recs], ["Not an SDS", "Not an SDS"])
        self.assertEqual([r.get("case_type") for r in recs], [None, REPEAT])
        self.assertEqual(_notes(recs[1], NEAR_NOTE), [NEAR_NOTE + "memo.pdf"])
        self.assertNotIn("near_duplicate_check", _checks(recs[1]))  # nothing for a person to review on a non-SDS

    def test_files_over_the_page_limit_are_never_near_duplicates(self) -> None:
        """An over-limit file is not read, so it has no text to compare: each keeps its own page-limit row."""
        pages = [BASE[0]] * 31
        a = self._pdf("a.pdf", pages)
        b = self._pdf("b.pdf", pages, x=60)
        model = JudgingModel([])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 0)
        self.assertEqual([r["status"] for r in recs], ["Needs Review", "Needs Review"])
        self.assertEqual([r.get("case_type") for r in recs], [None, None])
        self.assertEqual(self._preflight()["counts"]["near_duplicate"], 0)

    def test_names_do_not_decide_different_words_stay_separate(self) -> None:
        """Names never decide: a file whose name suggests a copy but whose words differ stays separate."""
        a = self._pdf("alpha.pdf", BASE)
        b = self._pdf("alpha_copy.pdf", [BASE[0].replace("Quor", "Zyx"), BASE[1].replace("Quor", "Zyx")])
        recs = self._run([a, b], JudgingModel([REPLY, _reply("Zyx Cleaner", "01/25/2024")]))
        self.assertEqual([r.get("case_type") for r in recs], [None, None])

    def test_a_near_copy_under_the_same_name_in_another_folder_is_still_marked(self) -> None:
        """Other bytes mean another file, so unlike an exact repeat of one path it is marked even with the same name."""
        (self.root / "one").mkdir()
        (self.root / "two").mkdir()
        a = self._pdf("one/doc.pdf", BASE)
        b = self._pdf("two/doc.pdf", BASE, x=66)
        recs = self._run([a, b], JudgingModel([REPLY]))
        self.assertEqual([r["file_name"] for r in recs], ["doc.pdf", "doc.pdf"])
        self.assertTrue(_is_near_repeat(recs[1], "doc.pdf"))
        self.assertIsNone(recs[0].get("case_type"))

    def test_excel_pipeline_shows_case_type_note_and_reason(self) -> None:
        folder = self.root / "pdfs"
        folder.mkdir()
        for name, pdf_x in (("first_name.pdf", 54), ("second_name.pdf", 66)):
            pdf = canvas.Canvas(str(folder / name), pagesize=letter)
            pdf.setTitle(name)
            for text in BASE:
                for row, line in enumerate(text.splitlines()):
                    pdf.drawString(pdf_x, 740 - 14 * row, line)
                pdf.showPage()
            pdf.save()
        wb = openpyxl.Workbook()
        wb.active.append(["first_name.pdf"])
        wb.active.append(["second_name.pdf"])
        wb.save(self.root / "in.xlsx")
        model = JudgingModel([REPLY])
        run_excel_pipeline(
            self.root / "in.xlsx", folder, self.root / "out.xlsx", run_dir=self.root / "run", run_id="x1", model=model
        )
        self.assertEqual(len(model.calls), 2)
        rows = list(openpyxl.load_workbook(self.root / "out.xlsx")["Results"].iter_rows(values_only=True))
        body = [dict(zip(rows[0], r)) for r in rows[1:]]
        self.assertEqual([r["Case Type"] for r in body], [None, REPEAT])
        self.assertEqual(body[1]["Status"], "Needs Review")
        self.assertIn(_reason("first_name.pdf"), body[1]["Review Reason"])
        self.assertIn(NEAR_NOTE + "first_name.pdf", body[1]["Model Notes"])
        self.assertNotIn("Near-identical", body[0]["Model Notes"] or "")


_FIXED_HASH_PATCH = None


def setUpModule() -> None:
    """Fix the code-and-reference hash so a source file edited mid-test cannot invalidate a saved result."""
    global _FIXED_HASH_PATCH
    _FIXED_HASH_PATCH = patch("sds_core.runtime.run.context.compute_code_and_reference_hash", return_value="test-fixed-hash")
    _FIXED_HASH_PATCH.start()


def tearDownModule() -> None:
    if _FIXED_HASH_PATCH is not None:
        _FIXED_HASH_PATCH.stop()


if __name__ == "__main__":
    unittest.main()
