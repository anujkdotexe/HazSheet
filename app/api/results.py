"""Compact server-side filtering, sorting, and paging for run Results."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Any

from sds_core.extract import fields as f
from sds_core.extract.check_registry import list_check_metadata

from .review import (
    VALID_LIFECYCLES,
    ReviewValidationError,
    sync_run_review_records,
    validate_safe_id,
)
from .store import AppStore

_SORT_FIELDS: frozenset[str] = frozenset(
    {
        "seq",
        "file_name",
        "page_from",
        "system_status",
        "lifecycle",
        "reason_count",
        "doc_type",
        "title",
        "manufacturer",
        "supplier",
        "jurisdiction",
        "language",
        "case_type",
        "edited",
    }
)
_ORDER_VALUES: frozenset[str] = frozenset({"asc", "desc"})
_GROUP_BY_VALUES: frozenset[str] = frozenset({"reason"})
NO_FLAGGED_REASONS_LABEL = "No flagged reasons"


def _check_metadata_map() -> dict[str, dict[str, Any]]:
    return {str(item["check"]): item for item in list_check_metadata()}


def _check_order_map() -> dict[str, int]:
    return {str(item["check"]): idx for idx, item in enumerate(list_check_metadata())}


def _group_key(item: dict[str, Any]) -> tuple[str, str, bool]:
    check_name = str(item.get("primary_reason_check") or "")
    reason_label = str(item.get("primary_reason") or NO_FLAGGED_REASONS_LABEL)
    mandatory = bool(item.get("primary_reason_mandatory"))
    return (check_name, reason_label, mandatory)


def _group_sort_key(item: dict[str, Any], check_order: dict[str, int]) -> tuple[int, int, str]:
    check_name, reason_label, _ = _group_key(item)
    if reason_label == NO_FLAGGED_REASONS_LABEL and not check_name:
        return (1, len(check_order), "")
    if check_name in check_order:
        return (0, check_order[check_name], reason_label.lower())
    return (0, len(check_order), reason_label.lower())


def primary_reason_for_checks(
    checks: Any,
    *,
    check_meta: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str, bool]:
    """Return (check_name, reason_label, mandatory) for the first active check."""
    if not isinstance(checks, list):
        return ("", NO_FLAGGED_REASONS_LABEL, False)
    meta_map = check_meta if check_meta is not None else _check_metadata_map()
    for ch in checks:
        if not isinstance(ch, dict) or ch.get("cleared"):
            continue
        check_name = str(ch.get("check") or "").strip()
        meta_item = meta_map.get(check_name)
        if meta_item is not None:
            return (check_name, str(meta_item["label"]), bool(meta_item["mandatory"]))
        reason_text = str(ch.get("reason") or check_name or NO_FLAGGED_REASONS_LABEL).strip()
        return (check_name, reason_text or NO_FLAGGED_REASONS_LABEL, False)
    return ("", NO_FLAGGED_REASONS_LABEL, False)


def sort_and_group_by_reason(
    items: list[dict[str, Any]],
    *,
    check_order: dict[str, int] | None = None,
    offset: int = 0,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Order items by primary reason list order before paging, then group the page slice."""
    order_map = check_order if check_order is not None else _check_order_map()
    ordered = sorted(items, key=lambda item: _group_sort_key(item, order_map))

    total_counts: dict[tuple[str, str, bool], int] = {}
    first_idx: dict[tuple[str, str, bool], int] = {}
    last_idx: dict[tuple[str, str, bool], int] = {}
    for idx, item in enumerate(ordered):
        key = _group_key(item)
        total_counts[key] = total_counts.get(key, 0) + 1
        if key not in first_idx:
            first_idx[key] = idx
        last_idx[key] = idx

    page_items = ordered[offset : offset + limit] if limit is not None else ordered
    page_end = offset + len(page_items)

    buckets: dict[tuple[str, str, bool], list[dict[str, Any]]] = {}
    for item in page_items:
        buckets.setdefault(_group_key(item), []).append(item)

    groups = [
        {
            "reason_check": check_name,
            "reason": reason_label,
            "mandatory": mandatory,
            "count": total_counts[(check_name, reason_label, mandatory)],
            "continues_from_previous": first_idx[(check_name, reason_label, mandatory)] < offset,
            "continues_on_next": last_idx[(check_name, reason_label, mandatory)] >= page_end,
            "records": records,
        }
        for (check_name, reason_label, mandatory), records in buckets.items()
    ]
    return page_items, groups


