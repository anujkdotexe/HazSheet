"""Model interface (ModelClient, ModelResponse), FakeModel, timeout settings, and .env reading."""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_core.model import (  # noqa: F401  # re-exported
    ModelClient,
    ModelResponse,
    ModelTimeoutError,
)

_logger = logging.getLogger(__name__)


_DEFAULT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"


DEFAULT_READ_TPS = 15.0
DEFAULT_WRITE_TPS = 3.5
DEFAULT_FIRST_OUTPUT_BASE_SECONDS = 300.0
DEFAULT_STALL_TIMEOUT_SECONDS = 180.0
_ESTIMATE_WRITE_TOKENS = 800.0
_MAX_REPLY_BUDGET_TOKENS = 2048.0


@dataclass(frozen=True)
class TimeoutSettings:
    """Throughput and timeout settings for local model calls."""

    read_tps: float = DEFAULT_READ_TPS
    write_tps: float = DEFAULT_WRITE_TPS
    first_output_base_seconds: float = DEFAULT_FIRST_OUTPUT_BASE_SECONDS
    stall_timeout_seconds: float = DEFAULT_STALL_TIMEOUT_SECONDS
    total_timeout_override: float | None = None

    def first_output_limit(self, estimated_input_tokens: int) -> float:
        """Maximum seconds allowed before the first output token arrives."""
        return self.first_output_base_seconds + (3.0 * max(0, estimated_input_tokens) / self.read_tps)

    def total_limit(self, estimated_input_tokens: int) -> float:
        """Maximum total seconds allowed for one model call."""
        if self.total_timeout_override is not None:
            return self.total_timeout_override
        return self.first_output_limit(estimated_input_tokens) + (3.0 * _MAX_REPLY_BUDGET_TOKENS / self.write_tps)

@dataclass
class FakeModel:
    """Deterministic fake model that returns prepared replies in sequence."""

    replies: list[str]
    model_name: str = "fake-model"
    input_tokens_per_call: int = 100
    output_tokens_per_call: int = 50
    context_size: int | None = None
    reserved_reply_tokens: int = 1024
    truncated_flags: list[bool] = field(default_factory=list)
    calls: list[list[dict[str, str]]] = field(default_factory=list)
    schemas: list[dict[str, Any] | None] = field(default_factory=list)

    def check_ready(self) -> None:
        """Verify the fake model is ready (no-op)."""
        return

    def generate(
        self,
        messages: list[dict[str, str]],
        response_schema: dict[str, Any] | None = None,
    ) -> ModelResponse:
        start = time.perf_counter()
        self.calls.append([dict(m) for m in messages])
        self.schemas.append(response_schema)
        if not self.replies:
            raise RuntimeError("FakeModel has no remaining prepared replies")
        reply = self.replies.pop(0)
        is_truncated = self.truncated_flags.pop(0) if self.truncated_flags else False
        elapsed = time.perf_counter() - start
        return ModelResponse(
            text=reply,
            model_name=self.model_name,
            input_tokens=self.input_tokens_per_call,
            output_tokens=self.output_tokens_per_call,
            elapsed_seconds=elapsed,
            truncated=is_truncated,
        )


def _read_dotenv_values(env_path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    """Read only the specified variable names from a .env file without logging them."""
    found: dict[str, str] = {}
    if not env_path.is_file():
        return found
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        if key in keys:
            found[key] = v.strip().strip('"').strip("'")
    return found


def _parse_positive_float(raw: str, name: str) -> float:
    val = float(raw)
    if val <= 0:
        raise ValueError(f"{name} must be a positive number")
    return val


def load_timeout_settings(
    env_path: Path | None = None,
    *,
    total_timeout_override: float | None = None,
) -> TimeoutSettings:
    """Load READ_TPS, WRITE_TPS, FIRST_OUTPUT_BASE_SECONDS, STALL_TIMEOUT_SECONDS from env or .env."""
    keys = (
        "READ_TPS",
        "WRITE_TPS",
        "FIRST_OUTPUT_BASE_SECONDS",
        "STALL_TIMEOUT_SECONDS",
    )
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, keys)

    read_raw = os.environ.get("READ_TPS") or dotenv.get("READ_TPS", "")
    write_raw = os.environ.get("WRITE_TPS") or dotenv.get("WRITE_TPS", "")
    base_raw = os.environ.get("FIRST_OUTPUT_BASE_SECONDS") or dotenv.get("FIRST_OUTPUT_BASE_SECONDS", "")
    stall_raw = os.environ.get("STALL_TIMEOUT_SECONDS") or dotenv.get("STALL_TIMEOUT_SECONDS", "")

    read_tps = _parse_positive_float(read_raw, "READ_TPS") if read_raw.strip() else DEFAULT_READ_TPS
    write_tps = _parse_positive_float(write_raw, "WRITE_TPS") if write_raw.strip() else DEFAULT_WRITE_TPS
    base_sec = (
        _parse_positive_float(base_raw, "FIRST_OUTPUT_BASE_SECONDS")
        if base_raw.strip()
        else DEFAULT_FIRST_OUTPUT_BASE_SECONDS
    )
    stall_sec = (
        _parse_positive_float(stall_raw, "STALL_TIMEOUT_SECONDS")
        if stall_raw.strip()
        else DEFAULT_STALL_TIMEOUT_SECONDS
    )
    return TimeoutSettings(
        read_tps=read_tps,
        write_tps=write_tps,
        first_output_base_seconds=base_sec,
        stall_timeout_seconds=stall_sec,
        total_timeout_override=total_timeout_override,
    )
