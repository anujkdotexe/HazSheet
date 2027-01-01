"""JSON lines trace writer (never logs document text or API keys)."""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_LOG = logging.getLogger(__name__)
MAX_DECISION_REASON_CHARS = 200

_BASE_TRACE_KEYS: frozenset[str] = frozenset({
    "timestamp",
    "run_id",
    "file_hash",
    "file_id",
    "sds_pages",
    "agent",
    "step",
    "tool",
    "model",
    "provider_profile",
    "api_key_label",
    "input_tokens",
    "output_tokens",
    "prompt_tokens",
    "completion_tokens",
    "thinking_tokens",
    "cached_tokens",
    "total_tokens",
    "elapsed_seconds",
    "prompt_eval_seconds",
    "eval_seconds",
    "result",
    "outcome",
    "cost",
    "event_type",
    "free_text",
    "limit_name",
    "dropped_results",
    "dropped_pages",
    "tokens_before",
    "tokens_after",
    "a2a_task_id",
    "a2a_request_id",
    "error_class",
    "error_module",
    "error_function",
    "error_line",
    "lesson_ids",
})

_AGENT_DECISION_EVENTS: frozenset[str] = frozenset({
    "tool_call",
    "submit",
    "verdict",
    "refusal",
    "limit",
    "context_compacted",
})

_PIPELINE_SAFE_KEYS: frozenset[str] = _BASE_TRACE_KEYS | frozenset({
    "arguments_summary",
    "reason",
    "error",
})

_AGENT_DECISION_SAFE_KEYS: frozenset[str] = _BASE_TRACE_KEYS | frozenset({
    "arguments_summary",
    "result_summary",
    "reason",
})

_SAFE_ARG_JSON_KEYS: frozenset[str] = frozenset({
    "reply_format_mode",
    "box_pages",
    "unresolved_box_pages",
    "languages",
    "confidence",
    "file_status",
    "status",
    "unsure",
    "unsure_reason",
    "has_substantial_second_language",
    "pages",
    "evidence_count",
    "dropped_count",
    "reclassified_to_address",
    "chosen_kind",
    "chosen_source",
    "pages_sent",
    "steps_used",
    "images_used",
    "images_sent",
    "generation_settings",
    "temperature",
    "reasoning_effort",
    "presence_penalty",
    "max_completion_tokens",
    "attempts",
    "doubt_id",
    "field",
    "decision",
    "cleared",
    "page",
    "dropped_results",
    "dropped_pages",
    "tokens_before",
    "tokens_after",
    "a2a_task_id",
    "a2a_request_id",
    "transient_retry",
    "transient_max_retries",
    "transient_wait_seconds",
    "transient_error_type",
    "lesson_ids",
})

_SAFE_REASON_CODE_RE = re.compile(
    r"^(?:"
    r"check:[A-Za-z0-9_.\-]+|"
    r"missing_sections:[0-9,]+|"
    r"\d+\s+review\s+reasons|"
    r"[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)|"
    r"Model reply (?:was )?truncated|"
    r"Hosted (?:JSON generation failed|request failed) \(HTTP [^)]+\)|"
    r"Request too large for hosted service \([^)]+\)|"
    r"stop_file|sigint|session_start|session_stop|resume|step_reused|step_invalidated|"
    r"no_saved_result|model_changed|prompt_version_changed|"
    r"agent_settings_changed|"
    r"code_or_reference_changed|context_size_changed|context_version_changed|"
    r"context_compacted|context_too_large|previous_failed|legacy_state_format"
    r")$"
)
_SAFE_FIELD_PAGE_RE = re.compile(r"^field=[A-Za-z0-9 /()_-]+ page=(?:None|\d+)$")


def _redacted(val: Any) -> str:
    return f"<redacted len={len(str(val))}>"


