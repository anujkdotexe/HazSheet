"""The jurisdiction name is the agent's: code only says where it differs from the form."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel, submit_reply
from tests.test_extractor_runner import _create_sds_pdf, _good_reply_json

TODAY = date(2026, 12, 9)


def _submission(jurisdiction: str) -> str:
    action = json.loads(submit_reply(_good_reply_json()))
    action["record"]["jurisdiction"]["value"] = jurisdiction
    return json.dumps(action)


class AgentChoosesNamesTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pdf = Path(tmp.name) / "a.pdf"
        _create_sds_pdf(self.pdf)

    def _run(self, model: AgentModel) -> dict:
        return run_extraction([self.pdf], model, today=TODAY)[0]

    def test_the_agent_is_told_once_and_its_answer_is_kept(self) -> None:
        model = AgentModel([_submission("USA")])
        asked: list[str] = []
        answer = model.generate
        model.generate = lambda messages, response_schema=None: (  # type: ignore[method-assign]
            asked.append(str(messages[-1]["content"])) or answer(messages, response_schema))
        record = self._run(model)
        told = asked[-1]
        self.assertIn("The form writes 'USA' as 'United States'", told)
        self.assertEqual(record["jurisdiction"]["value"], "USA")

    def test_the_agent_may_correct_them(self) -> None:
        model = AgentModel([_submission("USA"), _submission("United States")])
        model.generate = _each_reply(model)  # type: ignore[method-assign]
        record = self._run(model)
        self.assertEqual(record["jurisdiction"]["value"], "United States")


def _each_reply(model: AgentModel):
    """Answer a gap warning with the next reply in place of the same one."""
    return lambda messages, response_schema=None: super(AgentModel, model).generate(messages, response_schema)


if __name__ == "__main__":
    unittest.main()
