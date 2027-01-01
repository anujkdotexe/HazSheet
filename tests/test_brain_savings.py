"""The cost settings of the agent: off by default, and none of them acts for the agent or lowers a hold.

A fake model plays the agent. All files, names and numbers are made up.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sds_core.brain import savings
from sds_core.brain.savings import Savings, load_savings
from sds_core.brain.version import BRAIN_PROMPT_VERSION, effective_prompt_version
from sds_core.runtime.model import ModelResponse

from .test_brain_mode import PAGE_1, Fake, act, page_info, record, run, script, value


def using(**on: Any) -> Any:
    return patch.object(savings, "load_savings", lambda *_: Savings(**on))


def said(model: Fake, call: int) -> str:
    return model.seen[call][1][-1]["content"]


class DefaultTest(unittest.TestCase):
    def test_the_file_as_shipped_turns_on_only_the_measured_settings(self) -> None:
        shipped = Savings(reasoning_effort="low", language_form_note=True)
        self.assertEqual(load_savings(), shipped)
        self.assertEqual(effective_prompt_version(), BRAIN_PROMPT_VERSION + shipped.label())

    def test_an_unknown_name_or_wrong_kind_is_refused(self) -> None:
        for bad in ({"submit_if_cleen": True}, {"reasoning_effort": "none"}, {"short_replies": "yes"}):
            with tempfile.TemporaryDirectory() as folder:
                (Path(folder) / "brain").mkdir()
                (Path(folder) / "brain" / "savings.json").write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_savings(Path(folder))

    def test_a_saved_result_is_not_reused_under_other_settings(self) -> None:
        with using(submit_if_clean=True):
            self.assertNotEqual(effective_prompt_version(), BRAIN_PROMPT_VERSION)

    def test_off_means_no_new_argument_no_note_and_no_resend_of_a_draft(self) -> None:
        model = script(lead=[
            act("check_draft", record=record()), act("submit", record=None), act("submit", record=record()),
        ])
        with using():  # every setting off, whatever the shipped file says
            self.assertEqual(run(model, page_info(PAGE_1)).status, "Ready")
        self.assertIn("Not accepted", said(model, 2))
        self.assertNotIn("## Replying", model.seen[0][1][0]["content"])


class SubmitTest(unittest.TestCase):
    def test_record_null_submits_the_last_checked_draft(self) -> None:
        unsure = record(status="Needs Review", review_reason="two titles")
        model = script(lead=[act("check_draft", record=unsure), act("submit", record=None)])
        with using(submit_last_draft=True):
            found = run(model, page_info(PAGE_1))
        self.assertEqual((found.status, found.title.value), ("Needs Review", "Demo Gloss"))

    def test_record_null_without_a_checked_draft_is_sent_back(self) -> None:
        model = script(lead=[act("submit", record=None), act("submit", record=record())])
        with using(submit_last_draft=True):
            run(model, page_info(PAGE_1))
        self.assertIn("Not accepted", said(model, 1))

    def test_a_clean_record_is_submitted_at_once(self) -> None:
        model = script(lead=[act("submit", record=record(), only_if_clean=True)])
        with using(submit_if_clean=True):
            self.assertEqual(run(model, page_info(PAGE_1)).status, "Ready")
        self.assertEqual(len(model.seen), 1)

    def test_a_record_with_a_fault_comes_back_with_the_report_and_the_agent_chooses(self) -> None:
        wrong = record(title=value("Demo Matt", "Product name: Demo Matt"))
        model = script(lead=[
            act("submit", record=wrong, only_if_clean=True), act("submit", record=wrong, only_if_clean=False),
        ])
        with using(submit_if_clean=True):
            found = run(model, page_info(PAGE_1))
        self.assertIn("evidence_to_correct", said(model, 1))
        self.assertEqual(found.status, "Needs Review")

    def test_the_agents_own_doubts_do_not_stop_a_clean_submission(self) -> None:
        unsure = record(status="Needs Review", review_reason="two titles", doubts=["which title"])
        model = script(lead=[act("submit", record=unsure, only_if_clean=True)])
        with using(submit_if_clean=True):
            self.assertEqual(run(model, page_info(PAGE_1)).status, "Needs Review")
        self.assertEqual(len(model.seen), 1)


class ReplyTest(unittest.TestCase):
    def test_the_language_fault_says_how_to_settle_it(self) -> None:
        odd = record(languages=[value("English", "Product name: Demo Gloss")])
        model = script(lead=[act("check_draft", record=odd), act("submit", record=record())])
        with using(language_form_note=True):
            run(model, page_info(PAGE_1))
        self.assertIn("leave page, quote and as_written null", said(model, 1))

    def test_a_small_file_comes_with_the_task_and_the_agent_still_acts_for_itself(self) -> None:
        model = script(lead=[act("search_text", query="version"), act("submit", record=record())])
        with using(first_text_max_chars=5000):
            run(model, page_info(PAGE_1))
        self.assertIn("Product name: Demo Gloss", model.seen[0][1][1]["content"])
        self.assertEqual(len(model.seen), 2)

    def test_a_file_over_the_limit_does_not(self) -> None:
        model = script(lead=[act("submit", record=record())])
        with using(first_text_max_chars=20):
            run(model, page_info(PAGE_1))
        self.assertNotIn("Demo Gloss", model.seen[0][1][1]["content"])


class Hosted:
    model_name = "fake-hosted-model"
    is_hosted = True
    supports_images = True

    def __init__(self, profile: str) -> None:
        self.profile = profile
        self.sent: list[dict[str, Any]] = []

    def generate(self, messages: list, **kwargs: Any) -> ModelResponse:
        self.sent.append(kwargs["generation_overrides"])
        return ModelResponse(
            text=act("submit", record=record()), model_name=self.model_name, input_tokens=10, output_tokens=5,
            elapsed_seconds=0.0,
        )


class EffortTest(unittest.TestCase):
    def test_the_level_is_sent_only_when_set_and_only_to_gemini(self) -> None:
        for effort, profile, expected in (("low", "gemini", "low"), (None, "gemini", None), ("low", "groq", None)):
            model = Hosted(profile)
            with using(reasoning_effort=effort):
                run(model, page_info(PAGE_1))
            self.assertEqual(model.sent[0].get("reasoning_effort"), expected)


if __name__ == "__main__":
    unittest.main()
