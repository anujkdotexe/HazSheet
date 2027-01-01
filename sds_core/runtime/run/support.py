"""Run helpers: run IDs, progress lines, call artifacts, failure summaries, and kit-group finishing."""

from __future__ import annotations

import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...extract import fields as f

DEFAULT_EARLY_STOP_LIMIT = 3
DEFAULT_WAIT_PROGRESS_SECONDS = 30.0


def new_run_id() -> str:
    """Return a unique run ID for a fresh run."""
    return datetime.now(UTC).strftime("run_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]


def _emit_progress(stream: Any, message: str) -> None:
    """Write a flushed progress line to stderr (or custom stream)."""
    target = stream if stream is not None else sys.stderr
    target.write(message + "\n")
    target.flush()


def _next_call_artifact_path(
    calls_dir: Path,
    *,
    file_index: int,
    file_hash: str,
    attempt: int,
    page_range: str | None = None,
) -> Path:
    """Return a non-existing path in calls_dir so prior call records are never overwritten."""
    calls_dir.mkdir(parents=True, exist_ok=True)
    base_hash = file_hash.split(":", 1)[0][:8]
    range_part = f"_{page_range}" if page_range else ""
    stem = f"file_{file_index:03d}_{base_hash}{range_part}_attempt_{attempt}"
    candidate = calls_dir / f"{stem}.json"
    if not candidate.exists():
        return candidate
    suffix = 2
    while True:
        alt = calls_dir / f"{stem}_r{suffix}.json"
        if not alt.exists():
            return alt
        suffix += 1


def _write_call_artifact(
    call_path: Path | None,
    *,
    file_index: int,
    file_hash: str,
    attempt: int,
    model_name: str | None,
    messages: list[dict[str, str]],
    schema: dict[str, Any] | None,
    reply_text: str | None,
    error: str | None,
    outcome: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    thinking_tokens: int = 0,
    total_tokens: int | None = None,
    elapsed_seconds: float = 0.0,
    prompt_eval_seconds: float | None = None,
    eval_seconds: float | None = None,
) -> None:
    if call_path is None:
        return
    p_tok = input_tokens if prompt_tokens is None else prompt_tokens
    c_tok = output_tokens if completion_tokens is None else completion_tokens
    tot_tok = (p_tok + c_tok + thinking_tokens) if total_tokens is None else total_tokens
    payload = {
        "file_number": file_index,
        "file_hash": file_hash,
        "attempt": attempt,
        "model": model_name,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "prompt_tokens": p_tok,
        "completion_tokens": c_tok,
        "thinking_tokens": thinking_tokens,
        "total_tokens": tot_tok,
        "elapsed_seconds": elapsed_seconds,
        "prompt_eval_seconds": prompt_eval_seconds,
        "eval_seconds": eval_seconds,
        "outcome": outcome,
        "error": error,
        "schema": schema,
        "messages": messages,
        "reply_text": reply_text,
    }
    call_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _not_done_record(file_name: str, reason: str) -> dict[str, Any]:
    """Return a non-saved placeholder record for files not run after a clean stop."""
    return {
        "file_name": file_name,
        "page_from": 0,
        "page_to": 0,
        "status": "Not Done",
        "review_reasons": [reason],
        "doubts": [reason],
    }


def _agent_of_step(event: dict[str, Any]) -> str | None:
    """The agent whose model call an event records ('brain_step_2' is the lead's), else None."""
    name, mark, _number = str(event.get("step", "")).rpartition("_step_")
    return name if mark else None


def _failure_signature(record: f.SdsRecord, events: list[dict[str, Any]]) -> tuple[str, str]:
    """Return (step_group, error_type) for consecutive-failure early-stop tracking."""
    if events:
        last_evt = events[-1]
        outcome = str(last_evt.get("outcome") or "failed")
        err = str(last_evt.get("error") or "")
        step = "model_call" if _agent_of_step(last_evt) else str(last_evt.get("step"))
        if outcome in ("model_error", "unexpected_error"):
            return step, f"{outcome}:{err}"
        return step, outcome
    return "extract", (record.review_reasons[0] if record.review_reasons else "Failed")


_TOKEN_KEYS = ("input_tokens", "output_tokens", "thinking_tokens")


def _token_sums(events: list[dict[str, Any]]) -> dict[str, int]:
    sums = {key: sum(int(e.get(key) or 0) for e in events) for key in _TOKEN_KEYS}
    sums["total_tokens"] = sum(
        int(e.get("total_tokens") or sum(int(e.get(key) or 0) for key in _TOKEN_KEYS)) for e in events
    )
    # Part of input_tokens, so it stays out of _TOKEN_KEYS and the total.
    sums["cached_tokens"] = sum(int(e.get("cached_tokens") or 0) for e in events)
    return sums


def _summarize_model_events(model_events: list[dict[str, Any]]) -> dict[str, Any]:
    """Token counts of one file's model calls, in all and for each agent."""
    calls = [e for e in model_events if _agent_of_step(e)]
    agents = sorted({str(_agent_of_step(e)) for e in calls})
    return {
        **_token_sums(calls),
        "tokens_by_role": {name: _token_sums([e for e in calls if _agent_of_step(e) == name]) for name in agents},
        "calls": len(calls),
    }


def _stopped_step_label(entry: dict[str, Any], record: f.SdsRecord, model_events: list[dict[str, Any]]) -> str:
    """Choose a clear stopped_step label for run_summary.json."""
    if entry.get("status") == "page_limit_exceeded":
        return "page_limit_exceeded"
    if entry.get("status") == "unreadable":
        return "unreadable"
    if model_events:
        return str(model_events[-1]["step"])
    if entry.get("text_pages") == 0:
        return "scan_only"
    return "record"
