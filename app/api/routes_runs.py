"""FastAPI router for extraction runs: start, progress, records, stop, resume, retry-failed."""

from __future__ import annotations

from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Body, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictFloat, StrictInt

from sds_core.runtime.store.app_accounts import (
    ACTION_DELETION,
    ACTION_FILE_RERUN,
    ACTION_RUN_RESUMED,
    ACTION_RUN_STARTED,
    ACTION_RUN_STOP,
)

from .home_search import get_home_summary, search_records
from .public import OWN_KEY_HEADER, check_own_key
from .review import ReviewValidationError
from .runs import RunManager, RunValidationError
from .security import current_user_id, refuse_uncapped_unless_admin, request_address

router = APIRouter(tags=["runs"])


class ConfirmRunPayload(BaseModel):
    """Confirmation payload required before sending files to a hosted model."""

    confirm: StrictBool = False
    budget_usd: StrictFloat | StrictInt | None = None
    allow_reserved: list[str] = []
    no_cap: StrictBool = False


class DeleteRunPayload(BaseModel):
    """Confirmation payload required before deleting a run."""

    confirm: StrictBool = False


class RerunFilePayload(BaseModel):
    """Confirmation payload required before re-running a single file."""

    confirm: StrictBool = False
    replace_edits: StrictBool = False
    budget_usd: StrictFloat | StrictInt | None = None
    allow_reserved: list[str] = []
    no_cap: StrictBool = False


def _manager(request: Request) -> RunManager:
    return request.app.state.run_manager


