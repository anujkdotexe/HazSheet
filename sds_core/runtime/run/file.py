"""Extraction of one file (or one SDS inside a file): read, extract, post-process, save, and per-file errors."""

from __future__ import annotations

import time
import traceback
from pathlib import Path
from typing import Any

from ...brain.entry import extract_sds
from ...brain.reuse import EarlierRecords, mark_read_with
from ...extract import fields as f
from ...extract.terminal import mark_terminal
from ...read.page_range import slice_pdf_result
from ...read.pdf_reader import read_pdf
from ...read.positions import locate_record_positions
from ..model import HostedWaitTooLongError
from ..models.hosted_transient import attach_transient_retry_trace
from ..spend.budget import BudgetExceededError
from .calls import CallHooks, FileEntry
from .context import RunContext, stop_text
from .outcomes import (
    build_error_outcome,
    build_file_outcome,
    register_failure,
    reset_failures,
)
from .rate_stop import stop_run_on_rate_limit
from .repeats import earlier_records, earlier_run_records, match_facts
from .support import _failure_signature
from .trace_events import log_file_trace


def _read_file(ctx: RunContext, fe: FileEntry) -> tuple[dict[str, Any], bool, str | None]:
    """Read the PDF (from the preflight cache when present); return (result, read_ok, sds_pages)."""
    listed_num = fe.listed_num
    ctx.emit(f"file {listed_num}/{ctx.total_listed} | step=read_pdf | start")
    t_read = time.perf_counter()
    pdf_result = (
        ctx.pdf_cache.get(listed_num)
        if listed_num in ctx.pdf_cache
        else read_pdf(fe.path)
    )
    if listed_num not in ctx.pdf_cache:
        ctx.pdf_cache[listed_num] = pdf_result
    read_elapsed = time.perf_counter() - t_read
    read_ok = bool(pdf_result.get("ok"))
    read_outcome = "ok" if read_ok else str(pdf_result.get("error_type", "error"))
    sds_pages = f"1-{pdf_result.get('page_count', 0)}" if read_ok else None
    if ctx.tracer is not None:
        ctx.tracer.log(
            run_id=ctx.run_id,
            file_hash=fe.file_hash,
            sds_pages=sds_pages,
            step="read_pdf",
            elapsed_seconds=read_elapsed,
            outcome=read_outcome,
            error=None if read_ok else read_outcome,
        )
    ctx.emit(
        f"file {listed_num}/{ctx.total_listed}{fe.sds_tag} | step=read_pdf | outcome={read_outcome} | {read_elapsed:.3f}s"
    )
    return pdf_result, read_ok, sds_pages


def _call_extractor(
    ctx: RunContext,
    fe: FileEntry,
    hooks: CallHooks,
    entries: list[dict[str, Any]],
    pf_idx: int,
    pdf_result: dict[str, Any],
    earlier: EarlierRecords | None,
) -> tuple[f.SdsRecord | None, list[dict[str, Any]], dict[int, int] | None]:
    """Run the agent on the unit; return (None, events, phys_map) after a rate-limit stop."""
    seg_obj = fe.seg_obj
    seg_pdf_result, phys_map = (
        slice_pdf_result(pdf_result, seg_obj)
        if (fe.is_split_unit and seg_obj is not None)
        else (pdf_result, None)
    )
    attach_transient_retry_trace(
        ctx.model,
        ctx.tracer,
        run_id=ctx.run_id,
        file_hash=fe.file_hash,
        sds_pages=hooks.sds_pages,
        emit=lambda m, _ln=fe.listed_num: ctx.emit(f"file {_ln}/{ctx.total_listed} | {m}"),
    )
    model_events: list[dict[str, Any]] = []
    ctx.last_model_events = model_events
    try:
        record, model_events = extract_sds(
            seg_pdf_result,
            ctx.model,
            today=ctx.run_date,
            on_call_start=hooks.on_call_start,
            on_call_end=hooks.on_call_end,
            on_rate_limit_wait=hooks.on_rate_limit_wait,
            pdf_path=fe.path,
            trace_writer=ctx.tracer,
            run_id=ctx.run_id,
            file_hash=fe.state_key,
            stop_requested=ctx.stop_requested,
            events_out=model_events,
            physical_page_map=phys_map,
            kit_part=bool(fe.entry.get("_kit_part")),
            one_of_several=bool(fe.entry.get("_agent_found")),
            matches=match_facts(ctx, fe.entry, earlier),
            earlier=earlier,
            use_memory=ctx.use_memory,
            active_memory_lessons=ctx.active_memory_lessons,
        )
        if fe.entry.get("_agent_found"):  # a document the agent found in the file has its own pages
            record.page_from, record.page_to = seg_obj.page_from, seg_obj.page_to
    except HostedWaitTooLongError as exc:
        reason = str(exc)
        if exc.limit_type == "stopped":
            ctx.mark_user_stopped()
            reason = ctx.early_stop_reason
        stop_run_on_rate_limit(ctx, fe, hooks.sds_pages, entries, pf_idx, reason)
        return None, model_events, phys_map
    finally:
        hooks.stop_wait()
    return record, model_events, phys_map


