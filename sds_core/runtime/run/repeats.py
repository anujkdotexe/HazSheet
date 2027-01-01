"""Files and pages that repeat earlier ones: code states what matches, the agent judges it.

Preflight compares the listed files (same bytes, same cleaned text, similar text). Each listing still gets its
own run of the agent, told what matches and what was recorded for the earlier file. Code adds a plain note
naming the other file, so the review screen can show the two side by side; it sets no case type and no status.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ...brain.reuse import EarlierRecords
from ..repeats.origins import note_origin
from ..store.corrected import corrected_rows, earlier_run_rows
from .context import RunContext

_RECORD_FACTS = (
    "file_name", "page_from", "page_to", "doc_type", "title", "manufacturers", "suppliers", "languages",
    "jurisdiction", "revision_date", "version_number", "numbers", "sds_identifiers", "status", "review_reasons",
)


def _name_of(entry: dict[str, Any]) -> str:
    return Path(str(entry["path"])).name if entry.get("path") else str(entry.get("name") or "")


def _first_name(ctx: RunContext, entry: dict[str, Any]) -> str | None:
    """The name the same content was listed under first, or None when this entry is not a repeat."""
    first_num = entry.get("same_content_as")
    if first_num is None:
        return None
    for pf_entry in ctx.listed_files or ctx.preflight.get("files", []):
        if pf_entry.get("file_number") == first_num:
            return _name_of(pf_entry)
    return None


def _value_text(value: Any) -> Any:
    """A record value without its evidence, which belongs to the other file."""
    if isinstance(value, list):
        return [_value_text(item) for item in value]
    if isinstance(value, dict) and "value" in value:
        return value["value"]
    if isinstance(value, dict):
        return {key: _value_text(item) for key, item in value.items() if key in ("type", "value", "label")}
    return value


def record_facts(record: dict[str, Any]) -> str:
    """The values and status recorded for an earlier row, on one line."""
    shown = {key: _value_text(record.get(key)) for key in _RECORD_FACTS if record.get(key) not in (None, "", [])}
    return json.dumps(shown, ensure_ascii=False, default=str)


def _recorded(ctx: RunContext, file_number: int | None, file_hash: str) -> str:
    """What this run already recorded for the earlier file; empty when it has no row yet."""
    rows = [
        record for record in ctx.results
        if (file_number is not None and record.get("file_number") == file_number)
        or (file_hash and record.get("file_hash") == file_hash)
    ]
    return "".join(f"\nRecorded for it: {record_facts(record)}" for record in rows)


_UNFINISHED = ("extraction_stopped_check", "budget_stop_check")  # the agent never gave these rows as its record


def _pages(row: dict[str, Any]) -> tuple[int, int]:
    return int(row.get("page_from") or 0), int(row.get("page_to") or 0)


def earlier_records(ctx: RunContext, entry: dict[str, Any]) -> EarlierRecords | None:
    """The rows of the earlier listing with the same bytes, or None when there is no finished record to offer."""
    first_num = entry.get("same_content_as")
    name = _first_name(ctx, entry)
    if name is None or entry.get("near_duplicate") or entry.get("_agent_found"):
        return None
    saved = corrected_rows(ctx.run_dir, ctx.run_id, name)
    rows = [row for row in ctx.results if row.get("file_number") == first_num]
    if not rows:  # a re-run of one file holds no other file's rows; the review screen's store does
        rows = [row for row, _ in saved.values()]
    states: list[str | None] = []
    for index, row in enumerate(rows):
        person_row, state = saved.get(_pages(row), (row, None))
        rows[index] = person_row
        states.append(state)
    return _offer(name, rows, states)


def earlier_run_records(ctx: RunContext, entry: dict[str, Any]) -> EarlierRecords | None:
    """This user's finished rows for the same bytes from an earlier run, or None.

    Only for a run that belongs to a user (the app). Not for a file a person asked to run again, nor for a copy
    of an earlier listing of this run, which takes that listing's rows.
    """
    copy = entry.get("same_content_as") is not None and not entry.get("near_duplicate")
    if ctx.user_id is None or ctx.listed_number is not None or copy or entry.get("_agent_found"):
        return None
    found = earlier_run_rows(ctx.run_dir, ctx.run_id, ctx.user_id, str(entry.get("file_hash") or ""))
    if found is None:
        return None
    name, run_id, rows, states = found
    return _offer(name, rows, list(states), run_id)


def _offer(
    name: str, rows: list[dict[str, Any]], states: list[str | None], run_id: str = ""
) -> EarlierRecords | None:
    """The earlier rows when every one of them is a finished record, a kit's own record first."""
    for row, state in zip(rows, states, strict=True):
        unfinished = any(o.get("check") in _UNFINISHED for o in row.get("review_origins") or [])
        if row.get("status") in ("Failed", "Not Done") or _pages(row)[0] < 1:
            return None
        if unfinished and state not in ("Approved", "Exported"):
            return None
    if not rows:
        return None
    # A kit record leads, as when the agent makes one: its parts follow.
    order = sorted(range(len(rows)), key=lambda i: (rows[i].get("kit_role") != "Kit", _pages(rows[i])[0]))
    return EarlierRecords(name, [rows[i] for i in order], [states[i] for i in order], run_id=run_id)


def match_facts(ctx: RunContext, entry: dict[str, Any], earlier: EarlierRecords | None = None) -> list[str]:
    """What matches between this unit and earlier ones, for the agent to judge."""
    facts: list[str] = []
    first_num = entry.get("same_content_as")
    if first_num is not None:
        first = _first_name(ctx, entry) or "an earlier file"
        if entry.get("near_duplicate"):
            fact = f"The cleaned text of this file is the same as that of {first}, listed earlier; its bytes differ."
        else:
            fact = f"The bytes of this file are the same as those of {first}, listed earlier."
        facts.append(fact + (_recorded(ctx, int(first_num), "") if earlier is None else f"\n{earlier.facts()}"))
    elif entry.get("possible_repeat_of_name"):
        fact = (
            f"The text of this file is similar to that of {entry['possible_repeat_of_name']}, listed earlier "
            f"(similarity {entry.get('possible_repeat_similarity')} of 1)."
        )
        facts.append(fact + _recorded(ctx, None, str(entry.get("possible_repeat_of_hash") or "")))
    same = entry.get("_same_text_as")
    if same is not None:
        (first_page, last_page), record = same
        fact = f"The text of these pages is identical to that of pages {first_page}-{last_page} of the same file."
        facts.append(fact + (f"\nRecorded for them: {record_facts(record)}" if record else ""))
    return facts


def note_matches(ctx: RunContext, record: dict[str, Any], entry: dict[str, Any]) -> None:
    """Name the matching file in the row's notes (a fact, not a review reason). Status and case type stay."""
    if entry.get("same_content_as") is not None:
        first = _first_name(ctx, entry)
        near = bool(entry.get("near_duplicate"))
        # The same name listed twice says nothing to a person; other bytes under one name do.
        if first is None or (first.lower() == _name_of(entry).lower() and not near):
            return
        note = f"{'Near-identical to' if near else 'Same file as'} {first}"
    elif entry.get("possible_repeat_of_name"):
        similarity = entry.get("possible_repeat_similarity")
        note = f"Possible duplicate of {entry['possible_repeat_of_name']} (text similarity {similarity})"
    else:
        return
    if note in (record.get("doubts") or []):
        return
    record.setdefault("doubts", []).append(note)
    record.setdefault("doubt_origins", []).append(note_origin(note))
