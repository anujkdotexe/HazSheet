"""Per-file outcome rows and the consecutive-failure early stop rule."""

from __future__ import annotations

from typing import Any

from ...extract import fields as f
from .calls import FileEntry
from .context import RunContext
from .support import _stopped_step_label, _summarize_model_events


def register_failure(ctx: RunContext, sig: tuple[str, str]) -> None:
    """Count a failure; stop the run early when the same failure repeats early_stop_limit times in a row."""
    if ctx.failure_log is not None:
        ctx.failure_log.append(sig)
        return
    if sig == ctx.last_failure_sig:
        ctx.consecutive_failures += 1
    else:
        ctx.last_failure_sig = sig
        ctx.consecutive_failures = 1
    if ctx.early_stop_limit > 0 and ctx.consecutive_failures >= ctx.early_stop_limit:
        ctx.stopped_early = True
        ctx.early_stop_reason = f"Run stopped early: {ctx.consecutive_failures} consecutive failures ({sig[0]}:{sig[1]})"
        ctx.emit(ctx.early_stop_reason)


def reset_failures(ctx: RunContext) -> None:
    """A readable, non-failed file ends the failure streak."""
    if ctx.failure_log is not None:
        ctx.failure_log.append(None)
    ctx.consecutive_failures = 0
    ctx.last_failure_sig = None


def build_file_outcome(
    fe: FileEntry, record: f.SdsRecord, model_events: list[dict[str, Any]]
) -> dict[str, Any]:
    """Build the run_summary.json row for a file that was extracted."""
    entry = fe.entry
    loop_ev = next((e for e in reversed(model_events) if e.get("step") == "loop_summary"), None)
    tok_summary = _summarize_model_events(model_events)
    file_steps = int(loop_ev.get("steps_used") or 0) if loop_ev else tok_summary["calls"]
    file_tools = dict(loop_ev.get("tool_calls_by_tool") or {}) if loop_ev else {}
    return {
        "file_number": fe.listed_num,
        "status": record.status,
        "stopped_step": _stopped_step_label(entry, record, model_events),
        "reason": "; ".join(record.review_reasons) if record.review_reasons else "",
        "steps": file_steps,
        "tool_calls_by_tool": file_tools,
        "input_tokens": tok_summary["input_tokens"],
        "output_tokens": tok_summary["output_tokens"],
        "thinking_tokens": tok_summary["thinking_tokens"],
        "cached_tokens": tok_summary["cached_tokens"],
        "total_tokens": tok_summary["total_tokens"],
        "tokens_by_role": tok_summary["tokens_by_role"],
    }


def build_error_outcome(
    fe: FileEntry,
    model_events: list[dict[str, Any]],
    *,
    err_name: str,
    err_module: str | None,
    err_func: str | None,
    err_line: int | None,
) -> dict[str, Any]:
    """Build the run_summary.json row for a file whose processing raised an error."""
    tok_summary = _summarize_model_events(model_events)
    return {
        "file_number": fe.listed_num,
        "status": "Failed",
        "stopped_step": "file_error",
        "reason": err_name,
        "error_class": err_name,
        "error_module": err_module,
        "error_function": err_func,
        "error_line": err_line,
        "steps": tok_summary["calls"],
        "input_tokens": tok_summary["input_tokens"],
        "output_tokens": tok_summary["output_tokens"],
        "thinking_tokens": tok_summary["thinking_tokens"],
        "cached_tokens": tok_summary["cached_tokens"],
        "total_tokens": tok_summary["total_tokens"],
        "tokens_by_role": tok_summary["tokens_by_role"],
    }
