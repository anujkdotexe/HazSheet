"""Admin routes. Every one checks the caller's role on the server.

A caller who is not an active Admin gets "Not found", the same answer as for an item
that does not exist. Views of another user's data are logged before anything is returned.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

import anyio
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from sds_core.runtime.store.app_accounts import (
    ACTION_ADMIN_VIEW,
    ACTION_PASSWORD_RESET,
    ACTION_ROLE_CHANGED,
    ACTION_RUN_STOP,
    ACTION_USER_ADDED,
    ACTION_USER_DISABLED,
    ACTION_USER_ENABLED,
    ACTIONS,
    ROLE_ADMIN,
    LastAdminError,
    UserExistsError,
)

from .admin import (
    get_activity,
    get_overview,
    get_user_record,
    get_user_run,
    list_user_runs,
    list_users,
    require_user,
)
from .files import serve_run_pdf
from .review import ReviewValidationError
from .runs import RunManager
from .security import current_user_id
from .store import AppStore

_USER_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_LAST_ADMIN_DETAIL = "This is the only active Admin. Make another user Admin first."


def require_admin(request: Request, user_id: str = Depends(current_user_id)) -> str:
    """Return the caller's name when they are an active Admin, else answer Not found."""
    account = request.app.state.store.get_account(user_id)
    if account is None or account["role"] != ROLE_ADMIN or not account["active"]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return user_id


router = APIRouter(prefix="/api/admin", tags=["admin"])


class NewUserPayload(BaseModel):
    """A new account. The admin sets the first password."""

    user_id: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)
    role: Literal["admin", "user"] = "user"


class PasswordPayload(BaseModel):
    """A replacement password."""

    password: str = Field(min_length=1, max_length=256)


class ActivePayload(BaseModel):
    """Enable or disable an account."""

    active: StrictBool


class RolePayload(BaseModel):
    """A new role."""

    role: Literal["admin", "user"]


def _manager(request: Request) -> RunManager:
    return request.app.state.run_manager


