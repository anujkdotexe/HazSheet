"""Entry point of the agent: one SDS in, one output record out."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from agent_core.journal import Journal
from agent_core.loop import Session, run_agent

from ..extract import fields as f
from ..memory.lessons import format_lessons_guidance_block
from ..runtime.model import (
    HostedHttpError,
    ModelClient,
    ModelTimeoutError,
    RateLimitTooLargeError,
)
from ..runtime.spend.budget import BudgetExceededError
from ..runtime.trace import TraceWriter
from .agents import LeadDesk
from .limits import finish
from .pages import Pages
from .reuse import TOOL as REUSE_TOOL
from .reuse import EarlierRecords
from .transport import ProjectTransport

_LESSON_NOTE = (
    "Each line above is a lesson about a situation a person settled on an earlier file. Decide yourself whether it "
    "applies to this one. It says what to check, never the answer: quote this file for every value."
)


def _lesson_block(lessons: list[dict[str, Any]] | None) -> str:
    block = format_lessons_guidance_block(lessons)
    return f"{block}\n{_LESSON_NOTE}" if block else ""


def _held(
    check: str, reason: str, *, record: f.SdsRecord | None = None, file_name: str = "", pages: int = 1,
    status: str | None = None,
) -> f.SdsRecord:
    """A record that cannot be Ready because the agent's work did not end normally."""
    record = record or f.SdsRecord(file_name=file_name, page_from=1, page_to=pages)
    record.status = status
    finish(record, [{"reason": reason, "check": check, "field": "Document", "page": None, "mandatory": True}])
    return record


def extract_with_brain(
    page_info: dict[str, Any],
    model: ModelClient,
    *,
    file_name: str,
    run_date: date,
    events: list[dict[str, Any]],
    pdf_path: str | Path | None = None,
    physical_page_map: dict[int, int] | None = None,
    kit_part: bool = False,
    one_of_several: bool = False,
    matches: list[str] | None = None,
    lessons: list[dict[str, Any]] | None = None,
    trace_writer: TraceWriter | None = None,
    run_id: str = "run",
    file_id: str = "",
    on_call_start: Callable[..., None] | None = None,
    on_call_end: Callable[..., None] | None = None,
    on_rate_limit_wait: Callable[[int, float, int, int], None] | None = None,
    stop_requested: Callable[[], bool] | None = None,
    earlier: EarlierRecords | None = None,
) -> tuple[f.SdsRecord, list[dict[str, Any]]]:
    """Let the lead agent work on one SDS and return its record with the step events.

    With a trace, the replies are saved beside it until the work ends: the same run_id and file_id continue a file
    that was stopped or failed part way without paying for its finished steps again.
    """
    pages = Pages(
        page_info["page_texts"], unreadable=page_info["unreadable_pages"], scanned=page_info["scanned_pages"],
        boxed=page_info["unresolved_box_pages"], pdf_path=pdf_path, physical_page_map=physical_page_map,
    )
    session = Session(
        model=model, transport=ProjectTransport(), run_id=run_id, file_id=file_id or file_name, events=events, trace=trace_writer,
        on_call_start=on_call_start, on_call_end=on_call_end,
        on_rate_limit_wait=on_rate_limit_wait, stop_requested=stop_requested,
    )
    if trace_writer is not None:
        session.journal = Journal.beside(trace_writer.trace_path, run_id, session.file_id, run_date, "sds_document_")
    journal = session.journal
    desk = LeadDesk(
        session, pages, tag=journal.tag if journal else f"sds_document_{secrets.token_hex(8)}", file_name=file_name,
        run_date=run_date, kit_part=kit_part, one_of_several=one_of_several,
        matches=matches, lessons=_lesson_block(lessons),
        prompt_date=journal.run_date if journal else None, earlier=earlier,
    )
    if journal is not None and journal.replies and trace_writer is not None:
        trace_writer.log_session_event(
            event_type="step_reused", run_id=run_id, file_id=session.file_id, step="brain_session",
            outcome="resumed",
        )
    place = {"file_name": file_name, "pages": pages.count}

    def _draft() -> f.SdsRecord | None:
        return desk.judge(desk.checked_drafts[-1]).record if desk.checked_drafts else None

    try:
        outcome = run_agent(session, desk.agent(), desk.task())
    except BudgetExceededError:
        draft = _draft()
        if draft is None:
            raise  # nothing paid for is usable yet
        return _held("budget_stop_check", "The spending limit ended the work", record=draft), events
    except RateLimitTooLargeError as exc:
        return _held("extraction_stopped_check", str(exc), record=_draft(), **place), events
    except (HostedHttpError, ModelTimeoutError) as exc:
        return _held("extraction_stopped_check", str(exc), status="Failed", **place), events
    if journal is not None and outcome.status != "stopped":
        journal.remove()
    events.append(
        {"step": "loop_summary", "steps_used": outcome.steps, "tool_calls_by_tool": outcome.tool_calls,
         "stop_reason": outcome.reason}
    )
    if outcome.status == "stopped":
        return _held("extraction_stopped_check", "Stopped mid-loop (stop_requested)", status="Not Done", **place), events
    if outcome.final is None:
        # The last draft keeps what was found for the reviewer; it can never be Ready.
        reason = f"The agent did not finish: {outcome.reason}"
        return _held("extraction_stopped_check", reason, record=_draft(), **place), events
    if earlier is not None and outcome.final["tool"] == REUSE_TOOL:
        record = earlier.take(outcome.final, file_name)[0]
    else:
        record = desk.judge(outcome.final["record"]).record
        if desk.kit_parts:
            record.conversion_events.append({"rule": "agent_split_kit", "ranges": [list(s) for s in desk.kit_parts]})
    if session.trace is not None:
        session.trace.log_decision(
            run_id=run_id, file_id=session.file_id, agent="brain", step=outcome.steps, tool="verdict",
            result_summary=f"{record.status}: {', '.join(sorted({o['check'] for o in record.review_origins})) or 'clear'}",
            reason="code applied the hard limits to the submitted record", event_type="verdict",
        )
    return record, events
