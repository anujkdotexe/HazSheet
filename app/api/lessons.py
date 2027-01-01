"""Propose a lesson from a review decision made in the app (backend only)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import status

from sds_core.brain.entry import extract_page_inputs
from sds_core.memory import LessonStoreError, lesson_store_in
from sds_core.memory.reflect import LessonRefused, propose_lesson, protected_model
from sds_core.memory.run_folder import agent_steps, events_of
from sds_core.read.page_range import PageRange, slice_pdf_result
from sds_core.read.pdf_reader import read_pdf
from sds_core.runtime.spend.budget import BudgetExceededError, validate_budget_usd
from sds_core.runtime.spend.monthly_ledger import MonthlyLedgerError
from sds_core.runtime.store.state import StateStore
from sds_core.runtime.trace import TraceWriter, read_trace_events

from .review import ReviewValidationError, validate_safe_id
from .runs import RunManager, RunValidationError

_logger = logging.getLogger(__name__)

_DECIDED = ("Approved", "Exported", "Not an SDS", "Sent back")


def _decision(row: dict[str, Any], events: list[dict[str, Any]], by: str) -> dict[str, Any]:
    """What the person did, from the record's lifecycle and its edits that were not undone."""
    if row["lifecycle"] not in _DECIDED:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST, "Approve, send back or settle the record before proposing a lesson."
        )
    changes = [
        {"field": e["field_name"], "from": e["old_value"], "to": e["new_value"]}
        for e in events if e["event_type"] == "edit" and not e["undone"]
    ]
    if row["lifecycle"] == "Sent back":
        kind = "sent_back"
    else:
        kind = "corrected" if changes or row["lifecycle"] == "Not an SDS" else "accepted"
    note = row["last_note"]
    if row["lifecycle"] == "Not an SDS":
        note = f"Marked as not an SDS. {note or ''}".strip()
    return {"decision": kind, "changes": changes, "note": note, "by": by}


def _read_unit_page_texts(
    *, run_dir: Path, rel_input_path: str | None, sha256: str | None, page_from: int, page_to: int
) -> dict[int, Any] | None:
    """The text of one record's pages, numbered from 1, read again from the run's copy of the file."""
    if not rel_input_path:
        return None
    pdf_path = run_dir / rel_input_path
    if not pdf_path.is_file():
        return None
    state_db = run_dir / "state.sqlite"
    try:
        if state_db.is_file() and sha256:
            with StateStore(state_db) as st:
                res = read_pdf(pdf_path)
        else:
            res = read_pdf(pdf_path)
    except Exception:
        _logger.exception("Failed to read a PDF for a lesson proposal: %s", pdf_path)
        return None
    if page_from >= 1 and page_to >= page_from:
        res, _ = slice_pdf_result(res, PageRange(page_from, page_to))
    return extract_page_inputs(res).get("page_texts") or None


def propose_from_record(
    manager: RunManager, *, record_id: str, user_id: str, confirm: bool, budget_usd: float | None, no_cap: bool
) -> dict[str, Any]:
    """One paid call on the caller's own reviewed record; the lesson is stored as proposed."""
    row = manager.store.get_review_record(record_id, user_id) if validate_safe_id(record_id) else None
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if not confirm:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            "Explicit confirmation (confirm=true) is required before sending file text to a hosted model.",
        )
    decision = _decision(row, manager.store.list_review_events(record_id, user_id), user_id)
    data_dir = manager.settings.data_dir
    run_dir = data_dir / "runs" / row["run_id"]
    trace_path = run_dir / "trace.jsonl"
    key = str(row["unit_key"]).split(":dup:")[0]
    steps = agent_steps(events_of(read_trace_events(trace_path), key))
    run_file = manager.store.get_run_file(row["run_id"], row["file_id"], user_id) if row["file_id"] else None
    page_texts = _read_unit_page_texts(
        run_dir=run_dir, rel_input_path=run_file["rel_input_path"] if run_file else None,
        sha256=run_file["sha256"] if run_file else None, page_from=row["page_from"], page_to=row["page_to"],
    )
    try:
        model = manager.model_for_one_call(validate_budget_usd(budget_usd), no_cap=no_cap)
        budget = budget_usd if budget_usd is not None else manager.run_preferences().get("default_run_budget_usd")
        return propose_lesson(
            protected_model(model, run_dir / "lesson_spend", budget),
            record=json.loads(row["original_record_json"]), events=steps, decision=decision, file_key=key,
            page_texts=page_texts, corrected_record=json.loads(row["current_record_json"]),
            store_path=lesson_store_in(data_dir), trace=TraceWriter(trace_path),
        )
    except RunValidationError as exc:
        raise ReviewValidationError(exc.status_code, exc.detail) from exc
    except LessonRefused as exc:
        raise ReviewValidationError(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except BudgetExceededError as exc:
        raise ReviewValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc
    except (ValueError, TypeError) as exc:
        if isinstance(exc, LessonStoreError):
            raise ReviewValidationError(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc)) from exc
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except MonthlyLedgerError as exc:
        raise ReviewValidationError(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc)) from exc
