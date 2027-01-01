"""Clean stop when a hosted rate limit wait is too long: close the rest of the run without losing results."""

from __future__ import annotations

from typing import Any

from ..store.state import StateStore
from .calls import FileEntry
from .context import RunContext
from .repeats import note_matches
from .support import _not_done_record


def _reuse_saved_for_remaining(ctx: RunContext, state: StateStore, rem_entry: dict[str, Any], rem_hash: str) -> bool:
    """Reuse a result saved earlier for a remaining unit; return True when it was added to the results."""
    rem_num = int(rem_entry["file_number"])
    rem_name = str(rem_entry.get("name") or f"file_{rem_num}.pdf")
    rem_cached, _ = state.get_completed(
        ctx.run_id,
        rem_hash,
        ctx.model.model_name,
        ctx.prompt_version,
        context_size=ctx.context_size,
        code_ref_hash=ctx.code_ref_hash,
    )
    if rem_cached is None:
        return False
    rem_cached["file_name"] = rem_name
    ctx.reused_count += 1
    if ctx.tracer is not None:
        ctx.tracer.log(
            run_id=ctx.run_id,
            file_hash=rem_hash,
            step="resume_skip",
            model=ctx.model.model_name,
            outcome=str(rem_cached.get("status", "skipped")),
        )
    ctx.emit(f"file {rem_num}/{ctx.total_listed} | step=resume_skip | outcome={rem_cached.get('status')}")
    ctx.file_outcomes.append(
        {
            "file_number": rem_num,
            "status": rem_cached.get("status"),
            "stopped_step": "resume_skip",
            "reason": "",
        }
    )
    ctx.results.append(rem_cached)
    return True


def stop_run_on_rate_limit(
    ctx: RunContext,
    fe: FileEntry,
    sds_pages: str | None,
    entries: list[dict[str, Any]],
    pf_idx: int,
    reason: str,
) -> None:
    """Stop the run cleanly: reuse saved results where they exist and mark everything else Not Done."""
    ctx.stopped_early = True
    ctx.rate_limit_stopped = True
    ctx.early_stop_reason = reason
    if ctx.tracer is not None:
        ctx.tracer.log(
            run_id=ctx.run_id,
            file_hash=fe.file_hash,
            sds_pages=sds_pages,
            step="rate_limit_stop",
            model=ctx.model.model_name,
            outcome="stopped",
            error=ctx.early_stop_reason,
        )
    ctx.emit(f"Run stopped cleanly: {ctx.early_stop_reason}")
    close_entries(ctx, entries[pf_idx:], reuse_first=False)


def close_entries(ctx: RunContext, remaining: list[dict[str, Any]], *, reuse_first: bool) -> None:
    """Close units after a rate-limit stop. reuse_first is False when the first one is the unit that hit it."""
    for rem_offset, rem_entry in enumerate(remaining):
        rem_num = int(rem_entry["file_number"])
        rem_name = str(rem_entry.get("name") or f"file_{rem_num}.pdf")
        rem_hash = str(rem_entry.get("_state_key") or rem_entry.get("file_hash") or "")
        if (rem_offset > 0 or reuse_first) and ctx.state is not None and rem_hash and _reuse_saved_for_remaining(ctx, ctx.state, rem_entry, rem_hash):
            note_matches(ctx, ctx.results[-1], rem_entry)
            continue
        ctx.file_outcomes.append(
            {
                "file_number": rem_num,
                "status": "Not Done",
                "stopped_step": "rate_limit_stop",
                "reason": ctx.early_stop_reason,
            }
        )
        nd_rec = _not_done_record(rem_name, ctx.early_stop_reason)
        nd_rec["file_number"] = rem_num
        if rem_entry.get("file_hash"):
            nd_rec["file_hash"] = str(rem_entry["file_hash"])
        ctx.results.append(nd_rec)
        note_matches(ctx, ctx.results[-1], rem_entry)
