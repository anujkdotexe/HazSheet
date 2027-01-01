"""Settings, delete-data, and quality figures logic for the web API."""

from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import status

from sds_core.extract import fields as f
from sds_core.runtime.models.hosted_settings import (
    HOSTED_PROFILES,
    load_hosted_model_settings,
    resolve_hosted_profile,
)
from sds_core.runtime.spend.budget import load_model_pricing_rates, validate_budget_usd
from sds_core.runtime.spend.monthly_ledger import resolve_effective_monthly_limit_usd

from .review import (
    LIFECYCLE_ROLES,
    VALID_LIFECYCLES,
    ReviewValidationError,
    validate_safe_id,
)
from .runs import RunManager, RunValidationError
from .store import AppStore

_logger = logging.getLogger(__name__)

ALLOWED_TEXT_SIZES = frozenset({"small"})
ALLOWED_THEMES = frozenset({"light", "dark"})
_PERIOD_DAYS: dict[str, int | None] = {
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "all": None,
}
_MIN_QUALITY_RECORDS = 5


def list_configured_model_profiles() -> list[dict[str, Any]]:
    """Return all supported model profiles, whether configured, and pricing status (never secrets)."""
    profiles: list[dict[str, Any]] = []
    for prof in HOSTED_PROFILES:
        try:
            _base_url, _api_key, model_name, *_rest = load_hosted_model_settings(profile=prof)
            configured = True
        except ValueError:
            model_name = None
            configured = False
        has_pricing = bool(model_name and load_model_pricing_rates(model_name) is not None)
        warning: str | None = None
        if configured and model_name and not has_pricing:
            warning = (
                f"Model {model_name!r} has no listed price in reference/pricing.json; "
                "a per-run budget cannot be enforced."
            )
        profiles.append(
            {
                "profile": prof,
                "model_name": model_name,
                "configured": configured,
                "has_pricing": has_pricing,
                "pricing_warning": warning,
            }
        )
    return profiles


def get_settings_payload(store: AppStore, *, user_id: str) -> dict[str, Any]:
    """Return per-user display choices, model profile, default budget, monthly limit, and pricing notice."""
    display = store.get_user_preferences(user_id)
    app_prefs = store.get_app_preferences()
    profiles = list_configured_model_profiles()

    selected_profile = app_prefs["model_profile"]
    # The same rule as a run: the saved profile, else HOSTED_PROFILE, else gemini.
    try:
        default_profile: str | None = resolve_hosted_profile()
    except ValueError:
        _logger.warning("HOSTED_PROFILE names no supported profile; a run without a saved profile would fail.")
        default_profile = None
    run_profile = selected_profile or default_profile
    active_info = next((p for p in profiles if p["profile"] == run_profile), None)

    active_model_name = active_info["model_name"] if active_info is not None else None
    has_pricing = active_info["has_pricing"] if active_info is not None else False
    pricing_warning = active_info["pricing_warning"] if active_info is not None else None

    effective_monthly_limit, env_monthly_limit, capped_by_env = resolve_effective_monthly_limit_usd(
        app_prefs["monthly_limit_usd"]
    )
    monthly_limit_note = (
        "Capped by SDS_MONTHLY_LIMIT_USD in .env/environment." if capped_by_env else None
    )
    return {
        "display": display,
        "model_profile": selected_profile,
        "default_profile": default_profile,
        "default_run_budget_usd": app_prefs["default_run_budget_usd"],
        "monthly_limit_usd": effective_monthly_limit,
        "stored_monthly_limit_usd": app_prefs["monthly_limit_usd"],
        "env_monthly_limit_usd": env_monthly_limit,
        "capped_by_env": capped_by_env,
        "monthly_limit_note": monthly_limit_note,
        "available_profiles": profiles,
        "active_model_name": active_model_name,
        "has_pricing": has_pricing,
        "pricing_warning": pricing_warning,
    }


