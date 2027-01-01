"""Brain mode sessions and context: a stopped file continues without paying twice, and notes outlive dropped results.

A fake model plays the agent. All files, names and numbers are made up.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reportlab.pdfgen import canvas

from sds_core.agents.limits import get_agent_limits
from sds_core.runtime.model import ModelResponse
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.trace import TraceWriter
from tests.test_brain_mode import (
    PAGE_1,
    TODAY,
    Fake,
    act,
    page_info,
    record,
    run,
    script,
)


def steps() -> list[str]:
    return [
        act("get_pages", pages=[1]),
        act("search_text", query="product name"),
        act("search_text", query="revision"),
        act("submit", record=record()),
    ]


class Stops(Fake):
    """Fails on the given call, as a dropped connection or a killed run would."""

    def __init__(self, fake: Fake, fail_at: int) -> None:
        super().__init__(fake.reply)
        self.fail_at = fail_at

    def generate(self, messages: list, **kwargs: Any) -> ModelResponse:
        if len(self.seen) + 1 == self.fail_at:
            raise KeyboardInterrupt
        return super().generate(messages, **kwargs)


class SessionTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.writer = TraceWriter(self.folder / "trace.jsonl")

    def saved(self) -> list[Path]:
        return list((self.folder / "brain_sessions").glob("*.json"))

    def run_file(self, model: Fake, **kwargs: Any) -> Any:
        return run(model, page_info(PAGE_1), trace_writer=self.writer, file_id="one", **kwargs)

    def stop_after_two_replies(self) -> None:
        first = Stops(script(lead=steps()[:2]), fail_at=3)  # two replies, then it dies
        with self.assertRaises(KeyboardInterrupt):
            self.run_file(first)
        self.assertEqual(len(self.saved()), 1)

    def test_a_file_stopped_part_way_continues_from_its_last_step(self) -> None:
        self.stop_after_two_replies()
        second = script(lead=steps()[2:])
        found = self.run_file(second)
        self.assertEqual(found.status, "Ready")
        self.assertEqual(len(second.seen), 2)  # only the two steps that had not been paid for
        self.assertIn("Demo Gloss", json.dumps(second.seen[0][1]))  # what the first attempt read
        self.assertEqual(self.saved(), [])  # finished: nothing left to resume
        rows = [json.loads(line) for line in (self.folder / "trace.jsonl").read_text("utf-8").splitlines()]
        reused = [r for r in rows if r.get("outcome") == "reused"]
        self.assertTrue(reused)
        self.assertEqual({r["input_tokens"] for r in reused}, {0})

    def test_a_stop_request_keeps_the_session(self) -> None:
        asked = iter([False, False, True])
        first = script(lead=steps()[:1] + [steps()[2]])
        found = self.run_file(first, stop_requested=lambda: next(asked))
        self.assertEqual(found.status, "Not Done")
        second = script(lead=[act("submit", record=record())])
        self.assertEqual(self.run_file(second).status, "Ready")
        self.assertEqual(len(second.seen), 1)

    def test_a_changed_file_is_not_answered_from_the_saved_session(self) -> None:
        self.stop_after_two_replies()
        second = script(lead=[act("submit", record=record())])
        run(second, page_info(PAGE_1, "A second page"), trace_writer=self.writer, file_id="one")
        self.assertEqual(len(second.seen), 1)

    def test_another_run_does_not_use_the_session(self) -> None:
        self.stop_after_two_replies()
        second = script(lead=[act("submit", record=record())])
        self.run_file(second, run_id="another")
        self.assertEqual(len(second.seen), 1)


class RunResumeTest(unittest.TestCase):
    def test_a_run_started_again_continues_the_file_that_failed_part_way(self) -> None:
        class Breaks(Fake):
            def generate(self, messages: list, **kwargs: Any) -> ModelResponse:
                if self.seen:
                    raise RuntimeError("connection lost")
                return super().generate(messages, **kwargs)

        with tempfile.TemporaryDirectory() as folder:
            pdf = Path(folder) / "demo.pdf"
            page = canvas.Canvas(str(pdf))
            for number, line in enumerate(PAGE_1.splitlines()):
                page.drawString(40, 800 - 20 * number, line)
            page.save()

            def start(model: Fake) -> str:
                out = run_extraction(
                    [pdf], model, run_dir=Path(folder) / "run", db_path=Path(folder) / "run" / "state.sqlite",
                    trace_path=Path(folder) / "run" / "trace.jsonl", run_id="r1", today=TODAY,
                    progress_stream=io.StringIO(),
                )
                return out[0]["status"]

            self.assertEqual(start(Breaks(script(lead=[steps()[0]]).reply)), "Failed")
            second = script(lead=[steps()[3]])
            self.assertEqual(start(second), "Ready")
        self.assertEqual(len(second.seen), 1)
        self.assertIn("Demo Gloss", second.seen[0][1][3]["content"])  # the page read by the first attempt


class ContextTest(unittest.TestCase):
    NOTE = "Title Demo Gloss, page 1, quote: Product name: Demo Gloss"

    def small_context(self) -> Any:
        def limits(name: str) -> Any:
            return replace(get_agent_limits(name), context_token_budget=1)

        return patch("sds_core.brain.agents.get_agent_limits", limits)

    def test_notes_stay_when_results_are_dropped_and_the_trace_says_what_was(self) -> None:
        long_page = PAGE_1 + "\nfiller line" * 40
        model = script(lead=[
            act("get_pages", pages=[1]),
            act("search_text", query="revision", notes=self.NOTE),
            act("search_text", query="supplier"),
            act("submit", record=record()),
        ])
        with tempfile.TemporaryDirectory() as folder, self.small_context():
            run(model, page_info(long_page), trace_writer=TraceWriter(Path(folder) / "trace.jsonl"))
            text = (Path(folder) / "trace.jsonl").read_text("utf-8")
        sent = model.seen[-1][1]
        self.assertIn("Dropped to save space: the result of your step 1, get_pages", sent[3]["content"])
        self.assertNotIn("filler line", json.dumps(sent))
        self.assertIn(self.NOTE, sent[-1]["content"])
        self.assertEqual(json.dumps(sent).count(self.NOTE), 1)  # shown once, not again in the past action
        dropped = [r for r in map(json.loads, text.splitlines()) if r.get("event_type") == "context_compacted"]
        self.assertIn("step 1 get_pages (pages=[1])", dropped[0]["result_summary"])
        self.assertNotIn("Demo Gloss", text)  # no file text in the trace

    def test_new_notes_replace_the_old_and_are_bounded(self) -> None:
        model = script(lead=[
            act("search_text", query="a", notes="first note"),
            act("search_text", query="b", notes="x" * 5000),
            act("submit", record=record()),
        ])
        run(model, page_info(PAGE_1))
        last = model.seen[-1][1][-1]["content"]
        self.assertNotIn("first note", last)
        self.assertIn("cut at 2000 characters", last)
        self.assertNotIn("x" * 2001, last)


if __name__ == "__main__":
    unittest.main()