def _error(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


def _check_password_length(request: Request, password: str) -> None:
    minimum = request.app.state.settings.min_password_length
    if len(password) < minimum:
        raise HTTPException(status_code=422, detail=f"Password must be at least {minimum} characters.")


@router.get("/overview")
async def overview_route(request: Request, _admin: str = Depends(require_admin)) -> dict[str, Any]:
    """Totals across all users."""
    return await anyio.to_thread.run_sync(get_overview, _manager(request))


@router.get("/users")
async def users_route(request: Request, _admin: str = Depends(require_admin)) -> dict[str, Any]:
    """All accounts."""
    return {"users": await anyio.to_thread.run_sync(list_users, _manager(request))}


@router.post("/users", status_code=status.HTTP_201_CREATED, response_model=None)
def add_user_route(
    payload: NewUserPayload, request: Request, admin: str = Depends(require_admin)
) -> JSONResponse | dict[str, Any]:
    """Add an account."""
    store: AppStore = request.app.state.store
    if _USER_NAME_RE.fullmatch(payload.user_id) is None:
        return _error(422, "Use letters, numbers, dot, hyphen or underscore for the user name.")
    _check_password_length(request, payload.password)
    try:
        store.create_user(payload.user_id, payload.password, role=payload.role)
    except UserExistsError:
        return _error(409, "That user name is already taken.")
    store.log_activity(admin, ACTION_USER_ADDED, target_user=payload.user_id, detail=f"role: {payload.role}")
    return {"user_id": payload.user_id, "role": payload.role}


@router.post("/users/{target}/status", response_model=None)
def set_status_route(
    target: str, payload: ActivePayload, request: Request, admin: str = Depends(require_admin)
) -> JSONResponse | dict[str, Any]:
    """Enable or disable an account. Disabling ends its sessions and stops its running run."""
    store: AppStore = request.app.state.store
    try:
        found = store.set_active(target, payload.active)
    except LastAdminError:
        return _error(409, _LAST_ADMIN_DETAIL)
    if not found:
        return _error(404, "Not found")
    store.log_activity(admin, ACTION_USER_ENABLED if payload.active else ACTION_USER_DISABLED, target_user=target)
    if not payload.active:
        for run_id in _manager(request).stop_user_runs(target):
            store.log_activity(admin, ACTION_RUN_STOP, target_user=target, run_id=run_id, detail="account disabled")
    return {"user_id": target, "active": payload.active}


@router.post("/users/{target}/role", response_model=None)
def set_role_route(
    target: str, payload: RolePayload, request: Request, admin: str = Depends(require_admin)
) -> JSONResponse | dict[str, Any]:
    """Change an account's role."""
    store: AppStore = request.app.state.store
    try:
        found = store.set_role(target, payload.role)
    except LastAdminError:
        return _error(409, _LAST_ADMIN_DETAIL)
    if not found:
        return _error(404, "Not found")
    store.log_activity(admin, ACTION_ROLE_CHANGED, target_user=target, detail=f"role: {payload.role}")
    return {"user_id": target, "role": payload.role}


@router.post("/users/{target}/password", response_model=None)
def reset_password_route(
    target: str, payload: PasswordPayload, request: Request, admin: str = Depends(require_admin)
) -> JSONResponse | dict[str, Any]:
    """Set a new password and end the account's sessions."""
    store: AppStore = request.app.state.store
    if store.get_account(target) is None:
        return _error(404, "Not found")
    _check_password_length(request, payload.password)
    store.set_password(target, payload.password)
    store.log_activity(admin, ACTION_PASSWORD_RESET, target_user=target)
    return {"user_id": target}


@router.get("/activity", response_model=None)
def activity_route(
    request: Request,
    action: str | None = Query(default=None),
    user: str | None = Query(default=None, max_length=128),
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: str = Depends(require_admin),
) -> JSONResponse | dict[str, Any]:
    """The activity log, newest first. There is no route that changes it."""
    if action and action not in ACTIONS:
        return _error(422, "Unknown action filter.")
    return get_activity(
        request.app.state.store,
        action=action or None,
        user=user or None,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )


@router.get("/users/{target}/runs", response_model=None)
async def user_runs_route(
    target: str, request: Request, admin: str = Depends(require_admin)
) -> JSONResponse | dict[str, Any]:
    """Another user's runs (read only, logged)."""
    mgr = _manager(request)
    try:
        runs = await anyio.to_thread.run_sync(list_user_runs, mgr, target)
    except ReviewValidationError as exc:
        return _error(exc.status_code, exc.detail)
    mgr.store.log_activity(admin, ACTION_ADMIN_VIEW, target_user=target, detail="run list")
    return {"user_id": target, "runs": runs}


@router.get("/users/{target}/runs/{run_id}", response_model=None)
async def user_run_route(
    target: str, run_id: str, request: Request, admin: str = Depends(require_admin)
) -> JSONResponse | dict[str, Any]:
    """Files and records of another user's run (read only, logged)."""
    mgr = _manager(request)
    try:
        run = await anyio.to_thread.run_sync(get_user_run, mgr, target, run_id)
    except ReviewValidationError as exc:
        return _error(exc.status_code, exc.detail)
    mgr.store.log_activity(admin, ACTION_ADMIN_VIEW, target_user=target, run_id=run_id, detail="run")
    return run


@router.get("/users/{target}/records/{record_id}", response_model=None)
async def user_record_route(
    target: str, record_id: str, request: Request, admin: str = Depends(require_admin)
) -> JSONResponse | dict[str, Any]:
    """One record of another user (read only, logged)."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(get_user_record, mgr, target, record_id)
    except ReviewValidationError as exc:
        return _error(exc.status_code, exc.detail)
    record = result["record"]
    mgr.store.log_activity(
        admin,
        ACTION_ADMIN_VIEW,
        target_user=target,
        run_id=record["run_id"],
        record_id=record_id,
        file_id=record["file_id"],
        detail="record",
    )
    return result


@router.get("/users/{target}/runs/{run_id}/files/{file_id}", response_model=None)
async def user_file_route(
    target: str,
    run_id: str,
    file_id: str,
    request: Request,
    range_header: str | None = Header(default=None, alias="Range"),
    admin: str = Depends(require_admin),
) -> Response:
    """Another user's PDF (read only, logged)."""
    mgr = _manager(request)

    def _serve() -> Response:
        require_user(mgr.store, target)
        response = serve_run_pdf(
            mgr.store,
            data_dir=mgr.settings.data_dir,
            run_id=run_id,
            file_id=file_id,
            user_id=target,
            range_header=range_header,
        )
        mgr.store.log_activity(
            admin,
            ACTION_ADMIN_VIEW,
            target_user=target,
            run_id=run_id,
            file_id=file_id,
            detail="file",
            unless_within_seconds=mgr.settings.admin_file_view_repeat_seconds,
        )
        return response

    try:
        return await anyio.to_thread.run_sync(_serve)
    except ReviewValidationError as exc:
        return _error(exc.status_code, exc.detail)
