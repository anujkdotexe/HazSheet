"""The limits of one run of the loop."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentLimits:
    """Execution limits for one run of the agent's loop."""

    max_steps: int
    max_tokens: int = 48000
    context_token_budget: int = 24000
    stable_prefix: bool = False  # send the step counter and notes as a part of their own
    context_trim_to_tokens: int = 0  # over budget, cut old results down to this size at once; 0 cuts as little as fits
