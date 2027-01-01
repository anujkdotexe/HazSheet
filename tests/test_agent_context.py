"""What the agent is sent: the unchanged start of each request, and old results cut in one go."""

import json
import unittest
from itertools import pairwise

from agent_core.limits import AgentLimits
from agent_core.loop import Agent, Observation, Session, run_agent
from agent_core.model import ModelResponse


class Scripted:
    model_name = "scripted"

    def __init__(self, steps: int) -> None:
        self.replies = [{"tool": "look", "reason": "r", "notes": f"note {n}"} for n in range(steps - 1)]
        self.replies.append({"tool": "submit", "reason": "r"})
        self.seen: list[list[dict]] = []

    def generate(self, messages, response_schema=None):
        self.seen.append(messages)
        return ModelResponse(text=json.dumps(self.replies.pop(0)), model_name=self.model_name)


def _run(steps: int = 6, **limits) -> list[list[dict]]:
    count = iter(range(1, steps + 1))

    def look(_action):
        return Observation(f"evidence {next(count)} " + "x" * 900, "a page")

    agent = Agent(
        name="a", instructions="instructions", action_schema={}, tools={"look": look}, final_tool="submit",
        accept=lambda _action: None, allowed=("look", "submit"), limits=AgentLimits(max_steps=steps + 1, **limits),
    )
    model = Scripted(steps)
    run_agent(Session(model=model, run_id="r", file_id="f", events=[]), agent, "task")
    return model.seen


def _parts(message: dict) -> list:
    content = message["content"]
    return content if isinstance(content, list) else [{"type": "text", "text": content}]


def _starts_as_before(earlier: list[dict], later: list[dict]) -> bool:
    """True when everything but the status of the earlier request is sent again unchanged."""
    last = len(earlier) - 1
    return earlier[:last] == later[:last] and _parts(earlier[last])[:-1] == _parts(later[last])


def _dropped(messages: list[dict]) -> int:
    return sum("Dropped to save space" in str(m["content"]) for m in messages)


class StablePrefixTest(unittest.TestCase):
    def test_each_request_starts_with_the_last_one_without_its_status(self) -> None:
        seen = _run(stable_prefix=True)
        for earlier, later in pairwise(seen):
            self.assertTrue(_starts_as_before(earlier, later))
            self.assertTrue(_parts(earlier[-1])[-1]["text"].startswith("Steps left"))

    def test_off_by_default_the_status_stays_in_the_message(self) -> None:
        seen = _run()
        self.assertIn("\n\nSteps left", seen[1][-1]["content"])


class TrimTest(unittest.TestCase):
    def test_without_the_setting_more_results_go_at_every_step(self) -> None:
        dropped = [_dropped(m) for m in _run(steps=9, context_token_budget=1500)]
        self.assertEqual(dropped[-4:], [1, 2, 3, 5])

    def test_with_the_setting_results_go_together_and_stay_gone(self) -> None:
        seen = _run(steps=9, context_token_budget=1500, context_trim_to_tokens=800, stable_prefix=True)
        dropped = [_dropped(m) for m in seen]
        self.assertEqual(dropped, sorted(dropped))
        unchanged = [_starts_as_before(a, b) for a, b in pairwise(seen)]
        self.assertEqual(unchanged.count(False), sum(a != b for a, b in pairwise(dropped)))
        self.assertGreaterEqual(unchanged.count(True), 4)
        self.assertIn("evidence 8 ", str(seen[-1][-1]["content"]))  # the newest result is never cut


if __name__ == "__main__":
    unittest.main()
