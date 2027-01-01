"""Brain mode: the agent chooses its own path; code keeps permissions, limits and the hard limits.

A fake model plays the agent. All files, names and numbers are made up.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sds_core.brain import limits
from sds_core.brain.entry import extract_sds
from sds_core.brain.pages import Pages
from sds_core.brain.record import check_ranges
from sds_core.brain.run import extract_with_brain
from sds_core.brain.text import cut_off
from sds_core.read.table_rows import PageText
from sds_core.runtime.model import ModelResponse
from sds_core.runtime.trace import TraceWriter

MAKER = "Quillon Demo Coatings Ltd"
TODAY = date(2026, 1, 10)
PAGE_1 = (
    "SAFETY DATA SHEET\nProduct name: Demo Gloss\nSupplier: Quillon Demo Coatings Ltd\n"
    "Revision date: 25 January 2024\nThis sheet follows the United States OSHA Hazard Communication Standard."
)


def value(text: str | None = None, quote: str | None = None, *, page: int = 1, printed: str | None = None,
          confidence: str = "high") -> dict[str, Any]:
    filled = text is not None
    return {
        "value": text, "as_written": (printed or text) if filled else None, "page": page if filled else None,
        "quote": quote, "reason": "labelled on the page" if filled else None, "confidence": confidence,
    }


def record(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "doc_type": "SDS",
        "title": value("Demo Gloss", "Product name: Demo Gloss"),
        "manufacturers": [value(MAKER, f"Supplier: {MAKER}")],
        "suppliers": [value(MAKER, f"Supplier: {MAKER}")],
        "company_from_logo": False,
        "languages": [value("English")],
        "jurisdiction": value(
            "United States", "This sheet follows the United States OSHA Hazard Communication Standard."
        ),
        "jurisdiction_source": "stated",
        "revision_date": {
            **value("01/25/2024", "Revision date: 25 January 2024", printed="25 January 2024"),
            "day": 25, "month": 1, "year": 2024,
        },
        "revision_date_kind": "revision",
        "version_number": value(),
        "numbers": [],
        "sds_identifiers": [],
        "container": "Single",
        "has_exposure_scenario": False,
        "starting_page": None,
        "format_type": "16-section",
        "sections_found": 16,
        "incomplete": False,
        "several_sds": False,
        "doubts": [],
        "status": "Ready",
        "review_reason": None,
        "hint_answers": [],
    }
    base.update(changes)
    return base


def act(tool: str, reason: str = "because", **arguments: Any) -> str:
    return json.dumps({"tool": tool, "reason": reason, **arguments})


class Fake:
    """A model that answers from a function of the messages it was given; "lead" is the one agent."""

    model_name = "fake-brain-model"
    is_hosted = False
    supports_images = True

    def __init__(self, reply: Callable[[str, list[dict[str, Any]]], str]) -> None:
        self.reply = reply
        self.seen: list[tuple[str, list[dict[str, Any]]]] = []

    def generate(self, messages: list, **kwargs: Any) -> ModelResponse:
        system = messages[0]["content"]
        assert system.startswith("You are the lead")
        agent = "lead"
        self.seen.append((agent, messages))
        return ModelResponse(
            text=self.reply(agent, messages), model_name=self.model_name, input_tokens=10, output_tokens=5,
            elapsed_seconds=0.0,
        )


def script(**replies: list[str]) -> Fake:
    queues = {agent: list(items) for agent, items in replies.items()}
    # The last reply stands: an agent told of a gap may simply submit the same again.
    return Fake(lambda agent, _messages: queues[agent].pop(0) if len(queues[agent]) > 1 else queues[agent][0])


def page_info(*texts: str, scanned: list[int] | None = None, hidden: str = "") -> dict[str, Any]:
    page_texts = {n: PageText(t, hidden=hidden if n == 1 else "") for n, t in enumerate(texts, 1)}
    return {
        "page_texts": page_texts, "unreadable_pages": [], "unresolved_box_pages": [],
        "scanned_pages": scanned or [],
    }


def run(model: Fake, info: dict[str, Any], **kwargs: Any) -> Any:
    found, _events = extract_with_brain(
        info, model, file_name="demo.pdf", run_date=TODAY, events=[], **kwargs
    )
    return found


def reasons(found: Any) -> set[str]:
    return {o["check"] for o in found.review_origins}


class PathTest(unittest.TestCase):
    def test_two_files_take_different_paths_and_the_trace_shows_why(self) -> None:
        clear = script(lead=[act("get_pages", "Read page 1.", pages=[1]), act("submit", "All there.", record=record())])
        two_dates = PAGE_1 + "\nPrinted on 03 February 2024"
        doubtful = script(
            lead=[
                act("search_text", "Find every date.", query="date"),
                act("get_pages", "Read the page.", pages=[1]),
                act("check_draft", "Two dates.", record=record()),
                act("submit", "The printed label settles it.", record=record()),
            ],
        )
        with tempfile.TemporaryDirectory() as folder:
            writer = TraceWriter(Path(folder) / "trace.jsonl")
            first = run(clear, page_info(PAGE_1), trace_writer=writer, file_id="one")
            second = run(doubtful, page_info(two_dates), trace_writer=writer, file_id="two")
            entries = [json.loads(line) for line in (Path(folder) / "trace.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual((first.status, second.status), ("Ready", "Ready"))

        def path(file_id: str) -> list[tuple[str, str]]:
            return [
                (e["agent"], e["tool"]) for e in entries
                if e.get("file_id") == file_id and e.get("event_type") in ("tool_call", "submit")
            ]

        self.assertEqual(path("one"), [("brain", "get_pages"), ("brain", "submit")])
        self.assertEqual(path("two"), [
            ("brain", "search_text"), ("brain", "get_pages"), ("brain", "check_draft"), ("brain", "submit"),
        ])
        self.assertIn("Find every date.", [e.get("reason") for e in entries])
        self.assertNotIn(MAKER, json.dumps(entries))  # no file text or values in the trace

    def test_the_agent_sees_no_page_text_until_it_asks_and_is_never_forced_to_submit(self) -> None:
        model = script(lead=[
            act("get_pages", pages=[1]), act("search_text", query="version"), act("submit", record=record()),
        ])
        self.assertEqual(run(model, page_info(PAGE_1)).status, "Ready")
        self.assertNotIn("Demo Gloss", json.dumps(model.seen[0][1]))
        self.assertEqual(len(model.seen), 3)

class PermissionAndLimitTest(unittest.TestCase):
    def test_an_ungranted_tool_is_refused(self) -> None:
        model = script(lead=[act("write_file"), act("submit", record=record())])
        self.assertEqual(run(model, page_info(PAGE_1)).status, "Ready")
        self.assertIn("is not granted", model.seen[1][1][-1]["content"])

    def test_no_submit_within_the_step_limit_is_never_ready_and_keeps_the_checked_draft(self) -> None:
        model = Fake(lambda _agent, _messages: act("check_draft", record=record()))
        found = run(model, page_info(PAGE_1))
        self.assertEqual(found.status, "Needs Review")
        self.assertEqual(found.title.value, "Demo Gloss")
        self.assertIn("step_limit_reached", " ".join(found.review_reasons))

    def test_the_draft_check_does_not_hand_the_agent_its_own_doubts_back(self) -> None:
        unsure = record(status="Needs Review", review_reason="two titles", doubts=["which title"])
        model = script(lead=[act("check_draft", record=unsure), act("submit", record=unsure)])
        self.assertEqual(run(model, page_info(PAGE_1)).status, "Needs Review")
        seen = model.seen[1][1][-1]["content"]
        self.assertNotIn("two titles", seen)
        self.assertNotIn("which title", seen)

    def test_the_draft_check_reports_evidence_faults_and_judges_nothing_else(self) -> None:
        kit = record(container="Kit", title=value("Demo Matt", "Product name: Demo Matt"))
        model = script(lead=[act("check_draft", record=kit), act("submit", record=kit)])
        run(model, page_info(PAGE_1))
        seen = json.loads(model.seen[1][1][-1]["content"].split("\n\n")[0])
        self.assertEqual([p["field"] for p in seen["evidence_to_correct"]], ["Title"])
        self.assertEqual(seen["worth_a_second_look"], [])

    def test_the_detailed_guidance_is_in_the_instructions_from_the_start(self) -> None:
        model = script(lead=[act("submit", record=record())])
        run(model, page_info(PAGE_1))
        self.assertIn("## Kits", model.seen[0][1][0]["content"])

    def test_rewording_a_value_between_drafts_is_not_a_lost_value(self) -> None:
        first = record(title=value("demo gloss", "Product name: Demo Gloss", printed="Demo Gloss"))
        model = script(lead=[
            act("check_draft", record=first), act("check_draft", record=record()), act("submit", record=record()),
        ])
        self.assertEqual(run(model, page_info(PAGE_1)).status, "Ready")

    def test_a_malformed_record_is_sent_back(self) -> None:
        model = script(lead=[act("submit", record={"doc_type": "SDS"}), act("submit", record=record())])
        self.assertEqual(run(model, page_info(PAGE_1)).status, "Ready")
        self.assertIn("Not accepted", model.seen[1][1][-1]["content"])


class HardLimitTest(unittest.TestCase):
    def submit(self, info: dict[str, Any], **changes: Any) -> Any:
        return run(script(lead=[act("submit", record=record(**changes))]), info)

    def test_a_scan_with_no_text_goes_to_an_agent_that_can_see(self) -> None:
        scan = {"file_name": "scan.pdf", "ok": True, "page_count": 1, "pages": [{"page": 1, "type": "scan", "text": ""}]}
        model = script(lead=[act("view_page", page=1), act("submit", record=record())])
        found, _ = extract_sds(scan, model)
        self.assertGreaterEqual(len(model.seen), 2)  # the agent ran; what it cannot show on the page is still held
        self.assertIn("brain_quote_not_found", reasons(found))
        blind = script(lead=[])
        blind.supports_images = False
        held, _ = extract_sds(scan, blind)
        self.assertEqual((held.status, len(blind.seen)), ("Needs Review", 0))

    def test_a_quote_that_is_not_in_the_file_holds_the_record(self) -> None:
        found = self.submit(page_info(PAGE_1), title=value("Demo Matt", "Product name: Demo Matt"))
        self.assertEqual((found.status, reasons(found)), ("Needs Review", {"brain_quote_not_found"}))

    def test_a_value_that_differs_from_its_printed_text_holds(self) -> None:
        title = value("Demo Matt", "Product name: Demo Gloss", printed="Demo Gloss")
        self.assertIn("brain_value_differs", reasons(self.submit(page_info(PAGE_1), title=title)))

    def test_hidden_text_does_not_count(self) -> None:
        found = self.submit(page_info(PAGE_1, hidden="Demo Gloss"))
        self.assertIn("brain_hidden_text", reasons(found))

    def test_a_scanned_page_anywhere_holds_the_record(self) -> None:
        found = self.submit(page_info(PAGE_1, "Scanned appendix", scanned=[2]))
        self.assertEqual(found.status, "Needs Review")
        self.assertIn("brain_scanned_page", reasons(found))

    def test_the_date_is_converted_in_code_and_must_be_the_printed_one(self) -> None:
        self.assertEqual(self.submit(page_info(PAGE_1)).revision_date.value, "01/25/2024")
        wrong = {**record()["revision_date"], "day": 26}
        self.assertIn("brain_date_not_printed", reasons(self.submit(page_info(PAGE_1), revision_date=wrong)))

    def test_code_does_not_overrule_a_ready_the_agent_stands_behind(self) -> None:
        """The owner's rules are the agent's knowledge; code checks evidence only."""
        cases = {
            "manufacturer address": {"jurisdiction_source": "manufacturer_address"},
            "two suppliers": {"suppliers": [
                value(MAKER, f"Supplier: {MAKER}"), value("Demo Gloss", "Product name: Demo Gloss")]},
            "kit": {"container": "Kit"},
            "no supplier": {"suppliers": []},
        }
        for name, changes in cases.items():
            with self.subTest(case=name):
                self.assertEqual(self.submit(page_info(PAGE_1), **changes).status, "Ready")

    def test_the_agents_own_review_or_low_confidence_holds(self) -> None:
        cases = {
            "brain_low_confidence": {"title": value("Demo Gloss", "Product name: Demo Gloss", confidence="medium")},
            "brain_model_review": {"status": "Needs Review", "review_reason": "unsure"},
        }
        for check, changes in cases.items():
            with self.subTest(check=check):
                found = self.submit(page_info(PAGE_1), **changes)
                self.assertEqual((found.status, reasons(found)), ("Needs Review", {check}))


class DraftGapTest(unittest.TestCase):
    """The agent is told of empty required fields and cut values; it completes or holds, code decides neither."""

    PAGE = PAGE_1.replace("Demo Gloss\n", "Demo Gloss Extra\nProduct code: 4471-B\n")

    def _complete(self, **changes: Any) -> dict[str, Any]:
        return record(**{
            "title": value("Demo Gloss Extra", "Product name: Demo Gloss Extra"),
            "manufacturers": [value(MAKER, f"Supplier: {MAKER}")], **changes,
        })

    def _title_only(self, **changes: Any) -> dict[str, Any]:
        empty = {"manufacturers": [], "suppliers": [], "languages": [], "jurisdiction": value(), "jurisdiction_source": None}
        return record(title=value("Demo Gloss Extra", "Product name: Demo Gloss Extra"), **empty, **changes)

    def _run(self, *replies: str) -> tuple[Any, str]:
        seen: list[str] = []
        left = list(replies)

        def reply(_agent: str, messages: list[dict[str, Any]]) -> str:
            seen.append(json.dumps(messages))
            return left.pop(0)

        found = run(Fake(reply), page_info(self.PAGE))
        self.assertEqual(left, [])
        return found, seen[-1]

    def test_a_check_names_the_empty_fields_and_the_cut_values_and_a_completed_record_is_ready(self) -> None:
        number = {"type": "Mfr Part Number", "label": "Product code", "value": value("447", "Product code: 4471-B")}
        first = self._complete(
            title=value("Demo Gloss", "Product name: Demo Gloss Extra"), numbers=[number], languages=[]
        )
        number_whole = {**number, "value": value("4471-B", "Product code: 4471-B")}
        found, last = self._run(
            act("check_draft", record=first), act("submit", record=self._complete(numbers=[number_whole]))
        )
        self.assertIn("Language is required on the form and is empty", last)
        self.assertIn("Title 'Demo Gloss' is only a piece", last)
        self.assertIn("Mfr Part Number '447' is only a piece", last)
        self.assertEqual(found.status, "Ready")

    def test_a_submit_without_a_check_is_returned_once_and_the_agent_holds_the_record(self) -> None:
        held = self._title_only(status="Needs Review", review_reason="no company, language or country is printed")
        found, last = self._run(act("submit", record=self._title_only()), act("submit", record=held))
        for field in ("Manufacturer", "Supplier", "Language", "Jurisdiction"):
            self.assertIn(f"{field} is required on the form and is empty", last)
        self.assertEqual(found.status, "Needs Review")
        self.assertIn("Model asks for review: no company, language or country is printed", found.review_reasons)

    def test_code_takes_the_agents_answer_when_it_submits_the_same_again(self) -> None:
        found, _ = self._run(*[act("submit", record=self._title_only())] * 2)
        self.assertEqual(found.status, "Ready")

    def test_only_a_value_that_goes_on_counts_as_cut(self) -> None:
        for value_, quote, a_name, cut in (
            ("447", "4471-B", False, True),
            ("4471", "Code: 4471-B", False, True),
            ("B", "4471-B", False, True),
            ("Demo Gloss", "Demo Gloss Extra", True, True),
            ("Demo Gloss", "Product name: Demo Gloss", True, False),
            ("Demo Gloss", "Demo Gloss - Safety Data Sheet", True, False),
            ("Demo Gloss", "Demo Gloss\nSupplier: Quillon", True, False),
            ("Demo Gloss", "Demo Gloss\u2122, Demo Gloss Extra", True, False),
            ("3.0", "Version 3.0 Revision date", False, False),
        ):
            self.assertEqual(cut_off(value_, quote, a_name=a_name), cut, (value_, quote))


class TrademarkSignTest(unittest.TestCase):
    PAGE = PAGE_1.replace("Product name: Demo Gloss", "Demo\u00ae Gloss Interior\r\nSatin Green\r\nProduct name")

    def submit(self, name: str, quote: str) -> Any:
        sent = record(title=value(name, quote, printed=quote))
        return run(script(lead=[act("get_pages", pages=[1]), act("submit", record=sent)]), page_info(self.PAGE))

    def test_a_two_line_quote_with_the_sign_lost_or_left_out_is_found(self) -> None:
        for sign in ("\x00", "", "\u00ae", "(TM)"):
            found = self.submit("Demo Gloss Interior Satin Green", f"Demo{sign} Gloss Interior\nSatin Green")
            self.assertEqual(found.status, "Ready", repr(sign))

    def test_text_that_is_not_printed_together_is_still_rejected(self) -> None:
        for name in (
            "Demo Gloss Satin Green",  # joined from two places
            "Demo Gloss Interior Satin Blue",
            "Demo\x00 Interior Satin Green",  # a control character does not stand in for a word
        ):
            found = self.submit(name, name)
            self.assertEqual(found.status, "Needs Review", repr(name))
            self.assertIn("brain_quote_not_found", reasons(found))


class ScannedPageTest(unittest.TestCase):
    """A page with no text is read from its image by the model, so a person always checks the record."""

    def run_scan(self, *, view: bool) -> Any:
        steps = [act("view_page", page=1)] if view else []
        model = script(lead=[*steps, act("submit", record=record())])
        with patch.object(Pages, "image", return_value="aGk="):
            return run(model, page_info("", scanned=[1]))

    def test_values_read_from_a_viewed_scan_are_kept_and_held(self) -> None:
        found = self.run_scan(view=True)
        self.assertEqual(found.status, "Needs Review")
        self.assertEqual(found.title.value, "Demo Gloss")
        self.assertIn("brain_scanned_page", reasons(found))
        self.assertNotIn("brain_quote_not_found", reasons(found))

    def test_a_quote_from_a_scan_the_model_never_viewed_is_not_accepted(self) -> None:
        self.assertIn("brain_quote_not_found", reasons(self.run_scan(view=False)))


class ViewPageTest(unittest.TestCase):
    def test_the_agent_gets_the_image_it_asks_for_and_keeps_its_earlier_results(self) -> None:
        model = script(lead=[act("get_pages", pages=[1]), act("view_page", page=1), act("submit", record=record())])
        with patch.object(Pages, "image", return_value="aGk="):
            self.assertEqual(run(model, page_info(PAGE_1)).status, "Ready")
        sent = model.seen[-1][1]
        self.assertEqual(sent[-1]["content"][1]["type"], "image_url")
        self.assertIn("Demo Gloss", sent[3]["content"])


class SearchTest(unittest.TestCase):
    def pages(self, *texts: str) -> Pages:
        return Pages(dict(enumerate(texts, 1)), unreadable=[], scanned=[], boxed=[])

    def test_spacing_and_spelling_differences_are_forgiven(self) -> None:
        pages = self.pages("R E V I S I O N date 2024", "Revislon date: 2024")
        self.assertEqual([h["page"] for h in pages.search("revision date")["hits"]], [1, 2])

    def test_cut_results_are_said(self) -> None:
        found = self.pages("\n".join(f"code {i}" for i in range(14))).search("code")
        self.assertEqual((found["total"], len(found["hits"]), found["not_shown"]), (14, 10, 4))


class WiringTest(unittest.TestCase):
    def test_the_mode_runs_through_extract_sds(self) -> None:
        pdf_result = {"ok": True, "file_name": "demo.pdf", "page_count": 1,
                      "pages": [{"page": 1, "type": "text", "text": PAGE_1}]}
        model = script(lead=[act("submit", record=record())])
        found, events = extract_sds(pdf_result, model, today=TODAY)
        self.assertEqual(found.status, "Ready")
        self.assertEqual(events[-1]["stop_reason"], "submit")


if __name__ == "__main__":
    unittest.main()


class CachedTokensTest(unittest.TestCase):
    def test_cached_tokens_reach_the_trace_file(self):
        with tempfile.TemporaryDirectory() as folder:
            row = TraceWriter(Path(folder) / "trace.jsonl").log(run_id="r", file_hash="h", sds_pages="1-1", step="1", input_tokens=100, cached_tokens=60)
            self.assertEqual(json.loads((Path(folder) / "trace.jsonl").read_text(encoding="utf-8"))["cached_tokens"], 60)
            self.assertEqual(row["cached_tokens"], 60)




class FoundDocumentsTest(unittest.TestCase):
    """The agent, not fixed code, says which pages each SDS in a file covers."""

    def test_the_ranges_it_gives_are_kept(self) -> None:
        found = run(script(lead=[act("submit", record=record(
            this_sds={"page_from": 1, "page_to": 1}, other_sds=[{"page_from": 2, "page_to": 2}]))]),
            page_info(PAGE_1, "Second sheet"))
        self.assertEqual((found.page_from, found.page_to), (1, 1))
        self.assertIn({"rule": "agent_found_documents", "ranges": [[2, 2]]}, found.conversion_events)

    def test_ranges_that_cross_or_leave_the_file_are_refused(self) -> None:
        for own, other in (((1, 2), (2, 2)), ((1, 1), (2, 5))):
            with self.assertRaises(ValueError):
                check_ranges({"this_sds": {"page_from": own[0], "page_to": own[1]},
                              "other_sds": [{"page_from": other[0], "page_to": other[1]}]}, 2)
