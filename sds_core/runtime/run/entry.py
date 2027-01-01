"""One run entry: cases that end before any extraction, then hand over to the file extraction step."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...extract import fields as f
from ...extract.terminal import mark_terminal
from ...reference import load_max_pages_per_file
from ..spend.budget import BudgetExceededError
from .calls import FileEntry
from .context import RunContext, stop_text
from .documents import mark_several, process_found_documents
from .file import extract_file
from .repeats import note_matches


def _skip_unlisted_file(ctx: RunContext, listed_num: int, pf_status: str) -> None:
    """A listed file the finder could not use (missing, or several matches): record it and move on."""
    ctx.emit(f"file {listed_num}/{ctx.total_listed} | step=preflight | outcome={pf_status}")
    ctx.file_outcomes.append(
        {"file_number": listed_num, "status": pf_status, "stopped_step": "preflight", "reason": pf_status}
    )
    if ctx.finder_result is None:
        missing_path = Path(ctx.file_paths[listed_num - 1])
        missing_rec = mark_terminal(
            f.SdsRecord(
                file_name=missing_path.name,
                page_from=0,
                page_to=0,
                status="Failed",
                doubts=[f"PDF read error (missing_file): File does not exist: {missing_path.name}"],
            )
        )
        ctx.results.append(missing_rec.to_dict())


def _skip_page_limit_file(ctx: RunContext, fe: FileEntry) -> None:
    """A file over the page limit: record a Needs Review row and move on."""
    entry = fe.entry
    pg_count = int(entry.get("page_count") or 0)
    pg_limit = int(entry.get("page_limit") or load_max_pages_per_file())
    limit_reason = str(entry.get("error") or f"File has {pg_count} pages, exceeding the {pg_limit}-page limit")
    limit_origin = {
        "reason": limit_reason,
        "check": "page_limit_exceeded",
        "field": "Document",
        "page": None,
        "mandatory": True,
    }
    limit_rec = f.SdsRecord(
        file_name=fe.path.name,
        page_from=0,
        page_to=0,
        status="Needs Review",
        review_reasons=[limit_reason],
        doubts=[limit_reason],
        doubt_origins=[limit_origin],
        review_origins=[dict(limit_origin)],
    )
    if ctx.tracer is not None:
        ctx.tracer.log(
            run_id=ctx.run_id,
            file_hash=fe.file_hash,
            step="page_limit_exceeded",
            model=ctx.model.model_name,
            outcome="Needs Review",
            error=limit_reason,
        )
    ctx.emit(
        f"file {fe.listed_num}/{ctx.total_listed} | step=page_limit_exceeded | outcome=Needs Review ({pg_count} > {pg_limit})"
    )
    ctx.file_outcomes.append(
        {
            "file_number": fe.listed_num,
            "status": "Needs Review",
            "stopped_step": "page_limit_exceeded",
            "reason": limit_reason,
            "page_count": pg_count,
            "page_limit": pg_limit,
        }
    )
    ctx.results.append(limit_rec.to_dict())


def _reuse_saved_result(ctx: RunContext, fe: FileEntry) -> bool:
    """Reuse a finished result saved earlier (checked first so an early stop never overwrites it)."""
    state = ctx.state
    if state is None:
        return False
    cached, not_reused_reason = state.get_completed(
        ctx.run_id,
        fe.state_key,
        ctx.model.model_name,
        ctx.prompt_version,
        context_size=ctx.context_size,
        code_ref_hash=ctx.code_ref_hash,
    )
    if cached is not None:
        cached["file_name"] = fe.path.name
        ctx.reused_count += 1
        if ctx.tracer is not None:
            ctx.tracer.log(
                run_id=ctx.run_id,
                file_hash=fe.file_hash,
                step="resume_skip",
                model=ctx.model.model_name,
                outcome=str(cached.get("status", "skipped")),
            )
            ctx.tracer.log_session_event(
                event_type="step_reused",
                run_id=ctx.run_id,
                file_id=fe.state_key,
                step="extraction_done",
                outcome="reused",
            )
        ctx.emit(
            f"file {fe.listed_num}/{ctx.total_listed}{fe.sds_tag} | step=resume_skip | outcome={cached.get('status')}"
        )
        ctx.file_outcomes.append(
            {"file_number": fe.listed_num, "status": cached.get("status"), "stopped_step": "resume_skip", "reason": ""}
        )
        ctx.results.append(cached)
        return True
    if not_reused_reason is not None:
        ctx.not_reused_reasons[not_reused_reason] += 1
        if not_reused_reason != "no_saved_result" and ctx.tracer is not None:
            ctx.tracer.log_session_event(
                event_type="step_invalidated",
                run_id=ctx.run_id,
                file_id=fe.file_hash,
                step="extraction_done",
                outcome="invalidated",
                reason=not_reused_reason,
            )
    return False


def _record_stopped_file(ctx: RunContext, fe: FileEntry) -> None:
    """The run is stopping: an operator or budget stop leaves the file Not Done, an early stop marks it Failed."""
    listed_num = fe.listed_num
    if ctx.user_stopped or ctx.budget_stopped:
        nd_rec = mark_terminal(f.SdsRecord(
            file_name=fe.path.name,
            page_from=0,
            page_to=0,
            status="Not Done",
            doubts=[ctx.early_stop_reason],
        )).to_dict()
        ctx.file_outcomes.append(
            {
                "file_number": listed_num,
                "status": "Not Done",
                "stopped_step": "budget_exceeded" if ctx.budget_stopped else "stop_requested",
                "reason": ctx.early_stop_reason,
            }
        )
        ctx.results.append(nd_rec)
        return
    failed = mark_terminal(
        f.SdsRecord(
            file_name=fe.path.name,
            page_from=0,
            page_to=0,
            status="Failed",
            doubts=[ctx.early_stop_reason],
        )
    )
    failed_dict = failed.to_dict()
    if ctx.tracer is not None:
        ctx.tracer.log(
            run_id=ctx.run_id,
            file_hash=fe.file_hash,
            step="early_stop",
            model=ctx.model.model_name,
            outcome="Failed",
            error=ctx.early_stop_reason,
        )
    if ctx.state is not None:
        ctx.state.save_result(
            run_id=ctx.run_id,
            file_hash=fe.state_key,
            file_name=fe.path.name,
            model_name=ctx.model.model_name,
            prompt_version=ctx.prompt_version,
            context_size=ctx.context_size,
            code_ref_hash=ctx.code_ref_hash,
            status="Failed",
            record_dict=failed_dict,
        )
    ctx.emit(f"file {listed_num}/{ctx.total_listed} | step=early_stop | outcome=Failed")
    ctx.file_outcomes.append(
        {"file_number": listed_num, "status": "Failed", "stopped_step": "early_stop", "reason": ctx.early_stop_reason}
    )
    ctx.results.append(failed_dict)


def _process_new_unit(ctx: RunContext, entries: list[dict[str, Any]], pf_idx: int) -> bool:
    """Process one unit; True when the run loop must stop."""
    entry = entries[pf_idx]
    listed_num = int(entry["file_number"])
    pf_status = str(entry.get("status"))

    if pf_status in ("missing", "several"):
        _skip_unlisted_file(ctx, listed_num, pf_status)
        return False

    fe = FileEntry.from_entry(entry)
    if pf_status == "page_limit_exceeded":
        _skip_page_limit_file(ctx, fe)
        return False

    if _reuse_saved_result(ctx, fe):
        return False

    stop_code = ctx.stop_reason()
    if stop_code is not None and not ctx.stopped_early:
        ctx.stopped_early = True
        ctx.user_stopped = True
        ctx.user_stop_code = stop_code
        ctx.early_stop_reason = stop_text(stop_code)

    if ctx.stopped_early or ctx.budget_stopped:
        _record_stopped_file(ctx, fe)
        return False

    try:
        return extract_file(ctx, fe, entries, pf_idx)
    except BudgetExceededError:
        ctx.budget_stopped = True
        ctx.early_stop_reason = "Spending limit reached"
        _record_stopped_file(ctx, fe)
        return False


def process_entry(ctx: RunContext, entries: list[dict[str, Any]], pf_idx: int) -> bool:
    """Process one execution entry; return True when the run loop must stop (rate-limit stop)."""
    entry = entries[pf_idx]
    results_before = len(ctx.results)
    try:
        if entry.get("same_content_as") is not None and not entry.get("_agent_found"):
            ctx.repeat_copy_count += 1
        outcomes_before = len(ctx.file_outcomes)
        stop = _process_new_unit(ctx, entries, pf_idx)
        if not entry.get("_agent_found"):  # the listing that found it marks its rows
            if not stop:
                stop = process_found_documents(ctx, entry, results_before, outcomes_before, process_entry)
            rows = ctx.results[results_before:]
            mark_several(rows)
            for rec in rows:
                note_matches(ctx, rec, entry)
        return stop
    finally:
        file_number = entry.get("file_number")
        file_hash = str(entry.get("file_hash") or "")
        for rec in ctx.results[results_before:]:
            if file_number is not None:
                rec.setdefault("file_number", int(file_number))
            if file_hash:
                rec.setdefault("file_hash", file_hash)
