"""FastAPI router for user/app settings, delete-data, and quality figures."""

from __future__ import annotations

from typing import Any

import anyio
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictFloat, StrictInt

from sds_core.runtime.store.app_accounts import ACTION_DELETION, ROLE_ADMIN

from .public import hide_spend
from .review import ReviewValidationError
from .runs import RunManager, RunValidationError
from .security import current_user_id
from .settings_api import (
    delete_all_user_data,
    get_quality_figures,
    get_settings_payload,
    update_settings_payload,
)

router = APIRouter(tags=["settings"])


class UpdateSettingsPayload(BaseModel):
    """Partial update payload for user display choices and app run/limit settings."""

    text_size: str | None = None
    theme: str | None = None
    high_contrast: StrictBool | None = None
    model_profile: str | None = None
    clear_model_profile: StrictBool = False
    default_run_budget_usd: StrictFloat | StrictInt | None = None
    clear_default_run_budget: StrictBool = False
    monthly_limit_usd: StrictFloat | StrictInt | None = None
    clear_monthly_limit: StrictBool = False


class DeleteDataPayload(BaseModel):
    """Confirmation payload required before deleting all user data."""

    confirm: StrictBool = False


def _manager(request: Request) -> RunManager:
    return request.app.state.run_manager


@router.get("/api/settings", response_model=None)
async def get_settings_route(
    request: Request,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """Return per-user display preferences and app model/budget settings (never secrets)."""
    mgr = _manager(request)
    payload = await anyio.to_thread.run_sync(lambda: get_settings_payload(mgr.store, user_id=user_id))
    return hide_spend(payload, request.app.state.public)


@router.put("/api/settings", response_model=None)
async def update_settings_route(
    payload: UpdateSettingsPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Update the caller's display preferences; only an Admin may change model and budget settings."""
    mgr = _manager(request)
    account = mgr.store.get_account(user_id)
    is_admin = account is not None and account["role"] == ROLE_ADMIN
    try:
        saved = await anyio.to_thread.run_sync(
            lambda: update_settings_payload(
                mgr.store,
                user_id=user_id,
                text_size=payload.text_size,
                theme=payload.theme,
                high_contrast=payload.high_contrast,
                model_profile=payload.model_profile,
                clear_model_profile=payload.clear_model_profile,
                default_run_budget_usd=payload.default_run_budget_usd,
                clear_default_run_budget=payload.clear_default_run_budget,
                monthly_limit_usd=payload.monthly_limit_usd,
                clear_monthly_limit=payload.clear_monthly_limit,
                can_change_shared=is_admin,
            )
        )
        return hide_spend(saved, request.app.state.public)
    except ReviewValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("/api/settings/delete-data", response_model=None)
async def delete_data_route(
    payload: DeleteDataPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Delete all runs, batches, and review data owned by the caller while keeping monthly ledger."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: delete_all_user_data(
                mgr,
                data_dir=mgr.settings.data_dir,
                user_id=user_id,
                confirm=payload.confirm,
            )
        )
        await anyio.to_thread.run_sync(request.app.state.archive.delete_owner, user_id)
        mgr.store.log_activity(user_id, ACTION_DELETION, detail="all own data")
        return result
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.get("/api/quality", response_model=None)
async def get_quality_route(
    request: Request,
    period: str = Query(default="all"),
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return status, edit, and approval counts from stored records."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(lambda: get_quality_figures(mgr.store, user_id=user_id, period=period))
    except ReviewValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
