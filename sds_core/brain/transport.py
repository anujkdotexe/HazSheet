"""How this project asks its models: profile settings, the rate-limit wait and one retry of a hosted timeout."""

from __future__ import annotations

from typing import Any

from agent_core.model import ModelResponse, ModelTimeoutError, Transport

from ..runtime.model import (
    ModelClient,
    get_model_generation_settings,
    get_profile_max_completion_tokens,
    resolve_longer_retry_timeout,
)
from ..runtime.tokens import estimate_prompt_tokens
from . import savings


class ProjectTransport(Transport):
    def generate(
        self, model: ModelClient, messages: list[dict[str, Any]], schema: dict[str, Any], *,
        overrides: dict[str, Any], on_wait: Any, timeout: float | None,
    ) -> ModelResponse:
        if not getattr(model, "is_hosted", False):
            return model.generate(messages, response_schema=schema)
        profile = getattr(model, "profile", None)
        settings = get_model_generation_settings(model.model_name, profile=profile)
        effort = savings.load_savings().reasoning_effort
        if effort is not None and profile == "gemini":
            settings["reasoning_effort"] = effort
        return model.generate(  # type: ignore[call-arg]
            messages,
            response_schema=schema,
            estimated_input_tokens=estimate_prompt_tokens(messages),
            on_rate_limit_wait=on_wait,
            generation_overrides={**settings, **overrides},
            **({"timeout_seconds": timeout} if timeout is not None else {}),
        )

    def retry_timeout(self, model: ModelClient, messages: list[dict[str, Any]], exc: ModelTimeoutError) -> float | None:
        if exc.limit_kind != "hosted_timeout":
            return None
        return resolve_longer_retry_timeout(model, messages, None)

    def after_truncation(self, model: ModelClient) -> dict[str, Any]:
        profile = getattr(model, "profile", None)
        return {"max_completion_tokens": get_profile_max_completion_tokens(profile, truncated_retry=True)}
