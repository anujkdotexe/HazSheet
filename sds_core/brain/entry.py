"""From a read PDF to one record: the files no agent can work on, then the lead agent."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ..extract import fields as f
from ..extract.terminal import mark_terminal, terminal_origins
from ..memory import select_lessons_for_pages
from ..read.table_rows import PageText
from ..reference import load_max_pages_per_file
from ..runtime.model import ModelClient
from ..runtime.trace import TraceWriter
from .limits import finish
from .reuse import EarlierRecords
from .run import extract_with_brain
from .tools import can_see


def extract_page_inputs(pdf_result: dict[str, Any]) -> dict[str, Any]:
    """Derive text_pages, unreadable_pages, box_pages, unresolved_box_pages, and page_texts from read_pdf."""
    pages = pdf_result.get("pages", [])
    page_count = int(pdf_result.get("page_count", len(pages)))
    text_pages = [p for p in pages if p.get("type") == "text"]
    unreadable_pages = [int(p["page"]) for p in pages if p.get("type") in ("scan", "doubtful")]
    box_pages = [int(p["page"]) for p in pages if p.get("box_text_used")]
    unresolved_box_pages = [int(p["page"]) for p in pages if p.get("box_unresolved")]
    page_texts: dict[int, str] = {
        int(p["page"]): PageText(
            str(p.get("text", "")),
            str(p.get("table_rows") or ""),
            tuple(p.get("column_conflicts") or ()),
            int(p.get("rotation") or 0),
            bool(p.get("image_text_unchecked")),
            str(p.get("layout_text") or ""),
            str(p.get("hidden_text") or ""),
        )
        for p in pages
    }
    scanned_pages = [int(p["page"]) for p in pages if p.get("needs_image_read")]
    return {
        "pages": pages,
        "page_count": page_count,
        "text_pages": text_pages,
        "unreadable_pages": unreadable_pages,
        "box_pages": box_pages,
        "unresolved_box_pages": unresolved_box_pages,
        "page_texts": page_texts,
        "scanned_pages": scanned_pages,
    }


def _zero_step_event(step: str, model_name: str, outcome: str, **more: Any) -> dict[str, Any]:
    return {
        "step": step, "model": model_name, "input_tokens": 0, "output_tokens": 0, "elapsed_seconds": 0.0,
        "outcome": outcome, **more,
    }


def _not_readable(pdf_result: dict[str, Any], file_name: str) -> f.SdsRecord | None:
    """The record of a file over the page limit or one that could not be read, else None."""
    max_pages = load_max_pages_per_file()
    page_count = int(pdf_result.get("page_count") or len(pdf_result.get("pages") or []))
    if pdf_result.get("error_type") == "page_limit_exceeded" or page_count > max_pages:
        limit = int(pdf_result.get("page_limit") or max_pages)
        reason = f"File has {page_count} pages, exceeding the {limit}-page limit"
        record = f.SdsRecord(file_name=file_name, page_from=0, page_to=0, status=None)
        finish(record, [{"reason": reason, "check": "page_limit_exceeded", "field": "Document", "page": None,
                         "mandatory": True}])
        return record
    if not pdf_result.get("ok"):
        error_type = pdf_result.get("error_type", "read_error")
        message = pdf_result.get("error", "PDF read failed")
        return mark_terminal(f.SdsRecord(
            file_name=file_name, page_from=0, page_to=0, status="Failed",
            doubts=[f"PDF read error ({error_type}): {message}"],
        ))
    return None


def extract_sds(
    pdf_result: dict[str, Any],
    model: ModelClient,
    today: date | None = None,
    on_call_start: Callable[..., None] | None = None,
    on_call_end: Callable[..., None] | None = None,
    on_rate_limit_wait: Callable[[int, float, int, int], None] | None = None,
    pdf_path: str | Path | None = None,
    trace_writer: TraceWriter | None = None,
    run_id: str | None = None,
    file_hash: str | None = None,
    stop_requested: Callable[[], bool] | None = None,
    events_out: list[dict[str, Any]] | None = None,
    physical_page_map: dict[int, int] | None = None,
    kit_part: bool = False,
    one_of_several: bool = False,
    matches: list[str] | None = None,
    use_memory: bool = False,
    active_memory_lessons: list[dict[str, Any]] | None = None,
    earlier: EarlierRecords | None = None,
) -> tuple[f.SdsRecord, list[dict[str, Any]]]:
    """Extract one SdsRecord from a read_pdf result, returning (record, step_events)."""
    run_date = today or datetime.now(UTC).date()
    file_name = str(pdf_result.get("file_name", "unknown.pdf"))
    events: list[dict[str, Any]] = events_out if events_out is not None else []
    early = _not_readable(pdf_result, file_name)
    if early is not None:
        return early, events
    page_info = extract_page_inputs(pdf_result)
    box_pages, unresolved = page_info["box_pages"], page_info["unresolved_box_pages"]
    if box_pages or unresolved:
        events.append(_zero_step_event(
            "annotations_read", model.model_name, "unresolved" if unresolved else "ok",
            box_pages=box_pages, unresolved_box_pages=unresolved,
        ))
    # A scan with no text is the agent's to look at. Only a model that cannot see images has nothing to work from.
    if not page_info["text_pages"] and not (page_info["page_count"] and can_see(model)):
        message = f"No readable text pages (unreadable pages: {page_info['unreadable_pages']})"
        count = page_info["page_count"]
        record = f.SdsRecord(file_name=file_name, page_from=1 if count >= 1 else 0, page_to=count)
        finish(record, terminal_origins([message]))
        return record, events
    lessons: list[dict[str, Any]] = []
    if use_memory:
        lessons = select_lessons_for_pages(active_memory_lessons or [], page_info["text_pages"])
        events.append(_zero_step_event(
            "case_memory", model.model_name, "selected" if lessons else "none",
            lesson_ids=[f"{item['id']} v{item['version']}" for item in lessons],
        ))
    return extract_with_brain(
        page_info, model, file_name=file_name, run_date=run_date, events=events, pdf_path=pdf_path,
        physical_page_map=physical_page_map, kit_part=kit_part,
        one_of_several=one_of_several, matches=matches, lessons=lessons or None, trace_writer=trace_writer, run_id=run_id or "run",
        file_id=file_hash or file_name, on_call_start=on_call_start, on_call_end=on_call_end,
        on_rate_limit_wait=on_rate_limit_wait, stop_requested=stop_requested, earlier=earlier,
    )
