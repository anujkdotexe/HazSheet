"""The same file content under different names (made-up PDFs, AgentModel, no hosted calls).

An exact copy takes the earlier rows without the model, as Needs Review and Repeat. Where the earlier listing gave no
finished rows, the copy is the agent's to judge. A resumed run never pays for a finished listing again.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import openpyxl

from sds_core.extract.fields import SdsRecord
from sds_core.runtime.excel_cli import run_excel_pipeline
from sds_core.runtime.model import HostedHttpError, HostedWaitTooLongError
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.state import compute_file_hash
from tests.agent_replies import AgentModel, JudgingModel, is_gap_warning
from tests.test_extractor_runner import _create_sds_pdf, _good_reply_json
from tests.test_kits import (
    COVER,
    PART_A,
    PART_B,
    REPLIES,
    _make_pdf,
)

TODAY = date(2026, 12, 9)
NOTE = "Same file as "
REPEAT = "Repeat"
def _notes(rec: dict) -> list[str]:
    return [d for d in rec.get("doubts", []) if d.startswith(NOTE) and ":" not in d]  # the note, not the reason


def _repeat_reason(first_name: str) -> str:
    """The reason code gives a row it took without the model."""
    return f"Same file as {first_name}: its rows were taken without reading it again"


def _is_repeat(rec: dict, first_name: str) -> bool:
    """True when the row is a Needs Review repeat of first_name, settled by code or by the agent."""
    return (
        rec["status"] == "Needs Review"
        and rec.get("case_type") == REPEAT
        and any(_repeat_reason(first_name) in r or f"Repeats {first_name}" in r for r in rec["review_reasons"])
    )


class _WaitModel(JudgingModel):
    """Raise a long rate-limit wait on the n-th call."""

    def __init__(self, replies: list[str], fail_on: int) -> None:
        super().__init__(replies=replies)
        self.fail_on, self.seen = fail_on, 0

    def generate(self, messages, **kwargs):
        self.seen += not is_gap_warning(messages)  # calls are counted by the reply each one asks for
        if self.seen == self.fail_on and not is_gap_warning(messages):
            raise HostedWaitTooLongError(status_code=429, limit_type="requests", wait_seconds=999.0, max_wait_seconds=1.0)
        return super().generate(messages, **kwargs)


class _FailingModel(JudgingModel):
    """The provider answers with an error on the given calls."""

    def __init__(self, replies: list[str], fail: set[int]) -> None:
        super().__init__(replies=replies)
        self.fail, self.seen = fail, 0

    def generate(self, messages, **kwargs):
        self.seen += not is_gap_warning(messages)
        if self.seen in self.fail and not is_gap_warning(messages):
            raise HostedHttpError("HTTP 500", status_code=500)
        return super().generate(messages, **kwargs)


class SameContentTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _copies(self, names: list[str], *, pages: list[str] | None = None) -> list[Path]:
        first = self.root / names[0]
        if pages is None:
            _create_sds_pdf(first)
        else:
            _make_pdf(first, pages)
        paths = [first]
        for name in names[1:]:
            (self.root / name).write_bytes(first.read_bytes())
            paths.append(self.root / name)
        return paths

    def _other(self, path: Path, tag: str) -> None:
        """A made-up SDS with different content that the default good reply still fits."""
        _create_sds_pdf(
            path,
            lines=[
                "SAFETY DATA SHEET",
                "Section 1: Identification of the substance or mixture",
                "Product Name: Made-Up Solvent Alpha",
                "Manufacturer: Example Chemical Co.",
                "Revision Date: 01/15/2026",
                "Section 15: Regulatory information - United States",
                f"Internal code {tag}",
            ],
        )

    def _run(self, paths: list[Path], model: AgentModel, *, run_id: str = "r1", with_state: bool = True, **kw):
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

    def test_two_names_are_two_marked_rows_with_one_model_call(self) -> None:
        paths = self._copies(["first_name.pdf", "second_name.pdf"])
        model = JudgingModel([_good_reply_json()])
        recs = self._run(paths, model)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual([r["file_name"] for r in recs], ["first_name.pdf", "second_name.pdf"])
        self.assertEqual(recs[0]["status"], "Ready")
        self.assertIsNone(recs[0].get("case_type"))
        self.assertTrue(_is_repeat(recs[1], "first_name.pdf"))
        self.assertEqual(_notes(recs[0]), [])
        self.assertEqual(_notes(recs[1]), [NOTE + "first_name.pdf"])
        self.assertEqual(recs[1]["title"], recs[0]["title"])  # values still copied so a person can compare
        self.assertEqual(recs[1]["manufacturers"], recs[0]["manufacturers"])
        summary = self._summary()
        self.assertEqual((summary["total_files"], summary["reused_count"], summary["repeat_copy_count"]), (2, 0, 1))
        self.assertEqual(summary["counts_per_status"], {"Ready": 1, "Needs Review": 1})
        self.assertEqual([o["file_number"] for o in summary["files"]], [1, 2])
        self.assertEqual(summary["files"][1]["status"], "Needs Review")

    def test_without_state_store_a_copy_still_takes_the_rows(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        model = JudgingModel([_good_reply_json()])
        recs = self._run(paths, model, with_state=False)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(_notes(recs[1]), [NOTE + "a.pdf"])

    def test_three_copies_give_three_rows(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf", "c.pdf"])
        model = JudgingModel([_good_reply_json()])
        recs = self._run(paths, model)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual([r["file_name"] for r in recs], ["a.pdf", "b.pdf", "c.pdf"])
        self.assertEqual([len(_notes(r)) for r in recs], [0, 1, 1])
        self.assertEqual(_notes(recs[2]), [NOTE + "a.pdf"])
        self.assertEqual([r["status"] for r in recs], ["Ready", "Needs Review", "Needs Review"])
        self.assertTrue(_is_repeat(recs[1], "a.pdf") and _is_repeat(recs[2], "a.pdf"))

    def test_repeat_listed_first_still_works(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        recs = self._run([paths[1], paths[0]], JudgingModel([_good_reply_json()]))
        self.assertEqual([r["file_name"] for r in recs], ["b.pdf", "a.pdf"])
        self.assertEqual([len(_notes(r)) for r in recs], [0, 1])
        self.assertEqual(_notes(recs[1]), [NOTE + "b.pdf"])
        self.assertEqual(recs[0]["status"], "Ready")
        self.assertTrue(_is_repeat(recs[1], "b.pdf"))

    def test_a_failed_first_listing_leaves_the_second_to_the_agent(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        model = _FailingModel([_good_reply_json()], fail={1})
        recs = self._run(paths, model)
        self.assertEqual(model.seen, 2)
        self.assertEqual([r["status"] for r in recs], ["Failed", "Needs Review"])
        self.assertEqual(_notes(recs[1]), [NOTE + "a.pdf"])
        self.assertTrue(_is_repeat(recs[1], "a.pdf"))

    def test_needs_review_original_gives_needs_review_repeat(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        reply = json.loads(_good_reply_json())
        reply["doubts"] = ["The maker is not clear"]
        recs = self._run(paths, JudgingModel([json.dumps(reply)]))
        self.assertEqual(recs[0]["status"], "Needs Review")
        self.assertEqual(recs[1]["status"], "Needs Review")
        self.assertTrue(_is_repeat(recs[1], "a.pdf"))
        self.assertIsNone(recs[0].get("case_type"))
        self.assertEqual(len(_notes(recs[1])), 1)

    def test_kit_original_gives_marked_components_and_kit_row(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"], pages=[COVER, *PART_A, *PART_B])
        model = JudgingModel(REPLIES * 2)
        recs = self._run(paths, model)
        self.assertEqual(len(model.calls), 4)
        self.assertEqual([r["kit_role"] for r in recs], ["Component", "Component", "Kit"] * 2)
        self.assertEqual([len(_notes(r)) for r in recs], [0, 0, 0, 1, 1, 1])
        self.assertEqual([r["file_name"] for r in recs], ["a.pdf"] * 3 + ["b.pdf"] * 3)
        self.assertEqual([r["status"] for r in recs][3:], ["Needs Review"] * 3)
        self.assertEqual([r.get("case_type") for r in recs], [None] * 3 + [REPEAT] * 3)
        self.assertTrue(all(_is_repeat(r, "a.pdf") for r in recs[3:]))
        self.assertEqual(self._summary()["kit_count"], 2)

    def test_same_kit_content_gives_each_name_its_own_kit_id(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"], pages=[COVER, *PART_A, *PART_B])
        model = JudgingModel(REPLIES * 2)
        recs = self._run(paths, model)
        first_ids = {r["kit_id"] for r in recs[:3]}
        second_ids = {r["kit_id"] for r in recs[3:]}
        self.assertEqual((len(first_ids), len(second_ids)), (1, 1))  # a kit and its components still share one id
        self.assertTrue(first_ids.isdisjoint(second_ids))
        content_id = f"KIT-{compute_file_hash(paths[0])[:8]}"
        self.assertEqual(first_ids, {content_id})  # the first listing keeps the content-level id
        self.assertTrue(second_ids.pop().startswith(content_id))
        self.assertEqual([len(_notes(r)) for r in recs], [0, 0, 0, 1, 1, 1])  # marker unchanged
        self.assertEqual([r.get("case_type") for r in recs], [None] * 3 + [REPEAT] * 3)  # ids and tag are separate
        again = self._run(paths, JudgingModel([]))  # saved results reused: same ids, no model call
        self.assertEqual([r["kit_id"] for r in again], [r["kit_id"] for r in recs])
        self.assertEqual([len(_notes(r)) for r in again], [0, 0, 0, 1, 1, 1])
        self.assertEqual([r.get("case_type") for r in again], [None] * 3 + [REPEAT] * 3)

    def test_same_name_listed_twice_for_a_kit_gets_two_ids(self) -> None:
        paths = self._copies(["a.pdf"], pages=[COVER, *PART_A, *PART_B])
        recs = self._run([paths[0], paths[0]], JudgingModel(REPLIES * 2))
        self.assertEqual(len({r["kit_id"] for r in recs[:3]}), 1)
        self.assertNotEqual(recs[0]["kit_id"], recs[3]["kit_id"])

    def test_same_name_twice_has_no_marker(self) -> None:
        paths = self._copies(["a.pdf"])
        model = _FailingModel([_good_reply_json()], fail={1})
        recs = self._run([paths[0], paths[0]], model)
        self.assertEqual(model.seen, 2)
        self.assertEqual([r["file_name"] for r in recs], ["a.pdf", "a.pdf"])
        self.assertEqual([r["status"] for r in recs], ["Failed", "Needs Review"])
        self.assertEqual([len(_notes(r)) for r in recs], [0, 0])
        self.assertEqual([r.get("case_type") for r in recs], [None, REPEAT])  # the agent was told, though no note is added

    def test_different_content_is_not_marked(self) -> None:
        a, b = self.root / "a.pdf", self.root / "b.pdf"
        _create_sds_pdf(a)
        self._other(b, "Other")
        model = JudgingModel([_good_reply_json(), _good_reply_json()])
        recs = self._run([a, b], model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([len(_notes(r)) for r in recs], [0, 0])
        self.assertEqual([r["status"] for r in recs], ["Ready", "Ready"])
        self.assertEqual([r.get("case_type") for r in recs], [None, None])

    def test_resume_of_a_stopped_run_keeps_all_rows(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf", "c.pdf"])
        other = self.root / "z.pdf"
        self._other(other, "Zed")
        listed = [paths[0], other, paths[1], paths[2]]
        stopper = _WaitModel([_good_reply_json(), _good_reply_json()], fail_on=2)
        first = self._run(listed, stopper)
        self.assertEqual([r["file_name"] for r in first], ["a.pdf", "z.pdf", "b.pdf", "c.pdf"])
        self.assertEqual([r["status"] for r in first][:2], ["Ready", "Not Done"])
        self.assertEqual([r["status"] for r in first][2:], ["Not Done", "Not Done"])
        self.assertEqual([len(_notes(r)) for r in first], [0, 0, 1, 1])
        model = JudgingModel([_good_reply_json()] * 3)
        second = self._run(listed, model)
        self.assertEqual(len(model.calls), 1)  # only the other file; both copies take a.pdf's rows
        self.assertEqual([r["status"] for r in second], ["Ready", "Ready", "Needs Review", "Needs Review"])
        self.assertEqual([r.get("case_type") for r in second], [None, None, REPEAT, REPEAT])
        self.assertEqual([len(_notes(r)) for r in second], [0, 0, 1, 1])
        self.assertEqual(_notes(second[3]), [NOTE + "a.pdf"])

    def test_resume_of_a_finished_run_marks_again_and_makes_no_call(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        self._run(paths, JudgingModel([_good_reply_json()]))
        model = JudgingModel([_good_reply_json()])
        recs = self._run(paths, model)
        self.assertEqual(len(model.calls), 0)
        self.assertEqual([len(_notes(r)) for r in recs], [0, 1])
        self.assertEqual([r["status"] for r in recs], ["Ready", "Needs Review"])  # the saved judgement is reused
        self.assertTrue(_is_repeat(recs[1], "a.pdf"))
        summary = self._summary()
        self.assertEqual((summary["total_files"], summary["reused_count"], summary["repeat_copy_count"]), (2, 2, 1))

    def test_failed_listings_are_run_again_on_resume(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        self._run(paths, _FailingModel([], fail={1}))
        model = JudgingModel([_good_reply_json()] * 2)
        recs = self._run(paths, model)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual([r["status"] for r in recs], ["Ready", "Needs Review"])
        self.assertEqual(len(_notes(recs[1])), 1)
        self.assertTrue(_is_repeat(recs[1], "a.pdf"))

    def test_early_stop_still_notes_the_repeat(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        o1, o2 = self.root / "o1.pdf", self.root / "o2.pdf"
        self._other(o1, "One")
        self._other(o2, "Two")
        model = _FailingModel([_good_reply_json()], fail={1, 2})
        recs = self._run([o1, o2, paths[0], paths[1]], model, early_stop_limit=2)
        self.assertEqual([r["status"] for r in recs], ["Failed"] * 4)
        self.assertTrue(self._summary()["stopped_early"])
        self.assertEqual([len(_notes(r)) for r in recs], [0, 0, 0, 1])
        self.assertEqual([r.get("case_type") for r in recs], [None] * 4)

    def test_rate_limit_stop_notes_the_not_done_repeat(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        recs = self._run(paths, _WaitModel([_good_reply_json()], fail_on=1))
        self.assertEqual([r["status"] for r in recs], ["Not Done", "Not Done"])
        self.assertEqual([len(_notes(r)) for r in recs], [0, 1])
        self.assertEqual([r.get("case_type") for r in recs], [None, None])  # nothing read, nothing judged

    def test_excel_pipeline_has_a_row_per_name_with_the_note(self) -> None:
        folder = self.root / "pdfs"
        folder.mkdir()
        _create_sds_pdf(folder / "first_name.pdf")
        (folder / "second_name.pdf").write_bytes((folder / "first_name.pdf").read_bytes())
        wb = openpyxl.Workbook()
        wb.active.append(["first_name.pdf"])
        wb.active.append(["second_name.pdf"])
        wb.save(self.root / "in.xlsx")
        model = JudgingModel([_good_reply_json()])
        info = run_excel_pipeline(
            self.root / "in.xlsx", folder, self.root / "out.xlsx", run_dir=self.root / "run", run_id="x1", model=model
        )
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(info["total_listed"], 2)
        out = openpyxl.load_workbook(self.root / "out.xlsx")
        rows = list(out["Results"].iter_rows(values_only=True))
        body = [dict(zip(rows[0], r)) for r in rows[1:]]
        self.assertEqual([r["File Name"] for r in body], ["first_name.pdf", "second_name.pdf"])
        self.assertEqual([r["Status"] for r in body], ["Ready", "Needs Review"])
        self.assertEqual([r["Case Type"] for r in body], [None, REPEAT])
        self.assertIn(_repeat_reason("first_name.pdf"), body[1]["Review Reason"])
        self.assertNotIn("Same file as", body[0]["Model Notes"] or "")
        self.assertIn("Same file as first_name.pdf", body[1]["Model Notes"])
        review_rows = list(out["Needs Review"].iter_rows(values_only=True))
        self.assertEqual([r[review_rows[0].index("File Name")] for r in review_rows[1:]], ["second_name.pdf"])
        summary = dict(out["Run summary"].iter_rows(values_only=True))
        self.assertEqual((summary["Total listed"], summary["Reused"], summary["Repeat copies"]), (2, 0, 1))
        self.assertEqual((summary["Ready"], summary["Needs Review"]), (1, 1))
        self.assertEqual(len(list(out["Evidence"].iter_rows(values_only=True))) > 2, True)

    def test_excel_pipeline_failed_original_gives_failed_repeat_rows(self) -> None:
        folder = self.root / "pdfs"
        folder.mkdir()
        _create_sds_pdf(folder / "a.pdf")
        (folder / "b.pdf").write_bytes((folder / "a.pdf").read_bytes())
        wb = openpyxl.Workbook()
        wb.active.append(["a.pdf"])
        wb.active.append(["b.pdf"])
        wb.save(self.root / "in.xlsx")
        run_excel_pipeline(
            self.root / "in.xlsx", folder, self.root / "out.xlsx", run_dir=self.root / "run", run_id="x2",
            model=AgentModel(["bad json"] * 8),
        )
        out = openpyxl.load_workbook(self.root / "out.xlsx")
        rows = list(out["Results"].iter_rows(values_only=True))
        body = [dict(zip(rows[0], r)) for r in rows[1:]]
        self.assertEqual([r["Status"] for r in body], ["Failed", "Failed"])
        self.assertIn("Same file as a.pdf", body[1]["Model Notes"])
        self.assertEqual([r["Case Type"] for r in body], [None, None])
        self.assertEqual(len(list(out["Needs Review"].iter_rows(values_only=True))), 3)

    def test_repeat_of_a_not_an_sds_file_stays_not_an_sds_and_is_tagged(self) -> None:
        first = self.root / "memo.pdf"
        _create_sds_pdf(
            first,
            lines=[
                "General Commercial Shipping Notice",
                "This commercial shipping document describes standard delivery terms, payment schedules,",
                "and warehouse pickup instructions for general freight shipments.",
            ],
        )
        (self.root / "memo_copy.pdf").write_bytes(first.read_bytes())
        reply = json.loads(_good_reply_json())
        reply["doc_type"] = "Other"
        model = JudgingModel([json.dumps(reply)])
        recs = self._run([first, self.root / "memo_copy.pdf"], model)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual([r["status"] for r in recs], ["Not an SDS", "Needs Review"])
        self.assertEqual([r.get("case_type") for r in recs], [None, REPEAT])
        self.assertEqual(_notes(recs[1]), [NOTE + "memo.pdf"])

    def test_the_agent_judgement_stands_when_it_says_not_a_repeat(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        with patch("sds_core.runtime.run.file.mark_read_with"):  # earlier rows that do not say what read them
            recs = self._run(paths, AgentModel([_good_reply_json()] * 2))
        self.assertEqual([r["status"] for r in recs], ["Ready", "Ready"])
        self.assertEqual([r.get("case_type") for r in recs], [None, None])
        self.assertEqual(_notes(recs[1]), [NOTE + "a.pdf"])  # the fact is still shown


    def test_marker_holds_names_only(self) -> None:
        paths = self._copies(["a.pdf", "b.pdf"])
        recs = self._run(paths, JudgingModel([_good_reply_json()]))
        origin = recs[1]["doubt_origins"][-1]
        self.assertEqual(origin["check"], "same_file")
        self.assertFalse(origin["causes_review"])
        self.assertEqual(origin["reason"], NOTE + "a.pdf")
        self.assertNotIn("Made-Up Solvent", origin["reason"])


_FIXED_HASH_PATCH = None


def setUpModule() -> None:
    """Fix the code-and-reference hash so a source file edited mid-test (for instance by another working
    session) cannot make a saved result "code_or_reference_changed" and fail a resume test."""
    global _FIXED_HASH_PATCH
    _FIXED_HASH_PATCH = patch("sds_core.runtime.run.context.compute_code_and_reference_hash", return_value="test-fixed-hash")
    _FIXED_HASH_PATCH.start()


def tearDownModule() -> None:
    if _FIXED_HASH_PATCH is not None:
        _FIXED_HASH_PATCH.stop()


if __name__ == "__main__":
    unittest.main()
