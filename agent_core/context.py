"""What the agent is sent at each step: its instructions, the task, its past steps and where it stands.

The provider may reuse the start of a request it has seen before, at a lower price. Two settings help with that, both
off unless set. ``stable_prefix`` sends the step counter and notes as a part of their own, so everything before them is
sent unchanged in the next request. ``context_trim_to_tokens`` makes a context over its budget drop old results down to
that size at once and leave them out from then on, so the earlier messages do not change again at every step.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .tokens import estimate_prompt_tokens

if TYPE_CHECKING:
    from .loop import Agent

_DROPPED = "(Dropped to save space: the result of your step {step}, {what}. Call again only if you need it.)"


@dataclass(frozen=True)
class Turn:
    """One past step: the action as the agent gave it, what it saw and how to name that in one line."""

    action: str
    result: str | list[dict[str, Any]]
    tool: str
    summary: str
    args: str  # which arguments it used, with no outside text


@dataclass(frozen=True)
class Context:
    """The messages of one call and what was left out of them."""

    messages: list[dict[str, Any]]
    dropped: list[int]  # the steps whose results were left out
    before: int  # estimated size before this call left anything more out
    left_out: int  # how many of the oldest turns were cut, to start from at the next call


def _without_oldest(agent: Agent, task: str, history: list[Turn], drop: int) -> tuple[list[dict[str, Any]], list[int]]:
    """The messages with the results of the ``drop`` oldest turns left out."""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": agent.instructions}, {"role": "user", "content": task},
    ]
    dropped = []
    for index, turn in enumerate(history):
        result = turn.result
        if index < drop:
            short = _DROPPED.format(step=index + 1, what=f"{turn.tool}: {turn.summary}")
            if isinstance(result, list) or len(result) > len(short):
                result = short
                dropped.append(index + 1)
        messages.append({"role": "assistant", "content": turn.action})
        messages.append({"role": "user", "content": result})
    return messages, dropped


def _with_status(content: str | list[dict[str, Any]], status: str, *, apart: bool) -> str | list[dict[str, Any]]:
    """The newest message with the step counter and notes after it."""
    if apart and isinstance(content, str):
        content = [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [*content, {"type": "text", "text": status}]
    return f"{content}\n\n{status}"


def build_context(
    agent: Agent, task: str, history: list[Turn], steps_left: int, notes: str, left_out: int = 0
) -> Context:
    """The messages of the next call.

    Every action with its reason stays, and so do the notes; the oldest results go first when the context budget is
    exceeded. The last result is never dropped. ``left_out`` is what the last call returned; it matters only with
    ``context_trim_to_tokens``.
    """
    limits = agent.limits
    budget, trim_to = limits.context_token_budget, limits.context_trim_to_tokens
    start = left_out if trim_to else 0
    before = 0
    for drop in range(start, max(start + 1, len(history))):
        messages, dropped = _without_oldest(agent, task, history, drop)
        size = estimate_prompt_tokens(messages)
        before = before or size
        status = [f"Steps left, this one included: {steps_left}. Context: about {size} of {budget} tokens."]
        if notes:
            status.append(f"Your notes:\n{agent.fence(notes)}")
        messages[-1] = {
            "role": "user",
            "content": _with_status(messages[-1]["content"], "\n\n".join(status), apart=limits.stable_prefix),
        }
        goal = min(trim_to, budget) if trim_to and drop > start else budget
        if estimate_prompt_tokens(messages) <= goal:
            break
    return Context(messages, dropped, before, drop)
