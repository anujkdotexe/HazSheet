"""FastAPI router for review records, edits, undo, lifecycle, PDF serving, pages, and positions."""

from __future__ import annotations

from typing import Any, Literal

import anyio
from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictInt

from sds_core.runtime.store.app_accounts import (
    ACTION_APPROVAL,
    ACTION_DECISION,
    ACTION_EDIT,
    ACTION_EXPORT,
)

from . import activity_text
from .export import export_run, list_exports, serve_saved_export
from .files import get_record_positions, get_run_file_pages, serve_run_pdf
from .results import (
    _check_metadata_map,
    primary_reason_for_checks,
    query_run_results,
    sort_and_group_by_reason,
)
from .review import (
    LIFECYCLE_ROLES,
    ReviewValidationError,
    edit_review_record,
    get_compare_records,
    get_review_record_detail,
    resolve_rerun_conflict,
    set_repeat_decision,
    sync_run_review_records,
    transition_review_lifecycle,
    undo_review_record,
    validate_safe_id,
)
from .runs import RunManager, RunValidationError
from .security import current_user_id

router = APIRouter(tags=["review", "files"])


class EditRecordPayload(BaseModel):
    """Optimistic-locked field edit payload."""

    field: str
    value: Any = None
    version: StrictInt


class UndoRecordPayload(BaseModel):
    """Optimistic-locked undo payload."""

    version: StrictInt
    event_type: Literal["repeat_decision"] | None = None  # undo only if that is the last change


class RerunChoicePayload(BaseModel):
    """Optimistic-locked answer to a newer re-run result."""

    choice: Literal["keep", "take_new"]
    version: StrictInt


class LifecyclePayload(BaseModel):
    """Optimistic-locked lifecycle transition payload."""

    lifecycle: str
    note: str | None = None
    version: StrictInt


class RepeatDecisionPayload(BaseModel):
    """Optimistic-locked repeat/different decision payload."""

    decision: Literal["repeat", "different"]
    version: StrictInt


class ExportPayload(BaseModel):
    """On-demand export request payload."""

    mode: Literal["ready_only", "ready_unapproved", "everything"]
    format: Literal["xlsx", "zip"]


def _manager(request: Request) -> RunManager:
    return request.app.state.run_manager


def _error_response(exc: ReviewValidationError) -> JSONResponse:
    content: dict[str, Any] = {"detail": exc.detail}
    content.update(exc.extra)
    return JSONResponse(status_code=exc.status_code, content=content)


