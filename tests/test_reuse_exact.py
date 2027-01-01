"""An exact copy of an earlier file: its rows are taken without the model; otherwise the agent is offered them.

Made-up PDFs.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from sds_core.memory import add_lesson, approve_lesson
from sds_core.runtime.model import HostedHttpError
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.app_store import AppStore
from tests.agent_replies import AgentModel, is_gap_warning, with_others
from tests.test_extractor_runner import _create_sds_pdf, _good_reply_json
from tests.test_kits import COVER, PART_A, PART_B, REPLIES, _make_pdf

TODAY = date(2026, 12, 9)


def _reuse(*choices: tuple[str, str | None]) -> str:
    """The agent's action: one (status, case_type) for each earlier record."""
    rows = [
        {"record": number, "case_type": case, "status": status,
         "review_reason": "Repeats the earlier file" if status == "Needs Review" else None}
        for number, (status, case) in enumerate(choices, 1)
    ]
    return json.dumps({"tool": "reuse_record", "reason": "the same bytes", "notes": None, "records": rows})


class _Recorder(AgentModel):
    """Keeps the form of each request and fails on the given calls."""

    def __init__(self, replies: list[str], fail: int = 0) -> None:
        super().__init__(replies=replies)
        self.schemas: list[dict] = []
        self.fail, self.seen = fail, 0

    def generate(self, messages, response_schema=None):
        self.seen += not is_gap_warning(messages)
        if self.seen == self.fail and not is_gap_warning(messages):
            raise HostedHttpError("HTTP 500", status_code=500)
        if not is_gap_warning(messages):  # one form kept for each reply asked for
            self.schemas.append(response_schema or {})
        return super().generate(messages, response_schema)

    def offered(self, call: int) -> bool:
        return "reuse_record" in self.schemas[call]["properties"]["tool"]["enum"]


class ReuseExactCopyTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self._read_with: list[dict] = []

    def _copies(self, pages: list[str] | None = None) -> list[Path]:
        first, second = self.root / "a.pdf", self.root / "b.pdf"
        if pages is None:
            _create_sds_pdf(first)
        else:
            _make_pdf(first, pages)
        second.write_bytes(first.read_bytes())
        return [first, second]

    def _run(self, paths: list[Path], model: AgentModel, **more: object) -> list[dict]:
        more.setdefault("run_dir", self.root / "runs" / "r1")
        return run_extraction(paths, model, run_id="r1", today=TODAY, **more)

    def _run_asking(self, paths: list[Path], model: AgentModel) -> list[dict]:
        """A run whose earlier rows do not say what they were read with, so the agent is asked about the copy."""
        with patch("sds_core.runtime.run.file.mark_read_with"):
            return self._run(paths, model)

    def _person(self, lifecycle: str) -> None:
        """A person's corrected version of a.pdf's row, as the review screen keeps it."""
        corrected = {
            "file_name": "a.pdf", "page_from": 1, "page_to": 1, "doc_type": "SDS", "status": "Needs Review",
            "title": {"value": "Corrected Name", "page": 1, "edited": True, "original_value": "Old Name"},
            "review_origins": [{"reason": "Title differs", "check": "brain_value_differs", "field": "Title"}],
            "conversion_events": self._read_with,
        }
        (self.root / "runs").mkdir(exist_ok=True)
        with AppStore(self.root / "app.sqlite") as store:
            store.upsert_synced_review_record(
                record_id="x", run_id="r1", user_id="u", unit_key="k", seq=0, file_id="f", file_name="a.pdf",
                page_from=1, page_to=1, record_json=json.dumps(corrected), system_status=lifecycle,
                flagged_checks_json="[]", now_iso="2026-12-09T00:00:00+00:00",
            )

    def test_an_exact_repeat_takes_the_rows_without_the_model(self) -> None:
        model = AgentModel([_good_reply_json()])
        first, second = self._run(self._copies(), model)
        self.assertEqual(len(model.calls), 1)
        for key in ("title", "manufacturers", "revision_date", "jurisdiction"):
            self.assertEqual(second[key], first[key], key)
        self.assertEqual((second["file_name"], second["case_type"], second["status"]), ("b.pdf", "Repeat", "Needs Review"))
        self.assertIn("Same file as a.pdf: its rows were taken without reading it again", second["review_reasons"])
        summary = json.loads((self.root / "runs" / "r1" / "run_summary.json").read_text(encoding="utf-8"))
        self.assertEqual([f["status"] for f in summary["files"]], [first["status"], "Needs Review"])
        self.assertEqual(summary["files"][1]["input_tokens"], 0)
        self.assertIn("exact_repeat", (self.root / "runs" / "r1" / "trace.jsonl").read_text(encoding="utf-8"))

    def test_the_earlier_agents_own_doubt_still_holds_the_repeat(self) -> None:
        doubting = {**json.loads(_good_reply_json()), "doubts": ["The made-up doubt"]}
        _, second = self._run(self._copies(), AgentModel([json.dumps(doubting)]))
        self.assertIn("Model doubt: The made-up doubt", second["review_reasons"])

    def test_the_persons_corrected_version_is_carried_over(self) -> None:
        paths = self._copies()
        first = self._run(paths[:1], AgentModel([_good_reply_json()]), run_dir=self.root / "other" / "r1")
        self._read_with = [e for e in first[0]["conversion_events"] if e["rule"] == "read_with"]
        self._person("Needs Review")
        model = AgentModel([_good_reply_json()])
        _, second = self._run(paths, model)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(second["title"]["value"], "Corrected Name")
        self.assertNotIn("Title differs", second["review_reasons"])  # the person's change answers that check
        self.assertEqual((second["status"], second["case_type"]), ("Needs Review", "Repeat"))

    def test_changed_lessons_send_the_copy_to_the_agent(self) -> None:
        paths = self._copies()
        store = self.root / "lessons.jsonl"
        memory = {"use_memory": True, "lesson_store": store, "memory_in_reuse_key": False}
        self._run(paths[:1], AgentModel([_good_reply_json()]), **memory)
        lesson = add_lesson(
            {"situation": {"field": "title", "language": None}, "what_to_do": "Read the made-up title block.",
             "example": "Product name: Made-Up", "scope": "any", "trace": "made-up"},
            store_path=store,
        )
        approve_lesson(lesson["id"], by="Made Up Reviewer", store_path=store)
        model = _Recorder([_reuse(("Needs Review", "Repeat"))])
        _, second = self._run(paths, model, **memory)  # a.pdf is finished; b.pdf is read under the new lessons
        self.assertEqual(len(model.calls), 1)
        self.assertTrue(model.offered(0))
        self.assertEqual(second["case_type"], "Repeat")

    def test_a_file_run_again_by_a_person_goes_to_the_agent(self) -> None:
        paths = self._copies()
        first = self._run(paths, AgentModel([_good_reply_json()]))
        self._read_with = [e for e in first[0]["conversion_events"] if e["rule"] == "read_with"]
        self._person("Needs Review")
        model = _Recorder([_reuse(("Ready", None))])
        self._run(paths[1:], model, listed_number=2, db_path=self.root / "again.sqlite")
        self.assertEqual(len(model.calls), 1)
        self.assertTrue(model.offered(0))

    def test_the_agent_is_offered_the_rows_without_page_text(self) -> None:
        model = _Recorder([_good_reply_json(), _reuse(("Needs Review", "Repeat"))])
        first, second = self._run_asking(self._copies(), model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual((model.offered(0), model.offered(-1)), (False, True))
        asked = "\n".join(str(m["content"]) for m in model.calls[1])
        self.assertIn("Earlier record 1", asked)
        self.assertNotIn("--- PAGE 1", asked)
        self.assertEqual(second["title"], first["title"])
        self.assertIn("Model asks for review: Repeats the earlier file", second["review_reasons"])
        self.assertIn("Same file as a.pdf", second["doubts"])

    def test_the_agent_sets_the_status_and_case_type(self) -> None:
        _, second = self._run_asking(self._copies(), AgentModel([_good_reply_json(), _reuse(("Ready", None))]))
        self.assertEqual((second["status"], second["case_type"]), ("Ready", None))

    def test_the_agent_may_read_the_copy_instead(self) -> None:
        other = json.loads(_good_reply_json())
        other["title"] = {**other["title"], "value": "Made-Up", "as_written": "Made-Up"}
        model = AgentModel([_good_reply_json(), json.dumps(other)])
        _, second = self._run_asking(self._copies(), model)
        self.assertEqual(second["title"]["value"], "Made-Up")

    def test_a_malformed_choice_is_refused(self) -> None:
        model = AgentModel([_good_reply_json(), _reuse(), _reuse(("Ready", None))])
        _, second = self._run_asking(self._copies(), model)
        self.assertEqual(second["status"], "Ready")
        self.assertIn("Not accepted", str(model.calls[2]))

    def test_a_failed_first_listing_gives_a_normal_run(self) -> None:
        model = _Recorder([_good_reply_json()], fail=1)
        first, second = self._run(self._copies(), model)
        self.assertEqual(first["status"], "Failed")
        self.assertFalse(model.offered(-1))
        self.assertEqual(second["title"]["value"] is None, False)

    def test_a_resumed_run_calls_nothing(self) -> None:
        paths = self._copies()
        before = self._run(paths, AgentModel([_good_reply_json()]))
        again = AgentModel([])
        after = self._run(paths, again)
        self.assertEqual(len(again.calls), 0)
        self.assertEqual([r["title"] for r in after], [r["title"] for r in before])

    def test_several_sds_of_one_file_are_all_reused(self) -> None:
        pages = [*PART_A, *PART_B]
        replies = [with_others(REPLIES[2], (1, 2), (3, 4)), REPLIES[3]]
        paths = self._copies(pages)
        model = AgentModel(replies)
        records = self._run(paths, model)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual([(r["file_name"], r["page_from"], r["page_to"]) for r in records],
                         [("a.pdf", 1, 2), ("a.pdf", 3, 4), ("b.pdf", 1, 2), ("b.pdf", 3, 4)])
        self.assertEqual([r["title"]["value"] for r in records[2:]], [r["title"]["value"] for r in records[:2]])
        self.assertEqual([r["case_type"] for r in records[2:]], ["Repeat", "Repeat"])
        self.assertEqual([r["boundary_verdict"] for r in records], ["several"] * 4)
        again = AgentModel([])
        self.assertEqual(len(self._run(paths, again)), 4)
        self.assertEqual(len(again.calls), 0)

    def test_a_kit_is_reused_whole(self) -> None:
        paths = self._copies([COVER, *PART_A, *PART_B])
        model = AgentModel([*REPLIES])
        records = self._run(paths, model)
        self.assertEqual(len(model.calls), 4)
        first, second = records[:3], records[3:]
        self.assertEqual([r["kit_role"] for r in second], ["Component", "Component", "Kit"])
        self.assertEqual([r["title"] for r in second], [r["title"] for r in first])
        self.assertEqual(len({r["kit_id"] for r in second}), 1)
        self.assertNotEqual(second[0]["kit_id"], first[0]["kit_id"])
        again = AgentModel([])
        self.assertEqual([r["kit_role"] for r in self._run(paths, again)], [r["kit_role"] for r in records])
        self.assertEqual(len(again.calls), 0)

    def test_the_agent_is_shown_the_persons_corrected_version(self) -> None:
        paths = self._copies()
        self._person("Needs Review")
        model = AgentModel([_good_reply_json(), _reuse(("Ready", None))])
        _, second = self._run_asking(paths, model)
        asked = "\n".join(str(m["content"]) for m in model.calls[1])
        self.assertIn("a person changed: title", asked)
        self.assertEqual(second["title"]["value"], "Corrected Name")
        self.assertEqual(second["status"], "Ready")


if __name__ == "__main__":
    unittest.main()