def _track_failures(
    ctx: RunContext, record: f.SdsRecord, model_events: list[dict[str, Any]], read_ok: bool
) -> None:
    """Update the consecutive-failure streak after a file (only readable files count)."""
    if read_ok and record.status == "Failed":
        register_failure(ctx, _failure_signature(record, model_events))
    elif read_ok:
        reset_failures(ctx)


def _save_finished_record(
    ctx: RunContext,
    fe: FileEntry,
    record: f.SdsRecord,
    record_dict: dict[str, Any],
    phys_map: dict[int, int] | None,
    sds_pages: str | None,
) -> None:
    state = ctx.state
    if state is None:
        return
    _save_positions(ctx, fe, fe.state_key, record, phys_map, sds_pages)
    state.save_result(
        run_id=ctx.run_id,
        file_hash=fe.state_key,
        file_name=fe.path.name,
        model_name=ctx.model.model_name,
        prompt_version=ctx.prompt_version,
        context_size=ctx.context_size,
        code_ref_hash=ctx.code_ref_hash,
        status=str(record.status or "Needs Review"),
        record_dict=record_dict,
    )


def _save_positions(
    ctx: RunContext,
    fe: FileEntry,
    key: str,
    record: f.SdsRecord,
    phys_map: dict[int, int] | None,
    sds_pages: str | None,
) -> None:
    """Note where on the pages the values stand, for the review screen."""
    state = ctx.state
    try:
        positions = locate_record_positions(
            fe.path, record, physical_page_map=phys_map
        )
        state.save_positions(ctx.run_id, key, positions)
    except Exception as exc:  # noqa: BLE001  # non-fatal position locator boundary; record must still save
        state.delete_positions(ctx.run_id, key)
        if ctx.tracer is not None:
            ctx.tracer.log(
                run_id=ctx.run_id,
                file_hash=fe.file_hash,
                sds_pages=sds_pages,
                step="positions",
                outcome="positions_missing",
                error_class=type(exc).__name__,
            )


def _trace_exact_repeat(ctx: RunContext, fe: FileEntry) -> None:
    ctx.emit(f"file {fe.listed_num}/{ctx.total_listed}{fe.sds_tag} | step=exact_repeat | no model call")
    if ctx.tracer is not None:
        ctx.tracer.log_decision(
            run_id=ctx.run_id, file_id=fe.state_key, agent="code", step=0, tool="exact_repeat",
            result_summary="earlier rows taken without a model call",
            reason="same bytes, instructions and lessons", event_type="verdict",
        )


def _keep_reused(
    ctx: RunContext,
    fe: FileEntry,
    records: list[f.SdsRecord],
    model_events: list[dict[str, Any]],
    sds_pages: str | None,
    from_earlier_run: bool = False,
) -> None:
    """Record every row taken from the earlier file, each saved as if this run of the file had made it.

    from_earlier_run: the rows come from an earlier run, so this run places the values itself.
    """
    state = ctx.state
    for index, record in enumerate(records):
        events = model_events if index == 0 else []  # the one run is counted once
        pages = f":p{record.page_from}-{record.page_to}" if index else ""
        record_dict = record.to_dict()
        if state is not None:
            positions = state.get_positions(ctx.run_id, f"{fe.file_hash}{pages}")
            if from_earlier_run:
                _save_positions(ctx, fe, f"{fe.state_key}{pages}", record, None, sds_pages)
            elif positions is not None:  # the same bytes: the values stand in the same places
                state.save_positions(ctx.run_id, f"{fe.state_key}{pages}", positions)
            state.save_result(
                run_id=ctx.run_id, file_hash=f"{fe.state_key}{pages}", file_name=fe.path.name,
                model_name=ctx.model.model_name, prompt_version=ctx.prompt_version, context_size=ctx.context_size,
                code_ref_hash=ctx.code_ref_hash, status=str(record.status), record_dict=record_dict,
            )
        log_file_trace(ctx, fe, sds_pages, record, events)
        ctx.emit(f"file {fe.listed_num}/{ctx.total_listed}{fe.sds_tag} | step=record | outcome={record.status}")
        ctx.file_outcomes.append(build_file_outcome(fe, record, events))
        ctx.results.append(record_dict)
    reset_failures(ctx)
    fe.entry["_reused_rows"] = True  # the other SDS and kit parts are already among the rows