@router.get("/api/runs/{run_id}/results", response_model=None)
async def get_run_results_route(
    run_id: str,
    request: Request,
    status_filter: str | None = Query(default=None, alias="status"),
    lifecycle: str | None = Query(default=None),
    reason: str | None = Query(default=None),
    case_type: str | None = Query(default=None),
    search: str | None = Query(default=None),
    sort: str = Query(default="seq"),
    order: str = Query(default="asc"),
    group_by: str | None = Query(default=None),
    limit: int = Query(default=200),
    offset: int = Query(default=0),
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return filtered, sorted, paged compact result rows for a user-owned run."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(
            lambda: query_run_results(
                mgr.store,
                data_dir=mgr.settings.data_dir,
                run_id=run_id,
                user_id=user_id,
                status_filter=status_filter,
                lifecycle_filter=lifecycle,
                reason_filter=reason,
                case_type_filter=case_type,
                search=search,
                sort_by=sort,
                order=order,
                group_by=group_by,
                limit=limit,
                offset=offset,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)


@router.get("/api/runs/{run_id}/review-records", response_model=None)
async def list_review_records_route(
    run_id: str,
    request: Request,
    group_by: str | None = Query(default=None),
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """List reviewable records for a user-owned run (syncing from state.sqlite)."""
    if group_by is not None and group_by != "" and group_by != "reason":
        return JSONResponse(status_code=422, content={"detail": f"Unknown group_by: {group_by}"})
    mgr = _manager(request)
    if not validate_safe_id(run_id):
        return JSONResponse(status_code=404, content={"detail": "Run not found"})
    run = await anyio.to_thread.run_sync(mgr.store.get_run, run_id, user_id)
    if run is None:
        return JSONResponse(status_code=404, content={"detail": "Run not found"})
    run_dir = mgr.settings.data_dir / "runs" / run_id
    records = await anyio.to_thread.run_sync(
        lambda: sync_run_review_records(mgr.store, run=run, run_dir=run_dir)
    )
    meta_map = _check_metadata_map()
    for rec in records:
        p_check, p_label, p_mand = primary_reason_for_checks(
            rec.get("flagged_checks"), check_meta=meta_map
        )
        rec["primary_reason_check"] = p_check
        rec["primary_reason"] = p_label
        rec["primary_reason_mandatory"] = p_mand
    payload: dict[str, Any] = {"run_id": run_id, "status": run["status"], "records": records}
    if group_by == "reason":
        ordered_records, groups = sort_and_group_by_reason(records)
        payload["records"] = ordered_records
        payload["groups"] = groups
    return payload


@router.get("/api/records/{record_id}", response_model=None)
async def get_review_record_route(
    record_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Fetch one reviewable record; changes nothing."""
    return await _record_detail(request, record_id, user_id, open_record=False)


@router.post("/api/records/{record_id}/open", response_model=None)
async def open_review_record_route(
    record_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Open a record for review: moves Not reviewed -> In review and returns it."""
    return await _record_detail(request, record_id, user_id, open_record=True)


async def _record_detail(
    request: Request, record_id: str, user_id: str, *, open_record: bool
) -> JSONResponse | dict[str, Any]:
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(
            lambda: get_review_record_detail(
                mgr.store, record_id=record_id, user_id=user_id, open_record=open_record
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)


@router.post("/api/records/{record_id}/edit", response_model=None)
async def edit_review_record_route(
    record_id: str,
    payload: EditRecordPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Edit one field on a review record and re-run code checks."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: edit_review_record(
                mgr.store,
                record_id=record_id,
                user_id=user_id,
                data_dir=mgr.settings.data_dir,
                field_name=payload.field,
                value=payload.value,
                expected_version=payload.version,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)
    mgr.store.log_activity(user_id, ACTION_EDIT, record_id=record_id, detail=activity_text.edited_field(payload.field))
    return result


@router.post("/api/records/{record_id}/undo", response_model=None)
async def undo_review_record_route(
    record_id: str,
    payload: UndoRecordPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Undo the most recent non-undone edit on a review record."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: undo_review_record(
                mgr.store,
                record_id=record_id,
                user_id=user_id,
                data_dir=mgr.settings.data_dir,
                expected_version=payload.version,
                only_event_type=payload.event_type,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)
    mgr.store.log_activity(user_id, ACTION_EDIT, record_id=record_id, detail="undo")
    return result


@router.post("/api/records/{record_id}/rerun", response_model=None)
async def resolve_rerun_route(
    record_id: str,
    payload: RerunChoicePayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Settle a newer re-run result on a review record: keep the reviewed row or take the new one."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: resolve_rerun_conflict(
                mgr.store,
                record_id=record_id,
                user_id=user_id,
                choice=payload.choice,
                expected_version=payload.version,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)
    mgr.store.log_activity(user_id, ACTION_EDIT, record_id=record_id, detail=activity_text.rerun_choice(payload.choice))
    return result


@router.post("/api/records/{record_id}/lifecycle", response_model=None)
async def lifecycle_review_record_route(
    record_id: str,
    payload: LifecyclePayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Transition a review record's lifecycle (Approve, Send back, Not an SDS, Left unresolved, etc.)."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: transition_review_lifecycle(
                mgr.store,
                record_id=record_id,
                user_id=user_id,
                target_lifecycle=payload.lifecycle,
                note=payload.note,
                expected_version=payload.version,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)
    action = ACTION_APPROVAL if payload.lifecycle == LIFECYCLE_ROLES["approve"] else ACTION_DECISION
    mgr.store.log_activity(user_id, action, record_id=record_id, detail=payload.lifecycle)
    return result


@router.get("/api/records/{record_id}/compare", response_model=None)
async def get_compare_records_route(
    record_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return a repeat-candidate record alongside its matched counterpart in the same run."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(
            lambda: get_compare_records(mgr.store, record_id=record_id, user_id=user_id),
        )
    except ReviewValidationError as exc:
        return _error_response(exc)


@router.post("/api/records/{record_id}/repeat-decision", response_model=None)
async def repeat_decision_route(
    record_id: str,
    payload: RepeatDecisionPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Record a repeat or different decision with optimistic locking."""
    mgr = _manager(request)
    try:
        result = await anyio.to_thread.run_sync(
            lambda: set_repeat_decision(
                mgr.store,
                record_id=record_id,
                user_id=user_id,
                decision=payload.decision,
                expected_version=payload.version,
            ),
        )
    except ReviewValidationError as exc:
        return _error_response(exc)
    mgr.store.log_activity(user_id, ACTION_EDIT, record_id=record_id, detail=activity_text.repeat_decision(payload.decision))
    return result


@router.get("/api/runs/{run_id}/files/{file_id}", response_model=None)
async def get_run_file_route(
    run_id: str,
    file_id: str,
    request: Request,
    range_header: str | None = Header(default=None, alias="Range"),
    user_id: str = Depends(current_user_id),
) -> Response:
    """Serve a user-owned run's PDF with Range support and security headers."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(
            lambda: serve_run_pdf(
                mgr.store,
                data_dir=mgr.settings.data_dir,
                run_id=run_id,
                file_id=file_id,
                user_id=user_id,
                range_header=range_header,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)


@router.get("/api/runs/{run_id}/files/{file_id}/pages", response_model=None)
async def get_run_file_pages_route(
    run_id: str,
    file_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return page count, dimensions, and text/scan classification for a run's PDF."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(
            lambda: get_run_file_pages(
                mgr.store,
                data_dir=mgr.settings.data_dir,
                run_id=run_id,
                file_id=file_id,
                user_id=user_id,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)


@router.get("/api/records/{record_id}/positions", response_model=None)
async def get_record_positions_route(
    record_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Return saved quote positions for a user-owned review record."""
    mgr = _manager(request)
    try:
        return await anyio.to_thread.run_sync(
            lambda: get_record_positions(
                mgr.store,
                data_dir=mgr.settings.data_dir,
                record_id=record_id,
                user_id=user_id,
            )
        )
    except (ReviewValidationError, RunValidationError) as exc:
        if isinstance(exc, ReviewValidationError):
            return _error_response(exc)
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("/api/runs/{run_id}/export", response_model=None)
async def export_run_route(
    run_id: str,
    payload: ExportPayload,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> Response:
    """Build and stream an Excel or ZIP export for a user-owned run."""
    mgr = _manager(request)
    warnings: list[str] = []
    try:
        data, media_type, filename = await anyio.to_thread.run_sync(
            lambda: export_run(
                mgr.store,
                data_dir=mgr.settings.data_dir,
                run_id=run_id,
                user_id=user_id,
                mode=payload.mode,
                fmt=payload.format,
                warnings_out=warnings,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)
    mgr.store.log_activity(user_id, ACTION_EXPORT, run_id=run_id, detail=activity_text.export_choice(payload.mode, payload.format))
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Content-Type-Options": "nosniff",
    }
    if warnings:
        joined = "; ".join(warnings)  # HTTP headers are Latin-1 only
        headers["X-Export-Warnings"] = joined.encode("latin-1", "backslashreplace").decode("latin-1")
    return Response(
        content=data,
        status_code=200,
        media_type=media_type,
        headers=headers,
    )


@router.get("/api/exports", response_model=None)
async def list_exports_route(
    request: Request,
    run_id: str | None = Query(default=None),
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """List saved export files currently on disk for runs owned by the caller."""
    mgr = _manager(request)
    try:
        exports = await anyio.to_thread.run_sync(
            lambda: list_exports(mgr.store, data_dir=mgr.settings.data_dir, user_id=user_id, run_id=run_id)
        )
        return {"exports": exports}
    except ReviewValidationError as exc:
        return _error_response(exc)


@router.get("/api/runs/{run_id}/exports/{filename}", response_model=None)
async def download_saved_export_route(
    run_id: str,
    filename: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> Response:
    """Download a saved export file from disk for a user-owned run."""
    mgr = _manager(request)
    try:
        data, media_type, safe_name = await anyio.to_thread.run_sync(
            lambda: serve_saved_export(
                mgr.store,
                data_dir=mgr.settings.data_dir,
                run_id=run_id,
                filename=filename,
                user_id=user_id,
            )
        )
    except ReviewValidationError as exc:
        return _error_response(exc)
    mgr.store.log_activity(user_id, ACTION_EXPORT, run_id=run_id, detail="saved copy")
    return Response(
        content=data,
        status_code=200,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
