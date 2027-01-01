"""The further SDS and the kit parts the agent found in a file: each gets its own run of the agent.

The agent finds the documents. Code only gives each its own run, records that the file holds several, and tells the
run of a document whose text is identical to an earlier one in the same file that it is.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...read.page_range import PageRange
from ...read.text_fingerprint import text_fingerprint
from .context import RunContext
from .rate_stop import close_entries


def _found_ranges(entry: dict[str, Any], records: list[dict[str, Any]], rule: str) -> list[tuple[int, int]]:
    """The page ranges the agent gave for further SDS or for kit parts, counted within the file."""
    seg = entry.get("_seg_obj")
    before = seg.page_from - 1 if seg is not None else 0
    return [
        (first + before, last + before)
        for record in records
        for event in record.get("conversion_events") or []
        if event.get("rule") == rule
        for first, last in event["ranges"]
    ]


def _fingerprint(ctx: RunContext, entry: dict[str, Any], first: int, last: int) -> str | None:
    pages = (ctx.pdf_cache.get(int(entry["file_number"])) or {}).get("pages") or []
    return text_fingerprint([p for p in pages if first <= int(p.get("page") or 0) <= last])


def process_found_documents(
    ctx: RunContext,
    entry: dict[str, Any],
    results_before: int,
    outcomes_before: int,
    process_entry: Callable[[RunContext, list[dict[str, Any]], int], bool],
) -> bool:
    """Run each further SDS or kit part of this file; return True when the run must stop."""
    rows = ctx.results[results_before:]
    parts = _found_ranges(entry, rows, "agent_split_kit")
    ranges = parts or _found_ranges(entry, rows, "agent_found_documents")
    if not ranges:
        return False
    if entry.get("_reused_rows"):  # the earlier file's rows were taken: none is read again
        if parts:
            _record_kit(ctx, entry, results_before, outcomes_before, parts)
        return False
    seen: dict[str, tuple[tuple[int, int], dict[str, Any] | None]] = {}
    if not parts:  # the first row is itself one of the documents
        own = (int(rows[0].get("page_from") or 1), int(rows[0].get("page_to") or 1))
        first_print = _fingerprint(ctx, entry, *own)
        if first_print is not None:
            seen[first_print] = (own, rows[0])
    base_key = entry.get("_state_key") or entry["file_hash"]
    first_number = 1 if parts else 2
    total = len(ranges) + first_number - 1
    stop = False
    for number, span in enumerate(ranges, first_number):
        found = dict(
            entry, _agent_found=True, _kit_part=bool(parts), _seg_obj=PageRange(*span),
            _sds_index=number, _sds_total=total, _is_split=True, _state_key=f"{base_key}:p{span[0]}-{span[1]}",
        )
        if stop:  # the rest of the file is closed as not done, so every document still has its row
            close_entries(ctx, [found], reuse_first=True)
            continue
        printed = _fingerprint(ctx, entry, *span)
        if printed is not None and printed in seen:
            found["_same_text_as"] = seen[printed]
        added_from = len(ctx.results)
        stop = process_entry(ctx, [found], 0)
        if printed is not None and printed not in seen:
            seen[printed] = (span, ctx.results[added_from] if len(ctx.results) > added_from else None)
    if parts:
        _record_kit(ctx, entry, results_before, outcomes_before, parts)
    return stop


def _record_kit(
    ctx: RunContext, entry: dict[str, Any], results_before: int, outcomes_before: int, parts: list[tuple[int, int]]
) -> None:
    """Tie the agent's kit record and its parts together and list the kit after them. No value is changed."""
    kit, *components = ctx.results[results_before:]
    # A later listing of the same content gets an id of its own, so each listed name's rows stay together.
    kit_id = f"KIT-{str(entry['file_hash'])[:8]}"
    if entry.get("same_content_as") is not None:
        kit_id += f"-{entry['file_number']}"
    in_parts = {page for first, last in parts for page in range(first, last + 1)}
    cover = [p for p in range(int(kit.get("page_from") or 1), int(kit.get("page_to") or 0) + 1) if p not in in_parts]
    spans = ", ".join(f"{a}-{b}" for a, b in parts)
    cover_note = f"; kit cover page(s) {cover} attached" if cover else "; no cover page"
    kit.update(
        kit_id=kit_id, kit_role="Kit", kit_cover_pages=cover, boundary_verdict="several",
        boundary_details=f"Kit record; components on pages {spans}{cover_note}",
    )
    for component in components:
        component.update(kit_id=kit_id, kit_role="Component")
    ctx.results[results_before:] = [*components, kit]
    first, *rest = ctx.file_outcomes[outcomes_before:]
    ctx.file_outcomes[outcomes_before:] = [*rest, first]
    ctx.kit_count += 1


def mark_several(rows: list[dict[str, Any]]) -> None:
    """Record on each row of a file that it holds several SDS, when more than one row came of it."""
    rows = [row for row in rows if row.get("kit_role") != "Kit"]
    if len(rows) < 2:
        return
    for number, row in enumerate(rows, 1):
        row["boundary_verdict"] = "several"
        row["boundary_details"] = (
            f"Pages {row.get('page_from')}-{row.get('page_to')} (SDS {number} of {len(rows)})"
        )