def _sanitize_arguments_summary(val: Any, redactions: dict[str, int]) -> Any:
    if val is None:
        return None
    if not isinstance(val, str):
        redactions["arguments_summary"] = redactions.get("arguments_summary", 0) + 1
        return _redacted(val)
    stripped = val.strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except (json.JSONDecodeError, TypeError):
            redactions["arguments_summary"] = redactions.get("arguments_summary", 0) + 1
            return _redacted(val)
        if not isinstance(obj, dict):
            redactions["arguments_summary"] = redactions.get("arguments_summary", 0) + 1
            return _redacted(val)
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if k in _SAFE_ARG_JSON_KEYS:
                cleaned[k] = v
            else:
                redactions[f"arguments_summary.{k}"] = redactions.get(f"arguments_summary.{k}", 0) + 1
                cleaned[k] = _redacted(v)
        return json.dumps(cleaned)
    if _SAFE_FIELD_PAGE_RE.match(stripped):
        return val
    redactions["arguments_summary"] = redactions.get("arguments_summary", 0) + 1
    return _redacted(val)


def sanitize_trace_event(event: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """Sanitize a trace event with a per-event-type allow-list so no file text or extracted values leak."""
    redactions: dict[str, int] = {}
    ev_type = str(event.get("event_type") or event.get("step") or "unknown")
    is_agent_decision = ev_type in _AGENT_DECISION_EVENTS
    allowed_keys = _AGENT_DECISION_SAFE_KEYS if is_agent_decision else _PIPELINE_SAFE_KEYS

    out: dict[str, Any] = {}
    for k, v in event.items():
        if k not in allowed_keys:
            redactions[k] = redactions.get(k, 0) + 1
            continue
        # Agent summaries are code-written counts; only a JSON one can carry model or file text.
        if k in ("arguments_summary", "result_summary") and (not is_agent_decision or str(v).lstrip().startswith("{")):
            out[k] = _sanitize_arguments_summary(v, redactions)
            continue
        if k in ("reason", "error") and not is_agent_decision and v is not None:
            s_val = str(v)
            if _SAFE_REASON_CODE_RE.match(s_val):
                out[k] = s_val
            else:
                redactions[k] = redactions.get(k, 0) + 1
                out[k] = _redacted(s_val)
            continue
        if k == "reason" and is_agent_decision:
            trunc = truncate_reason(v)
            out[k] = trunc
            if trunc:
                out["free_text"] = True
            continue
        out[k] = v
    return out, redactions


def truncate_reason(reason: str | None, max_chars: int = MAX_DECISION_REASON_CHARS) -> str:
    """Return stripped model reason truncated to max_chars (empty string when missing)."""
    if not reason:
        return ""
    cleaned = " ".join(str(reason).split())
    return cleaned[:max_chars]


_APPEND_LOCK = threading.Lock()


class TraceWriter:
    """Append structured JSONL trace events to disk."""

    def __init__(
        self,
        trace_path: str | Path,
        *,
        a2a_task_id: str | None = None,
        a2a_request_id: str | None = None,
    ) -> None:
        self.trace_path = Path(trace_path)
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        self.a2a_task_id = a2a_task_id
        self.a2a_request_id = a2a_request_id

    def _inject_a2a_ids(self, event: dict[str, Any]) -> dict[str, Any]:
        if self.a2a_task_id is not None and "a2a_task_id" not in event:
            event["a2a_task_id"] = self.a2a_task_id
        if self.a2a_request_id is not None and "a2a_request_id" not in event:
            event["a2a_request_id"] = self.a2a_request_id
        return event

    def log(
        self,
        *,
        run_id: str,
        file_hash: str,
        step: str,
        sds_pages: str | None = None,
        agent: str | None = None,
        tool: str | None = None,
        arguments_summary: str | None = None,
        model: str | None = None,
        provider_profile: str | None = None,
        api_key_label: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        thinking_tokens: int = 0,
        cached_tokens: int = 0,
        total_tokens: int | None = None,
        elapsed_seconds: float = 0.0,
        prompt_eval_seconds: float | None = None,
        eval_seconds: float | None = None,
        outcome: str = "",
        error: str | None = None,
        error_class: str | None = None,
        error_module: str | None = None,
        error_function: str | None = None,
        error_line: int | None = None,
        cost: float | None = None,
        lesson_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Write one JSON line event and return the event dict."""
        pt = input_tokens if prompt_tokens is None else prompt_tokens
        ct = output_tokens if completion_tokens is None else completion_tokens
        tt = (pt + ct + thinking_tokens) if total_tokens is None else total_tokens
        event: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "run_id": run_id,
            "file_hash": file_hash,
            "sds_pages": sds_pages,
            "agent": agent,
            "step": step,
            "tool": tool,
            "arguments_summary": arguments_summary,
            "model": model,
            "provider_profile": provider_profile,
            "api_key_label": api_key_label,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "thinking_tokens": thinking_tokens,
            "cached_tokens": cached_tokens,
            "total_tokens": tt,
            "elapsed_seconds": round(elapsed_seconds, 6),
            "prompt_eval_seconds": prompt_eval_seconds,
            "eval_seconds": eval_seconds,
            "result": outcome,
            "outcome": outcome,
            "reason": error,
            "error": error,
            "error_class": error_class,
            "error_module": error_module,
            "error_function": error_function,
            "error_line": error_line,
            "cost": cost,
        }
        for k, v in (
            ("lesson_ids", lesson_ids),
        ):
            if v is not None:
                event[k] = v
        sanitized, _ = sanitize_trace_event(self._inject_a2a_ids(event))
        self._append(sanitized)
        return sanitized

    def _append(self, event: dict[str, Any]) -> None:
        with _APPEND_LOCK, self.trace_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event) + "\n")

    def _write_event(self, event: dict[str, Any]) -> dict[str, Any]:
        sanitized, _ = sanitize_trace_event(self._inject_a2a_ids(event))
        self._append(sanitized)
        return sanitized

    def log_decision(
        self,
        *,
        run_id: str,
        file_id: str,
        agent: str,
        step: int | str,
        tool: str | None = None,
        arguments_summary: str = "",
        result_summary: str = "",
        reason: str | None = None,
        has_notes: bool = False,
        input_tokens: int = 0,
        output_tokens: int = 0,
        thinking_tokens: int = 0,
        total_tokens: int | None = None,
        elapsed_seconds: float = 0.0,
        outcome: str = "ok",
        event_type: str = "tool_call",
    ) -> dict[str, Any]:
        """Write one agent decision event without file text or extracted values."""
        tt = (input_tokens + output_tokens + thinking_tokens) if total_tokens is None else total_tokens
        ev: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event_type": event_type,
            "run_id": run_id,
            "file_id": file_id,
            "file_hash": file_id,
            "agent": agent,
            "step": step,
            "tool": tool,
            "arguments_summary": arguments_summary,
            "result_summary": result_summary,
            "reason": truncate_reason(reason),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "thinking_tokens": thinking_tokens,
            "total_tokens": tt,
            "elapsed_seconds": round(elapsed_seconds, 6),
            "outcome": outcome,
        }
        if has_notes:
            ev["free_text"] = True
        return self._write_event(ev)

    def log_limit(
        self,
        *,
        run_id: str,
        file_id: str,
        agent: str,
        step: int | str,
        limit_name: str,
        result_summary: str = "",
        reason: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        elapsed_seconds: float = 0.0,
    ) -> dict[str, Any]:
        """Write a loop limit-reached event."""
        return self._write_event({
            "timestamp": datetime.now(UTC).isoformat(),
            "event_type": "limit",
            "run_id": run_id,
            "file_id": file_id,
            "file_hash": file_id,
            "agent": agent,
            "step": step,
            "tool": None,
            "limit_name": limit_name,
            "arguments_summary": "",
            "result_summary": result_summary,
            "reason": truncate_reason(reason),
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "elapsed_seconds": round(elapsed_seconds, 6),
            "outcome": limit_name,
        })

    def log_session_event(
        self,
        *,
        event_type: str,
        run_id: str,
        file_id: str = "session",
        step: str = "",
        outcome: str = "",
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Write a session/resume/invalidation lifecycle event (no free text or values)."""
        return self._write_event({
            "timestamp": datetime.now(UTC).isoformat(),
            "event_type": event_type,
            "run_id": run_id,
            "file_id": file_id,
            "file_hash": file_id,
            "step": step or event_type,
            "outcome": outcome,
            "reason": reason,
        })


def read_trace_events(trace_path: Path) -> list[dict[str, Any]]:
    """Read JSONL trace events, skipping a truncated final line while raising on middle corruption."""
    path = Path(trace_path)
    if not path.is_file():
        return []
    raw_lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    events: list[dict[str, Any]] = []
    last_idx = len(raw_lines) - 1
    for idx, line in enumerate(raw_lines):
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            if idx == last_idx:
                _LOG.debug("Skipping incomplete final trace line in %s: %s", path, exc)
                break
            raise
        if isinstance(item, dict):
            events.append(item)
    return events
