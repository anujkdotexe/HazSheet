"""Admin figures, user list, and read-only views of another user's runs and records.

The views read what is already stored. They never sync, open, or change a record.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sds_core.runtime.spend.budget import read_run_spend_status
from sds_core.runtime.spend.monthly_ledger import (
    MonthlyLedgerError,
    current_local_month,
    read_monthly_spend_summary,
    resolve_effective_monthly_limit_usd,
)

from .files import get_record_positions, get_run_file_pages
from .home_search import _count_run_done_files
from .review import ReviewValidationError, format_review_record, validate_safe_id
from .runs import RunManager
from .store import AppStore

_NOT_FOUND = 404


def get_overview(mgr: RunManager) -> dict[str, Any]:
    """Return files processed, Ready share, records waiting, and this month's spend against the limit."""
    total, ready, waiting = mgr.store.record_totals()
    runs_dir = mgr.settings.data_dir / "runs"
    processed = sum(_count_run_done_files(runs_dir / run["run_id"]) for run in mgr.store.list_all_runs())
    try:
        limit, _, _ = resolve_effective_monthly_limit_usd(mgr.store.get_app_preferences().get("monthly_limit_usd"))
        spend: dict[str, Any] = read_monthly_spend_summary(limit_usd=limit)
    except (ValueError, MonthlyLedgerError) as exc:
        spend = {"error": str(exc)}
    return {
        "files_processed": processed,
        "records_total": total,
        "records_ready": ready,
        "ready_share": round(ready / total, 4) if total else None,
        "records_waiting": waiting,
        "monthly_spend": spend,
    }


def list_users(mgr: RunManager) -> list[dict[str, Any]]:
    """Return each account with the files and spend of the runs it started this month and still keeps."""
    month = current_local_month()
    usage: dict[str, dict[str, Any]] = {}
    for run in mgr.store.list_all_runs():
        if current_local_month(datetime.fromisoformat(run["created_at"]).astimezone()) != month:
            continue
        row = usage.setdefault(run["user_id"], {"files": 0, "spend_usd": 0.0, "spend_inr": 0.0, "unknown": False})
        row["files"] += run["file_count"]
        usd, inr, _ = read_run_spend_status(mgr.settings.data_dir / "runs" / run["run_id"], model_name=run["model_name"])
        if usd is None or inr is None:
            row["unknown"] = True
            continue
        row["spend_usd"] += usd
        row["spend_inr"] += inr
    users: list[dict[str, Any]] = []
    for account in mgr.store.list_accounts():
        row = usage.get(account["user_id"])
        users.append(
            {
                "user_id": account["user_id"],
                "role": account["role"],
                "active": account["active"],
                "last_signin_at": account["last_signin_at"],
                "files_month": row["files"] if row else 0,
                "spend_month_usd": round(row["spend_usd"], 6) if row else 0.0,
                "spend_month_inr": round(row["spend_inr"], 4) if row else 0.0,
                "spend_has_unknown": bool(row and row["unknown"]),
            }
        )
    return users


def _day_start_utc(day: date) -> str:
    """The UTC time at which a local calendar day starts, in the log's own text form."""
    return datetime.combine(day, time.min).astimezone().astimezone(UTC).isoformat(timespec="microseconds")


def get_activity(
    store: AppStore,
    *,
    action: str | None,
    user: str | None,
    date_from: date | None,
    date_to: date | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    """Return a filtered page of the activity log; dates are local calendar days, both included."""
    entries, total = store.list_activity(
        action=action,
        user=user,
        since_iso=_day_start_utc(date_from) if date_from else None,
        before_iso=_day_start_utc(date_to + timedelta(days=1)) if date_to else None,
        limit=limit,
        offset=offset,
    )
    return {"entries": entries, "total": total}


def require_user(store: AppStore, user_id: str) -> None:
    """Raise the same not-found answer as any missing item when the account does not exist."""
    if store.get_account(user_id) is None:
        raise ReviewValidationError(_NOT_FOUND, "Not found")


def list_user_runs(mgr: RunManager, user_id: str) -> list[dict[str, Any]]:
    """Return another user's newest runs."""
    require_user(mgr.store, user_id)
    return [
        {key: run[key] for key in ("run_id", "status", "created_at", "file_count")}
        for run in mgr.store.list_runs(user_id, limit=200)
    ]


def get_user_run(mgr: RunManager, user_id: str, run_id: str) -> dict[str, Any]:
    """Return the files of one run and the records saved for them."""
    run = mgr.store.get_run(run_id, user_id) if validate_safe_id(run_id) else None
    if run is None:
        raise ReviewValidationError(_NOT_FOUND, "Run not found")
    records = [
        {
            key: row[key]
            for key in ("record_id", "file_id", "file_name", "page_from", "page_to", "system_status", "lifecycle")
        }
        for row in mgr.store.list_review_records(run_id, user_id)
    ]
    return {
        "run_id": run_id,
        "status": run["status"],
        "created_at": run["created_at"],
        "files": [{"file_id": f["file_id"], "name": f["name"]} for f in run["files"]],
        "records": records,
    }


def get_user_record(mgr: RunManager, user_id: str, record_id: str) -> dict[str, Any]:
    """Return one stored record with its highlight positions and page sizes."""
    row = mgr.store.get_review_record(record_id, user_id) if validate_safe_id(record_id) else None
    if row is None:
        raise ReviewValidationError(_NOT_FOUND, "Record not found")
    positions = get_record_positions(mgr.store, data_dir=mgr.settings.data_dir, record_id=record_id, user_id=user_id)
    try:
        pages = get_run_file_pages(
            mgr.store, data_dir=mgr.settings.data_dir, run_id=row["run_id"], file_id=row["file_id"], user_id=user_id
        )["pages"]
    except ReviewValidationError as exc:
        if exc.status_code != _NOT_FOUND:
            raise
        pages = []  # the PDF is no longer on disk; the values can still be read
    return {
        "record": format_review_record(row),
        "positions": positions["positions"],
        "pages": pages,
    }
