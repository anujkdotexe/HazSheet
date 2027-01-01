"""End of a run: build and save run_summary.json then close the session."""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Mapping
from typing import Any

from ...reference import load_max_pages_per_file
from ..spend.budget import usd_to_inr
from .context import RunContext

_TOKEN_KEYS = ("input_tokens", "output_tokens", "thinking_tokens", "cached_tokens", "total_tokens")


def _role_tokens(file_outcomes: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Sum each agent's token counts over all file outcomes."""
    totals: dict[str, dict[str, int]] = {}
    for outcome in file_outcomes:
        for role, counts in (outcome.get("tokens_by_role") or {}).items():
            into = totals.setdefault(role, dict.fromkeys(_TOKEN_KEYS, 0))
            for key in _TOKEN_KEYS:
                into[key] += int(counts.get(key) or 0)
    return totals


def _tool_totals(file_outcomes: list[dict[str, Any]]) -> Counter[str]:
    total: Counter[str] = Counter()
    for outcome in file_outcomes:
        for name, count in (outcome.get("tool_calls_by_tool") or {}).items():
            total[str(name)] += int(count)
    return total


def _token_totals(ctx: RunContext) -> dict[str, int]:
    outcomes = ctx.file_outcomes
    return {
        "input_tokens": ctx.total_in_tokens,
        "output_tokens": ctx.total_out_tokens,
        "prompt_tokens": ctx.total_in_tokens,
        "completion_tokens": ctx.total_out_tokens,
        "thinking_tokens": sum(int(o.get("thinking_tokens") or 0) for o in outcomes),
        "cached_tokens": sum(int(o.get("cached_tokens") or 0) for o in outcomes),
        "total_tokens": sum(
            int(o.get("total_tokens") or ((o.get("input_tokens") or 0) + (o.get("output_tokens") or 0)))
            for o in outcomes
        ),
    }


BUDGET_STOP_MESSAGE = "Spending limit reached."
TIME_LIMIT_STOP_MESSAGE = "Run stopped at its time limit. Resume it to read the remaining files."


def run_end_status(summary: Mapping[str, Any] | None, stop_file_exists: bool = False) -> tuple[str, str]:
    """Map run_summary.json fields (and fallback STOP file) to (status, message)."""
    data = summary or {}
    budget_stopped = bool(data.get("budget_stopped"))
    user_stopped = bool(data.get("user_stopped")) if "user_stopped" in data else bool(stop_file_exists)
    stopped_early = bool(data.get("stopped_early"))
    counts = data.get("counts_per_status")
    if isinstance(counts, Mapping):
        not_done_count = int(counts.get("Not Done", 0) or 0)
    else:
        not_done_count = int(data.get("not_done_count") or 0)
    incomplete = bool(data.get("incomplete")) or not_done_count > 0

    if budget_stopped:
        return "stopped", BUDGET_STOP_MESSAGE
    if data.get("time_limit_reached"):
        return "stopped", TIME_LIMIT_STOP_MESSAGE
    if user_stopped:
        return "stopped", "Run stopped by user."
    if stopped_early:
        return "failed", "Run stopped early after repeated model failures."
    if incomplete:
        return "failed", "Run finished with incomplete files."
    return "finished", "Run completed."


def build_run_summary(ctx: RunContext, total_elapsed: float, status_counts: Counter[str]) -> dict[str, Any]:
    """Build the run_summary.json content from the run context."""
    model = ctx.model
    pf_counts = ctx.pf_counts
    file_outcomes = ctx.file_outcomes
    not_done_count = int(status_counts.get("Not Done", 0))
    is_incomplete = not_done_count > 0
    total_tool_calls = _tool_totals(file_outcomes)
    return {
        "run_id": ctx.run_id,
        "model": model.model_name,
        "provider_profile": getattr(model, "profile", None),
        "api_key_label": getattr(model, "api_key_label", None),
        "backup_key_used": getattr(model, "backup_key_used", None),
        "incomplete": is_incomplete,
        "not_done_count": not_done_count,
        "not_done_reason": ctx.early_stop_reason if is_incomplete else "",
        "stopped_early": ctx.stopped_early,
        "user_stopped": ctx.user_stopped,
        "time_limit_reached": ctx.user_stop_code == "time_limit",
        "budget_stopped": ctx.budget_stopped,
        "budget_usd": ctx.budget_usd,
        "budget_inr": round(usd_to_inr(ctx.budget_usd), 4) if ctx.budget_usd is not None else None,
        "spend_usd": (
            0.0
            if ctx.spend_tracker is None
            else ("unknown" if not ctx.spend_tracker.cost_known else round(ctx.spend_tracker.spent_usd, 9))
        ),
        "spend_inr": (
            0.0
            if ctx.spend_tracker is None
            else ("unknown" if not ctx.spend_tracker.cost_known else round(ctx.spend_tracker.spent_inr, 6))
        ),
        "early_stop_reason": ctx.early_stop_reason,
        "total_files": ctx.total_listed,
        "reused_count": ctx.reused_count,
        "repeat_copy_count": ctx.repeat_copy_count,
        "not_reused_count": sum(ctx.not_reused_reasons.values()),
        "not_reused_reasons": dict(ctx.not_reused_reasons),
        "reply_format_mode": ctx.reply_format_mode,
        "max_pages_per_file": load_max_pages_per_file(),
        "page_limit_exceeded_count": pf_counts.get("page_limit_exceeded", 0),
        "kit_count": ctx.kit_count,
        "counts_per_status": dict(status_counts),
        "prompt_version": ctx.prompt_label,
        "tokens": _token_totals(ctx),
        "tokens_by_role": _role_tokens(file_outcomes),
        "http_requests": int(getattr(model, "http_requests", 0) or 0),
        "http_errors": int(getattr(model, "http_errors", 0) or 0),
        "retries": int(getattr(model, "retries", 0) or 0),
        "timeouts": int(getattr(model, "timeouts", 0) or 0),
        "transient_retries": int(getattr(model, "transient_retries", 0) or 0),
        "total_steps": sum(int(o.get("steps") or 0) for o in file_outcomes),
        "tool_calls_by_tool": dict(total_tool_calls),
        "elapsed_seconds": total_elapsed,
        "timing": {
            "parallel_files": ctx.parallel_files,
            "elapsed_seconds": total_elapsed,
            "file_seconds_total": round(ctx.file_seconds, 3),
        },
        "files": file_outcomes,
    }


def finish_run(ctx: RunContext) -> None:
    """Save the summary files, report the run, and close the session in the state store and trace."""
    total_elapsed = round(time.perf_counter() - ctx.run_t0, 3)
    status_counts = Counter(str(o.get("status") or "Unknown") for o in ctx.file_outcomes)
    is_incomplete = int(status_counts.get("Not Done", 0)) > 0
    run_summary = build_run_summary(ctx, total_elapsed, status_counts)
    if ctx.run_dir is not None:
        (ctx.run_dir / "run_summary.json").write_text(json.dumps(run_summary, indent=2) + "\n", encoding="utf-8")

    ctx.emit(
        f"Run summary: total={ctx.total_listed} reused={ctx.reused_count} statuses={dict(status_counts)} "
        f"tokens_in={ctx.total_in_tokens} tokens_out={ctx.total_out_tokens} "
        f"stopped_early={ctx.stopped_early} elapsed={total_elapsed:.3f}s",
    )
    if ctx.state is not None:
        final_sess_status = (
            "stopped" if (ctx.user_stopped or ctx.budget_stopped) else ("failed" if is_incomplete else "finished")
        )
        ctx.state.finish_session(ctx.run_id, final_sess_status)
    if ctx.tracer is not None and run_summary.get("backup_key_used") is not None:
        bk = run_summary["backup_key_used"]
        ctx.tracer.log_session_event(
            event_type="backup_key_switch",
            run_id=ctx.run_id,
            outcome="switched",
            reason=str(bk.get("reason") or ""),
        )
    if ctx.tracer is not None and (ctx.user_stopped or ctx.budget_stopped):
        ctx.tracer.log_session_event(
            event_type="session_stop",
            run_id=ctx.run_id,
            outcome="stopped",
            reason="budget_exceeded" if ctx.budget_stopped else (ctx.user_stop_code or "stop_file"),
        )
