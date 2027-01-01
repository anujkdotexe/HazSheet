"""What the loop needs from a model, and one plain client for an OpenAI-compatible endpoint."""

from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

_THIS_MACHINE = ("localhost", "127.0.0.1")


class ModelTimeoutError(TimeoutError):
    """Raised when a streamed model call hits first-output, stall, or total timeout."""

    def __init__(
        self, *, limit_kind: str, limit_seconds: float, partial_text: str, output_tokens: int, elapsed_seconds: float
    ) -> None:
        self.limit_kind = limit_kind
        self.limit_seconds = limit_seconds
        self.partial_text = partial_text
        self.output_tokens = output_tokens
        self.elapsed_seconds = elapsed_seconds
        super().__init__(
            f"Model call timed out ({limit_kind} limit {limit_seconds:.1f}s exceeded after {elapsed_seconds:.1f}s)"
        )


class InvalidReplyError(ValueError):
    """The service could not produce a reply in the asked form. The agent is told and tries again."""

    failed_text: str = ""
    response_body: str | None = None


@dataclass(frozen=True)
class ModelResponse:
    """Output from a single model call."""

    text: str
    model_name: str
    input_tokens: int = 0
    output_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    thinking_tokens: int = 0
    elapsed_seconds: float = 0.0
    prompt_eval_seconds: float | None = None
    eval_seconds: float | None = None
    truncated: bool = False
    cached_tokens: int = 0  # input tokens the provider says it served from its cache


class ModelClient(Protocol):
    """Minimal interface: messages in, ModelResponse out."""

    model_name: str

    def generate(
        self, messages: list[dict[str, Any]], response_schema: dict[str, Any] | None = None
    ) -> ModelResponse:
        """Send chat messages and return a ModelResponse."""
        ...


class Transport:
    """How a reply is asked for. A host with its own retry or provider settings overrides these."""

    def generate(
        self, model: ModelClient, messages: list[dict[str, Any]], schema: dict[str, Any], *,
        overrides: dict[str, Any], on_wait: Any, timeout: float | None,
    ) -> ModelResponse:
        return model.generate(messages, response_schema=schema)

    def retry_timeout(self, model: ModelClient, messages: list[dict[str, Any]], exc: ModelTimeoutError) -> float | None:
        """A longer time limit to send the same call once more, or None to give up."""
        return None

    def after_truncation(self, model: ModelClient) -> dict[str, Any]:
        """Settings for the call after a reply that was cut off."""
        return {}


class OpenAICompatibleModel:
    """Chat completions of any OpenAI-compatible service, set by AGENT_BASE_URL, AGENT_API_KEY and AGENT_MODEL."""

    def __init__(self, base_url: str, api_key: str, model_name: str, *, timeout: float = 120.0) -> None:
        address = urlsplit(base_url)
        if address.scheme != "https" and not (address.scheme == "http" and address.hostname in _THIS_MACHINE):
            raise ValueError("The model address must use https, or be on this machine")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_name = model_name
        self.timeout = timeout

    @classmethod
    def from_env(cls) -> OpenAICompatibleModel:
        missing = [n for n in ("AGENT_BASE_URL", "AGENT_API_KEY", "AGENT_MODEL") if not os.environ.get(n)]
        if missing:
            raise ValueError(f"Set {', '.join(missing)}")
        return cls(os.environ["AGENT_BASE_URL"], os.environ["AGENT_API_KEY"], os.environ["AGENT_MODEL"])

    def generate(
        self, messages: list[dict[str, Any]], response_schema: dict[str, Any] | None = None
    ) -> ModelResponse:
        body: dict[str, Any] = {"model": self.model_name, "messages": messages}
        if response_schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": response_schema}}
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
                     "User-Agent": "agent-core/1.0"},
        )
        start = time.perf_counter()
        with urllib.request.urlopen(request, timeout=self.timeout) as reply:  # scheme checked in __init__
            data = json.load(reply)
        choice, usage = data["choices"][0], data.get("usage") or {}
        return ModelResponse(
            text=choice["message"].get("content") or "", model_name=self.model_name,
            input_tokens=int(usage.get("prompt_tokens") or 0), output_tokens=int(usage.get("completion_tokens") or 0),
            elapsed_seconds=time.perf_counter() - start, truncated=choice.get("finish_reason") == "length",
        )