def update_settings_payload(
    store: AppStore,
    *,
    user_id: str,
    text_size: str | None = None,
    theme: str | None = None,
    high_contrast: bool | None = None,
    model_profile: str | None = None,
    clear_model_profile: bool = False,
    default_run_budget_usd: float | None = None,
    clear_default_run_budget: bool = False,
    monthly_limit_usd: float | None = None,
    clear_monthly_limit: bool = False,
    can_change_shared: bool = False,
) -> dict[str, Any]:
    """Validate and save the caller's display choices and, for an Admin, the shared run and limit settings."""
    changes_shared = (
        clear_model_profile
        or clear_default_run_budget
        or clear_monthly_limit
        or any(v is not None for v in (model_profile, default_run_budget_usd, monthly_limit_usd))
    )
    if changes_shared and not can_change_shared:
        raise ReviewValidationError(
            status.HTTP_403_FORBIDDEN, "Only an Admin can change the model and spending limits."
        )
    current_display = store.get_user_preferences(user_id)
    new_text_size = text_size if text_size is not None else current_display["text_size"]
    new_theme = theme if theme is not None else current_display["theme"]
    new_contrast = high_contrast if high_contrast is not None else current_display["high_contrast"]

    if new_text_size not in ALLOWED_TEXT_SIZES:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid text_size: {new_text_size!r}")
    if new_theme not in ALLOWED_THEMES:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid theme: {new_theme!r}")
    if not isinstance(new_contrast, bool):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "high_contrast must be a boolean")

    current_app = store.get_app_preferences()
    new_profile = None if clear_model_profile else (
        model_profile if model_profile is not None else current_app["model_profile"]
    )
    if new_profile is not None:
        if new_profile not in HOSTED_PROFILES:
            raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Unsupported model_profile: {new_profile!r}")
        try:
            load_hosted_model_settings(profile=new_profile)
        except ValueError as exc:
            raise ReviewValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"Model profile {new_profile!r} is not configured in environment.",
            ) from exc

    new_budget = current_app["default_run_budget_usd"]
    if clear_default_run_budget:
        new_budget = None
    elif default_run_budget_usd is not None:
        try:
            new_budget = validate_budget_usd(default_run_budget_usd)
        except (ValueError, TypeError) as exc:
            raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    new_monthly = current_app["monthly_limit_usd"]
    if clear_monthly_limit:
        new_monthly = None
    elif monthly_limit_usd is not None:
        try:
            new_monthly = validate_budget_usd(monthly_limit_usd)
        except (ValueError, TypeError) as exc:
            raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    store.set_user_preferences(user_id, text_size=new_text_size, theme=new_theme, high_contrast=new_contrast)
    if changes_shared:
        store.set_app_preferences(
            model_profile=new_profile,
            default_run_budget_usd=new_budget,
            monthly_limit_usd=new_monthly,
        )
    return get_settings_payload(store, user_id=user_id)


def delete_all_user_data(
    mgr: RunManager,
    *,
    data_dir: Path,
    user_id: str,
    confirm: bool,
) -> dict[str, Any]:
    """Delete all runs, batches, and review rows owned by user_id while preserving monthly spend ledger."""
    if not confirm:
        raise RunValidationError(
            status.HTTP_400_BAD_REQUEST,
            "Explicit confirmation (confirm=true) is required to delete all user data.",
        )
    if mgr.store.has_running_run_for_user(user_id):
        raise RunValidationError(status.HTTP_409_CONFLICT, "Cannot delete data while a run is running.")

    run_ids = mgr.store.list_user_run_ids(user_id)
    for rid in run_ids:
        mgr.delete_run(rid, user_id, confirm=True)

    for bid in mgr.store.list_user_orphan_batch_ids(user_id):
        if validate_safe_id(bid):
            batch_dir = (data_dir / "batches" / bid).resolve()
            if batch_dir.exists():
                try:
                    shutil.rmtree(batch_dir)
                except OSError as exc:
                    raise RunValidationError(
                        status.HTTP_500_INTERNAL_SERVER_ERROR,
                        f"Failed to delete batch files on disk: {exc}",
                    ) from exc
        mgr.store.delete_batch_rows(bid, user_id)
    mgr.store.scrub()

    return {"deleted_runs": len(run_ids), "monthly_ledger_preserved": True}


def get_quality_figures(store: AppStore, *, user_id: str, period: str = "all") -> dict[str, Any]:
    """Return honest status, edit, and approval counts from stored records (no invented accuracy)."""
    if period not in _PERIOD_DAYS:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Invalid period filter: {period!r}")

    days = _PERIOD_DAYS[period]
    since_iso = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days is not None else None
    records, edited_ids = store.get_quality_records_and_edits(user_id, since_iso=since_iso)

    status_counts: dict[str, int] = {st: 0 for st in f.STATUSES}
    lifecycle_counts: dict[str, int] = {lc: 0 for lc in VALID_LIFECYCLES}
    edited_count = 0
    approved_without_edit = 0
    approved_with_edit = 0
    sent_back_count = 0

    for rec in records:
        st = rec["system_status"]
        lc = rec["lifecycle"]
        if st in status_counts:
            status_counts[st] += 1
        if lc in lifecycle_counts:
            lifecycle_counts[lc] += 1
        is_edited = rec["record_id"] in edited_ids
        if is_edited:
            edited_count += 1
        if lc in ("Approved", "Exported"):
            if is_edited:
                approved_with_edit += 1
            else:
                approved_without_edit += 1
        if lc == LIFECYCLE_ROLES["send_back"]:
            sent_back_count += 1

    total = len(records)
    return {
        "period": period,
        "total_records": total,
        "not_enough_data": total < _MIN_QUALITY_RECORDS,
        "min_records_for_summary": _MIN_QUALITY_RECORDS,
        "status_counts": status_counts,
        "lifecycle_counts": lifecycle_counts,
        "edited_records_count": edited_count,
        "approved_without_edit_count": approved_without_edit,
        "approved_with_edit_count": approved_with_edit,
        "sent_back_count": sent_back_count,
    }