def _clean_display_name(name: str) -> str:
    return "".join(ch for ch in name if unicodedata.category(ch) not in ("Cf", "Cc"))


def _first_text(value: Any) -> str:
    if isinstance(value, dict):
        return _first_text(value.get("value"))
    if isinstance(value, list):
        parts = [_first_text(item) for item in value]
        return ", ".join(p for p in parts if p)
    if value is None:
        return ""
    return str(value)


def query_run_results(
    store: AppStore,
    *,
    data_dir: Path,
    run_id: str,
    user_id: str,
    status_filter: str | None = None,
    lifecycle_filter: str | None = None,
    reason_filter: str | None = None,
    case_type_filter: str | None = None,
    search: str | None = None,
    sort_by: str = "seq",
    order: str = "asc",
    group_by: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """Return filtered, sorted, paged compact result rows plus whole-run counts."""
    if not validate_safe_id(run_id):
        raise ReviewValidationError(404, "Run not found")
    run = store.get_run(run_id, user_id)
    if run is None:
        raise ReviewValidationError(404, "Run not found")

    if sort_by not in _SORT_FIELDS:
        raise ReviewValidationError(422, f"Unknown sort column: {sort_by}")
    if order not in _ORDER_VALUES:
        raise ReviewValidationError(422, f"Unknown sort order: {order}")
    if group_by is not None and group_by != "" and group_by not in _GROUP_BY_VALUES:
        raise ReviewValidationError(422, f"Unknown group_by: {group_by}")
    if status_filter is not None and status_filter != "" and status_filter not in f.STATUSES:
        raise ReviewValidationError(422, f"Unknown status filter: {status_filter}")
    if lifecycle_filter is not None and lifecycle_filter != "" and lifecycle_filter not in VALID_LIFECYCLES:
        raise ReviewValidationError(422, f"Unknown lifecycle filter: {lifecycle_filter}")
    known_checks_map = _check_metadata_map()
    known_checks = set(known_checks_map.keys())
    if reason_filter is not None and reason_filter != "" and reason_filter not in known_checks:
        raise ReviewValidationError(422, f"Unknown reason filter: {reason_filter}")
    if limit < 1 or limit > 200:
        raise ReviewValidationError(422, "limit must be between 1 and 200")
    if offset < 0:
        raise ReviewValidationError(422, "offset must be >= 0")

    run_dir = data_dir / "runs" / run_id
    records = sync_run_review_records(store, run=run, run_dir=run_dir)

    with store._lock:
        edited_rows = store._conn.execute(
            """
            SELECT DISTINCT record_id
            FROM review_events
            WHERE run_id = ? AND user_id = ? AND event_type = 'edit' AND undone = 0
            """,
            (run_id, user_id),
        ).fetchall()
    edited_ids = {str(r[0]) for r in edited_rows}

    status_counts: dict[str, int] = {st: 0 for st in f.STATUSES}
    lifecycle_counts: dict[str, int] = {lc: 0 for lc in VALID_LIFECYCLES}

    compact_all: list[dict[str, Any]] = []
    for idx, rec in enumerate(records):
        sys_st = str(rec.get("system_status") or "")
        lc = str(rec.get("lifecycle") or "")
        if sys_st in status_counts:
            status_counts[sys_st] += 1
        if lc in lifecycle_counts:
            lifecycle_counts[lc] += 1

        cur = rec.get("current_record") if isinstance(rec.get("current_record"), dict) else {}
        raw_checks = rec.get("flagged_checks") if isinstance(rec.get("flagged_checks"), list) else []
        checks = [ch for ch in raw_checks if isinstance(ch, dict) and not ch.get("cleared")]
        check_names = {str(ch.get("check") or "") for ch in checks if isinstance(ch, dict)}
        primary_check, primary_label, primary_mandatory = primary_reason_for_checks(
            checks, check_meta=known_checks_map
        )
        rec_id = str(rec.get("record_id") or "")

        compact_all.append(
            {
                "_seq": idx,
                "_checks": check_names,
                "record_id": rec_id,
                "file_id": str(rec.get("file_id") or ""),
                "file_name": _clean_display_name(str(rec.get("file_name") or "")),
                "page_from": int(rec.get("page_from") or 0),
                "page_to": int(rec.get("page_to") or 0),
                "system_status": sys_st,
                "lifecycle": lc,
                "reason_count": len(checks),
                "primary_reason_check": primary_check,
                "primary_reason": primary_label,
                "primary_reason_mandatory": primary_mandatory,
                "doc_type": _first_text(cur.get("doc_type")),
                "title": _first_text(cur.get("title")),
                "manufacturer": _first_text(cur.get("manufacturers")),
                "supplier": _first_text(cur.get("suppliers")),
                "jurisdiction": _first_text(cur.get("jurisdiction")),
                "language": _first_text(cur.get("languages")),
                "case_type": _first_text(cur.get("case_type")),
                "edited": rec_id in edited_ids,
            }
        )

    search_needle = (search or "").strip().lower()
    case_needle = (case_type_filter or "").strip().lower()

    filtered = []
    for row in compact_all:
        if status_filter and row["system_status"] != status_filter:
            continue
        if lifecycle_filter and row["lifecycle"] != lifecycle_filter:
            continue
        if reason_filter and reason_filter not in row["_checks"]:
            continue
        if case_needle and str(row["case_type"]).lower() != case_needle:
            continue
        if search_needle:
            haystack = f"{row['file_name']} {row['title']} {row['manufacturer']} {row['supplier']}".lower()
            if search_needle not in haystack:
                continue
        filtered.append(row)

    reverse = order == "desc"
    if sort_by == "seq":
        filtered.sort(key=lambda r: int(r["_seq"]), reverse=reverse)
    elif sort_by in ("page_from", "reason_count"):
        filtered.sort(key=lambda r: (int(r[sort_by]), int(r["_seq"])), reverse=reverse)
    elif sort_by == "edited":
        filtered.sort(key=lambda r: (1 if r["edited"] else 0, int(r["_seq"])), reverse=reverse)
    else:
        filtered.sort(key=lambda r: (str(r[sort_by]).lower(), int(r["_seq"])), reverse=reverse)

    total = len(filtered)
    if group_by == "reason":
        clean_filtered = [{k: v for k, v in row.items() if not k.startswith("_")} for row in filtered]
        page_rows, groups = sort_and_group_by_reason(clean_filtered, offset=offset, limit=limit)
    else:
        page_rows = [
            {k: v for k, v in row.items() if not k.startswith("_")}
            for row in filtered[offset : offset + limit]
        ]
        groups = None

    backup_key_used: dict[str, Any] | None = None
    summary_path = run_dir / "run_summary.json"
    if summary_path.is_file():
        try:
            raw_bk = json.loads(summary_path.read_text(encoding="utf-8")).get("backup_key_used")
            if isinstance(raw_bk, dict):
                backup_key_used = raw_bk
        except (OSError, ValueError):
            backup_key_used = None

    response: dict[str, Any] = {
        "run_id": run_id,
        "total": total,
        "limit": limit,
        "offset": offset,
        "status_counts": status_counts,
        "lifecycle_counts": lifecycle_counts,
        "backup_key_used": backup_key_used,
        "rows": page_rows,
    }
    if groups is not None:
        response["groups"] = groups
    return response
