"""Trace rows written for one file after extraction: what was noticed, the record and its review reasons."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from ...extract import fields as f
from ..trace import TraceWriter
from .calls import FileEntry
from .context import RunContext


def _log_annotations_read(
    ctx: RunContext, tracer: TraceWriter, fe: FileEntry, sds_pages: str | None, evt: dict[str, Any]
) -> None:
    tracer.log(
        run_id=ctx.run_id,
        file_hash=fe.file_hash,
        sds_pages=sds_pages,
        step="annotations_read",
        arguments_summary=json.dumps(
            {
                "box_pages": evt.get("box_pages", []),
                "unresolved_box_pages": evt.get("unresolved_box_pages", []),
            }
        ),
        model=ctx.model.model_name,
        outcome=str(evt.get("outcome", "")),
    )


def _log_case_memory(
    ctx: RunContext, tracer: TraceWriter, fe: FileEntry, sds_pages: str | None, evt: dict[str, Any]
) -> None:
    lesson_ids = list(evt.get("lesson_ids") or [])
    tracer.log(
        run_id=ctx.run_id,
        file_hash=fe.file_hash,
        sds_pages=sds_pages,
        step="case_memory",
        arguments_summary=json.dumps({"lesson_ids": lesson_ids}),
        lesson_ids=lesson_ids,
        model=ctx.model.model_name,
        outcome=str(evt.get("outcome", "")),
    )


_EVENT_LOGGERS: dict[str, Callable[[RunContext, TraceWriter, FileEntry, str | None, dict[str, Any]], None]] = {
    "annotations_read": _log_annotations_read,
    "case_memory": _log_case_memory,
}


def _log_record_rows(
    ctx: RunContext, tracer: TraceWriter, fe: FileEntry, sds_pages: str | None, record: f.SdsRecord
) -> None:
    """Rows for the finished record, its value conversions and its review reasons."""
    tracer.log(
        run_id=ctx.run_id,
        file_hash=fe.file_hash,
        sds_pages=sds_pages,
        step="record",
        model=ctx.model.model_name,
        outcome=str(record.status or ""),
        error=f"{len(record.review_reasons)} review reasons" if record.review_reasons else None,
    )
    for ce in record.conversion_events:
        if ce.get("rule") == "read_with":  # what the row was read with, not a conversion
            continue
        tracer.log(
            run_id=ctx.run_id,
            file_hash=fe.file_hash,
            sds_pages=sds_pages,
            step="value_conversion",
            agent=str(ce.get("who") or "code"),
            tool=str(ce.get("rule") or ""),
            arguments_summary=f"field={ce.get('field')} page={ce.get('page')}",
            model=ctx.model.model_name,
            outcome="converted",
        )
    for item in record.review_origins:
        check_name = str(item.get("check") or "")
        tracer.log(
            run_id=ctx.run_id,
            file_hash=fe.file_hash,
            sds_pages=sds_pages,
            step="review_reason",
            tool=check_name,
            arguments_summary=f"field={item.get('field')} page={item.get('page')}",
            model=ctx.model.model_name,
            outcome=str(record.status or ""),
            error=f"check:{check_name}",
        )


def log_file_trace(
    ctx: RunContext,
    fe: FileEntry,
    sds_pages: str | None,
    record: f.SdsRecord,
    model_events: list[dict[str, Any]],
) -> None:
    """Write the post-extraction trace rows for one file (does nothing without a trace)."""
    tracer = ctx.tracer
    if tracer is None:
        return
    for evt in model_events:
        logger = _EVENT_LOGGERS.get(str(evt.get("step")))
        if logger is not None:
            logger(ctx, tracer, fe, sds_pages, evt)
    _log_record_rows(ctx, tracer, fe, sds_pages, record)
