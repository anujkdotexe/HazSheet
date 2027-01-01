"""Home dashboard summary and cross-run search for user-owned runs and records."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from fastapi import status

from sds_core.extract import fields as f
from sds_core.runtime.spend.budget import read_run_spend_status
from sds_core.runtime.spend.monthly_ledger import (
    MonthlyLedgerError,
    read_monthly_spend_summary,
    resolve_effective_monthly_limit_usd,
)
from sds_core.runtime.store.state import StateStore

from .results import _first_text
from .review import (
    FINISHED_LIFECYCLES,
    VALID_LIFECYCLES,
    ReviewValidationError,
    validate_safe_id,
)
from .store import AppStore

_ALLOWED_SEARCH_SORTS = frozenset({"updated_at", "file_name", "system_status", "lifecycle", "run_id"})
_ALLOWED_SEARCH_ORDERS = frozenset({"asc", "desc"})
_MAX_QUERY_LEN = 200


def _validate_search_query(q: str | None) -> str:
    if q is None:
        return ""
    if len(q) > _MAX_QUERY_LEN or any(ord(ch) < 32 for ch in q):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Invalid search query.")
    return q.strip().lower()


_RUN_STATUS_LABELS: dict[str, str] = {
    "running": "Running",
    "finished": "Finished",
    "stopped": "Stopped",
    "failed": "Failed",
}


def _count_run_done_files(run_dir: Path) -> int:
    state_db = run_dir / "state.sqlite"
    if not state_db.is_file():
        return 0
    try:
        with StateStore(state_db) as st:
            row = st._conn.execute(
                "SELECT COUNT(DISTINCT file_hash) FROM extractions WHERE status IN ('Ready', 'Needs Review', 'Not an SDS', 'Failed')"
            ).fetchone()
            return int(row[0]) if row is not None else 0
    except (OSError, sqlite3.Error):
        return 0


def get_home_summary(store: AppStore, *, data_dir: Path, user_id: str) -> dict[str, Any]:
    """Return home dashboard summary for user_id: waiting records, running runs, failed files, monthly spend."""
    records = store.list_user_review_records_with_runs(user_id)
    waiting_all = [r for r in records if r["lifecycle"] not in FINISHED_LIFECYCLES]
    failed_all = [r for r in records if r["system_status"] == "Failed"]

    waiting_records: list[dict[str, Any]] = []
    for rec in waiting_all[:20]:
        cur = rec["current_record"] if isinstance(rec.get("current_record"), dict) else {}
        reasons = [
            str(ch.get("reason") or ch.get("check") or "Flagged")
            for ch in (rec.get("flagged_checks") or [])
            if isinstance(ch, dict)
        ]
        waiting_records.append(
            {
                "record_id": rec["record_id"],
                "run_id": rec["run_id"],
                "file_id": rec["file_id"],
                "file_name": rec["file_name"],
                "page_from": rec["page_from"],
                "page_to": rec["page_to"],
                "title": _first_text(cur.get("title")) or rec["file_name"],
                "lifecycle": rec["lifecycle"],
                "flagged_reasons": reasons,
                "updated_at": rec["updated_at"],
            }
        )

    failed_files: list[dict[str, Any]] = []
    for rec in failed_all[:20]:
        checks = rec.get("flagged_checks") or []
        first_reason = (
            str(checks[0].get("reason") or checks[0].get("check") or "Extraction failed")
            if checks and isinstance(checks[0], dict)
            else "Extraction failed"
        )
        failed_files.append(
            {
                "record_id": rec["record_id"],
                "run_id": rec["run_id"],
                "file_id": rec["file_id"],
                "file_name": rec["file_name"],
                "reason": first_reason,
                "updated_at": rec["updated_at"],
            }
        )

    runs = store.list_runs(user_id, limit=50)
    running_runs: list[dict[str, Any]] = []
    recent_runs: list[dict[str, Any]] = []
    for item in runs:
        run_dir = (data_dir / "runs" / item["run_id"]).resolve()
        spend_usd, spend_inr, _ = read_run_spend_status(run_dir, model_name=item["model_name"])
        status_label = _RUN_STATUS_LABELS.get(str(item["status"]), str(item["status"]))
        enriched: dict[str, Any] = {
            **item,
            "status_label": status_label,
            "spend_usd": round(spend_usd, 6) if spend_usd is not None else "unknown",
            "spend_inr": round(spend_inr, 4) if spend_inr is not None else "unknown",
        }
        if item["status"] == "running":
            files_total = int(item.get("file_count") or 0)
            files_done = min(files_total, _count_run_done_files(run_dir))
            enriched["files_done"] = files_done
            enriched["files_total"] = files_total
            running_runs.append(enriched)
        if len(recent_runs) < 5:
            recent_runs.append(enriched)

    try:
        stored_limit = store.get_app_preferences().get("monthly_limit_usd")
        effective_limit, _, _ = resolve_effective_monthly_limit_usd(stored_limit)
        monthly_spend: dict[str, Any] = read_monthly_spend_summary(limit_usd=effective_limit)
    except (ValueError, MonthlyLedgerError) as exc:
        monthly_spend = {"error": str(exc)}

    return {
        "waiting_for_review_count": len(waiting_all),
        "waiting_records": waiting_records,
        "failed_files_count": len(failed_all),
        "failed_files": failed_files,
        "running_runs": running_runs,
        "recent_runs": recent_runs,
        "monthly_spend": monthly_spend,
    }


def search_records(
    store: AppStore,
    *,
    user_id: str,
    q: str | None = None,
    status_filter: str | None = None,
    lifecycle_filter: str | None = None,
    run_id: str | None = None,
    sort_by: str = "updated_at",
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Search across all user-owned runs with whitelisted filters, sorting, and paging."""
    needle = _validate_search_query(q)
    if status_filter is not None and status_filter not in f.STATUSES:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid status filter: {status_filter!r}")
    if lifecycle_filter is not None and lifecycle_filter not in VALID_LIFECYCLES:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid lifecycle filter: {lifecycle_filter!r}")
    if run_id is not None and not validate_safe_id(run_id):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Invalid run_id filter.")
    if sort_by not in _ALLOWED_SEARCH_SORTS:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid sort field: {sort_by!r}")
    if order not in _ALLOWED_SEARCH_ORDERS:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid sort order: {order!r}")
    if limit < 1 or limit > 200 or offset < 0:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Invalid paging parameters.")

    like_tokens = (
        tuple(part for part in needle.split() if part)
        if needle and needle.isascii() and '"' not in needle and "\\" not in needle
        else ()
    )
    raw_rows = store.list_user_review_records_with_runs(
        user_id,
        status_filter=status_filter,
        lifecycle_filter=lifecycle_filter,
        run_id=run_id,
        like_tokens=like_tokens,
    )
    matched: list[dict[str, Any]] = []
    for rec in raw_rows:
        if status_filter is not None and rec["system_status"] != status_filter:
            continue
        if lifecycle_filter is not None and rec["lifecycle"] != lifecycle_filter:
            continue
        if run_id is not None and rec["run_id"] != run_id:
            continue

        cur = rec["current_record"] if isinstance(rec.get("current_record"), dict) else {}
        title = _first_text(cur.get("title"))
        doc_type = _first_text(cur.get("doc_type"))
        manufacturer = _first_text(cur.get("manufacturers"))
        supplier = _first_text(cur.get("suppliers"))
        row = {
            "record_id": rec["record_id"],
            "run_id": rec["run_id"],
            "file_id": rec["file_id"],
            "file_name": rec["file_name"],
            "page_from": rec["page_from"],
            "page_to": rec["page_to"],
            "system_status": rec["system_status"],
            "lifecycle": rec["lifecycle"],
            "reason_count": sum(
                1 for ch in (rec.get("flagged_checks") or []) if not (isinstance(ch, dict) and ch.get("cleared"))
            ),
            "doc_type": doc_type,
            "title": title,
            "manufacturer": manufacturer,
            "supplier": supplier,
            "updated_at": rec["updated_at"],
            "run_created_at": rec["run_created_at"],
            "run_status": rec["run_status"],
        }
        if needle:
            haystack = " ".join(
                (
                    row["file_name"],
                    row["doc_type"],
                    row["title"],
                    row["manufacturer"],
                    row["supplier"],
                    row["run_id"],
                )
            ).lower()
            if needle not in haystack:
                continue
        matched.append(row)

    reverse = order == "desc"
    matched.sort(key=lambda r: str(r.get(sort_by) or "").lower(), reverse=reverse)
    total = len(matched)
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "rows": matched[offset : offset + limit],
    }