def _extract_unit(
    ctx: RunContext, fe: FileEntry, hooks: CallHooks, entries: list[dict[str, Any]], pf_idx: int
) -> bool:
    """Read and extract one unit and record its outcome; return True to stop the run loop."""
    pdf_result, read_ok, sds_pages = _read_file(ctx, fe)
    hooks.sds_pages = sds_pages
    earlier = earlier_records(ctx, fe.entry)
    # A file a person asked to run again is read by the agent.
    if ctx.listed_number is None:
        same = earlier if earlier is not None else earlier_run_records(ctx, fe.entry)
        repeated = same.exact_repeat(fe.path.name, ctx.read_with) if same is not None else None
        if repeated is not None:
            _trace_exact_repeat(ctx, fe)
            _keep_reused(ctx, fe, repeated, [], sds_pages, bool(same.run_id))
            return False
    record, model_events, phys_map = _call_extractor(ctx, fe, hooks, entries, pf_idx, pdf_result, earlier)
    if record is None:
        return True
    if earlier is not None and earlier.reused is not None:
        _keep_reused(ctx, fe, earlier.reused, model_events, sds_pages)
        return False

    # The paid record of a file the spending limit ended is kept and saved; no further file is sent.
    if any(o.get("check") == "budget_stop_check" for o in record.review_origins):
        ctx.budget_stopped = True
        ctx.early_stop_reason = "Spending limit reached"
    log_file_trace(ctx, fe, sds_pages, record, model_events)
    ctx.emit(f"file {fe.listed_num}/{ctx.total_listed}{fe.sds_tag} | step=record | outcome={record.status}")
    _track_failures(ctx, record, model_events, read_ok)

    mark_read_with(record, ctx.read_with)
    record_dict = record.to_dict()
    if record.status == "Not Done":
        ctx.stopped_early = True
        ctx.user_stopped = True
        ctx.user_stop_code = ctx.stop_reason() or "stop_file"
        ctx.early_stop_reason = stop_text(ctx.user_stop_code, during=True)
        ctx.file_outcomes.append(
            {
                "file_number": fe.listed_num,
                "status": "Not Done",
                "stopped_step": "stop_requested",
                "reason": ctx.early_stop_reason,
            }
        )
        ctx.results.append(record_dict)
        return False
    _save_finished_record(ctx, fe, record, record_dict, phys_map, sds_pages)
    ctx.file_outcomes.append(build_file_outcome(fe, record, model_events))
    ctx.results.append(record_dict)
    return False


def _record_file_error(ctx: RunContext, fe: FileEntry, hooks: CallHooks, exc: Exception) -> None:
    """A file raised an error: record a Failed row, trace it and count it toward the early stop."""
    hooks.stop_wait()
    err_name = type(exc).__name__
    tb_frames = traceback.extract_tb(exc.__traceback__) if exc.__traceback__ is not None else []
    last_fr = tb_frames[-1] if tb_frames else None
    err_module = Path(last_fr.filename).name if last_fr is not None else None
    err_func = str(last_fr.name) if last_fr is not None else None
    err_line = int(last_fr.lineno) if last_fr is not None else None
    if ctx.tracer is not None:
        ctx.tracer.log(
            run_id=ctx.run_id,
            file_hash=fe.file_hash,
            step="file_error",
            model=ctx.model.model_name,
            outcome="Failed",
            error=err_name,
            error_class=err_name,
            error_module=err_module,
            error_function=err_func,
            error_line=err_line,
        )
    ctx.emit(f"file {fe.listed_num}/{ctx.total_listed} | step=file_error | outcome=Failed ({err_name})")
    failed = mark_terminal(
        f.SdsRecord(
            file_name=fe.path.name,
            page_from=0,
            page_to=0,
            status="Failed",
            doubts=[f"Processing error: {err_name}"],
        )
    )
    failed_dict = failed.to_dict()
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
    register_failure(ctx, ("extract", err_name))
    ctx.file_outcomes.append(
        build_error_outcome(
            fe,
            ctx.last_model_events,
            err_name=err_name,
            err_module=err_module,
            err_func=err_func,
            err_line=err_line,
        )
    )
    ctx.results.append(failed_dict)


def extract_file(ctx: RunContext, fe: FileEntry, entries: list[dict[str, Any]], pf_idx: int) -> bool:
    """Extract one unit; any error becomes a Failed row. Return True when the run loop must stop."""
    hooks = CallHooks(ctx, fe)
    try:
        return _extract_unit(ctx, fe, hooks, entries, pf_idx)
    except BudgetExceededError:
        raise
    except Exception as exc:  # noqa: BLE001  # per-file runner boundary; error recorded in trace and Failed status
        _record_file_error(ctx, fe, hooks, exc)
        return False