@router.post("/api/batches/{batch_id}/run", status_code=status.HTTP_202_ACCEPTED, response_model=None)
async def start_run_route(
    batch_id: str,
    payload: ConfirmRunPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Start an extraction run from a user-owned upload batch."""
    refuse_uncapped_unless_admin(request, user_id, payload.no_cap)
    mgr = _manager(request)
    try:
        own_key = check_own_key(request.headers.get(OWN_KEY_HEADER))
    except ValueError as exc:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})
    address = request_address(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: mgr.start_run(
                batch_id,
                user_id,
                confirm=payload.confirm,
                budget_usd=payload.budget_usd,
                allow_reserved=payload.allow_reserved,
                no_cap=payload.no_cap,
                own_key=own_key,
                address=address,
            )
        )
        mgr.store.log_activity(user_id, ACTION_RUN_STARTED, run_id=result["run_id"])
        return result
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("/api/runs/{run_id}/drive", response_model=None)
async def drive_run_route(
    run_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Do a recorded run inside this request. Only the serverless site records runs; elsewhere there are none."""
    mgr = _manager(request)
    try:
        own_key = check_own_key(request.headers.get(OWN_KEY_HEADER))
    except ValueError as exc:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(exc)})
    try:
        return await anyio.to_thread.run_sync(lambda: mgr.drive_run(run_id, user_id, own_key=own_key))
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.get("/api/home", response_model=None)
async def get_home_route(
    request: Request,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """Return home dashboard summary for the authenticated owner."""
    mgr = _manager(request)
    return await anyio.to_thread.run_sync(
        lambda: get_home_summary(mgr.store, data_dir=mgr.settings.data_dir, user_id=user_id)
    )


@router.get("/api/search", response_model=None)
async def search_records_route(
    request: Request,
    q: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    lifecycle: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
    sort: str = Query(default="updated_at"),
    order: str = Query(default="desc"),
    limit: int = Query(default=50),
    offset: int = Query(default=0),
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Search across all user-owned runs with whitelisted filters and paging."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(
            lambda: search_records(
                mgr.store,
                user_id=user_id,
                q=q,
                status_filter=status_filter,
                lifecycle_filter=lifecycle,
                run_id=run_id,
                sort_by=sort,
                order=order,
                limit=limit,
                offset=offset,
            )
        )
    except ReviewValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.get("/api/runs", response_model=None)
async def list_runs_route(
    request: Request,
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50),
    offset: int = Query(default=0),
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """List recent extraction runs owned by the caller, newest first."""
    mgr = _manager(request)
    try:
        runs = await anyio.to_thread.run_sync(
            lambda: mgr.list_runs_summary(user_id, status_filter=status_filter, limit=limit, offset=offset)
        )
        return {"runs": runs}
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.delete("/api/runs/{run_id}", response_model=None)
async def delete_run_route(
    run_id: str,
    request: Request,
    confirm: bool = Query(default=False),
    payload: Annotated[DeleteRunPayload | None, Body()] = None,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Delete a non-running user-owned run from disk and database."""
    mgr = _manager(request)
    confirmed = bool(confirm or (payload is not None and payload.confirm))
    try:
        result = await anyio.to_thread.run_sync(lambda: mgr.delete_run(run_id, user_id, confirm=confirmed))
        mgr.store.scrub()
        mgr.store.log_activity(user_id, ACTION_DELETION, run_id=run_id, detail="run")
        return result
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("/api/runs/{run_id}/files/{file_id}/rerun", status_code=status.HTTP_202_ACCEPTED, response_model=None)
async def rerun_file_route(
    run_id: str,
    file_id: str,
    payload: RerunFilePayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Re-run extraction for a single file inside a user-owned run."""
    refuse_uncapped_unless_admin(request, user_id, payload.no_cap)
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: mgr.rerun_file(
                run_id,
                file_id,
                user_id,
                confirm=payload.confirm,
                replace_edits=payload.replace_edits,
                budget_usd=payload.budget_usd,
                allow_reserved=payload.allow_reserved,
                no_cap=payload.no_cap,
            )
        )
        mgr.store.log_activity(user_id, ACTION_FILE_RERUN, run_id=run_id, file_id=file_id)
        return result
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.get("/api/runs/{run_id}", response_model=None)
async def get_run_route(
    run_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return run state and per-file progress."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(mgr.get_run_progress, run_id, user_id)
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.get("/api/runs/{run_id}/records", response_model=None)
async def get_run_records_route(
    run_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return extracted records for a completed or stopped run."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(mgr.get_run_records, run_id, user_id)
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("/api/runs/{run_id}/stop", response_model=None)
async def stop_run_route(
    run_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Request a cooperative stop via the run's STOP file."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(mgr.request_stop, run_id, user_id)
        if result["stop_requested"]:
            mgr.store.log_activity(user_id, ACTION_RUN_STOP, run_id=run_id)
        return result
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("/api/runs/{run_id}/resume", status_code=status.HTTP_202_ACCEPTED, response_model=None)
async def resume_run_route(
    run_id: str,
    payload: ConfirmRunPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Resume an interrupted, stopped, or failed run without re-sending finished files."""
    refuse_uncapped_unless_admin(request, user_id, payload.no_cap)
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: mgr.resume_or_retry(
                run_id,
                user_id,
                confirm=payload.confirm,
                budget_usd=payload.budget_usd,
                allow_reserved=payload.allow_reserved,
                no_cap=payload.no_cap,
            )
        )
        mgr.store.log_activity(user_id, ACTION_RUN_RESUMED, run_id=run_id, detail="resume")
        return result
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("/api/runs/{run_id}/retry-failed", status_code=status.HTTP_202_ACCEPTED, response_model=None)
async def retry_failed_run_route(
    run_id: str,
    payload: ConfirmRunPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Retry failed or incomplete files on an existing run without re-sending finished files."""
    refuse_uncapped_unless_admin(request, user_id, payload.no_cap)
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: mgr.resume_or_retry(
                run_id,
                user_id,
                confirm=payload.confirm,
                budget_usd=payload.budget_usd,
                allow_reserved=payload.allow_reserved,
                no_cap=payload.no_cap,
            )
        )
        mgr.store.log_activity(user_id, ACTION_RUN_RESUMED, run_id=run_id, detail="retry failed")
        return result
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.get("/api/spend/month", response_model=None)
async def get_monthly_spend_route(
    request: Request,
    _user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return the current local month's estimated spend, limit, and recording start date."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(mgr.get_monthly_spend)
    except RunValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
