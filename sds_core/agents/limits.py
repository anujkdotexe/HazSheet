"""Per-agent loop limits loaded from reference/agent_settings.json."""

from __future__ import annotations

from dataclasses import dataclass

from agent_core.limits import AgentLimits

from ..reference import load_agent_settings


@dataclass(frozen=True)
class SdsLimits(AgentLimits):
    """The loop's limits, with how much of a file the SDS agents may ask to see."""

    max_pages_per_request: int = 6
    max_images: int = 2


def get_agent_limits(
    agent: str,
    *,
    max_steps: int | None = None,
    max_tokens: int | None = None,
    max_pages_per_request: int | None = None,
    max_images: int | None = None,
    context_token_budget: int | None = None,
) -> SdsLimits:
    """Return the limits for agent from reference/agent_settings.json with optional overrides."""
    settings = load_agent_settings()
    key = agent.strip().lower()
    if key not in settings:
        raise ValueError(f"Unknown agent {agent!r}; expected one of {sorted(settings)}")
    cfg = settings[key]
    steps = cfg["max_steps"] if max_steps is None else max_steps
    toks = cfg["max_tokens"] if max_tokens is None else max_tokens
    pages = cfg.get("max_pages_per_request", 6) if max_pages_per_request is None else max_pages_per_request
    imgs = cfg.get("max_images", 0) if max_images is None else max_images
    budget = cfg.get("context_token_budget", 24000) if context_token_budget is None else context_token_budget
    numbers = (steps, toks, pages, imgs, budget)
    if any(isinstance(n, bool) or not isinstance(n, int) for n in numbers):
        raise ValueError("agent limits must be whole numbers")
    if max_tokens is None and context_token_budget is None and toks <= budget:
        raise ValueError(f"max_tokens of {key} must exceed its context_token_budget in the settings")
    if steps < 1:
        raise ValueError("max_steps must be >= 1")
    if toks < 1:
        raise ValueError("max_tokens must be >= 1")
    if pages < 1:
        raise ValueError("max_pages_per_request must be >= 1")
    if imgs < 0:
        raise ValueError("max_images must be >= 0")
    if budget < 1:
        raise ValueError("context_token_budget must be >= 1")
    return SdsLimits(
        max_steps=steps,
        max_tokens=toks,
        max_pages_per_request=pages,
        max_images=imgs,
        context_token_budget=budget,
        stable_prefix=cfg.get("stable_prefix", False),
        context_trim_to_tokens=min(cfg.get("context_trim_to_tokens", 0), budget),
    )
