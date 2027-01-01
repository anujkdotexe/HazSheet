"""Lesson routes: propose from a reviewed record; an Admin lists, approves and disables."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool, StrictFloat, StrictInt

from sds_core.memory import (
    LessonStoreError,
    approve_lesson,
    disable_lesson,
    lesson_store_in,
    list_lessons,
)

from .lessons import propose_from_record
from .review import ReviewValidationError
from .routes_admin import require_admin
from .security import current_user_id, refuse_uncapped_unless_admin

router = APIRouter(tags=["lessons"])

# The screen shows these words; a field without one is shown by its own name.
_FIELD_LABELS = {
    "title": "Product name", "manufacturers": "Manufacturer", "suppliers": "Supplier", "languages": "Language",
    "jurisdiction_evidence": "Jurisdiction", "revision_date": "Revision date", "version_number": "Version",
    "numbers": "Numbers", "sds_identifiers": "SDS numbers",
}


class ProposePayload(BaseModel):
    """Confirmation and spending limit of the one model call."""

    confirm: StrictBool = False
    budget_usd: StrictFloat | StrictInt | None = None
    no_cap: StrictBool = False


class ApprovePayload(BaseModel):
    """The version to approve (the latest when not given)."""

    version: StrictInt | None = None


async def _answer(call: Callable[[], Any]) -> Any:
    try:
        return await anyio.to_thread.run_sync(call)
    except ReviewValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    except LessonStoreError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@router.post("/api/records/{record_id}/lesson", response_model=None)
async def propose_lesson_route(
    record_id: str, payload: ProposePayload, request: Request, user_id: str = Depends(current_user_id)
) -> Any:
    """Propose a lesson from the caller's reviewed record. It is not used until approved."""
    refuse_uncapped_unless_admin(request, user_id, payload.no_cap)
    return await _answer(partial(
        propose_from_record, request.app.state.run_manager, record_id=record_id, user_id=user_id,
        confirm=payload.confirm, budget_usd=payload.budget_usd, no_cap=payload.no_cap,
    ))


def _store(request: Request) -> Any:
    return lesson_store_in(request.app.state.run_manager.settings.data_dir)


@router.get("/api/admin/lessons", response_model=None)
async def list_lessons_route(request: Request, _admin: str = Depends(require_admin)) -> Any:
    def labelled() -> dict[str, Any]:
        return {"lessons": [
            {**item, "field_label": _FIELD_LABELS.get(item["situation"]["field"], item["situation"]["field"])}
            for item in list_lessons(_store(request))
        ]}

    return await _answer(labelled)


@router.post("/api/admin/lessons/{lesson_id}/approve", response_model=None)
async def approve_lesson_route(
    lesson_id: str, payload: ApprovePayload, request: Request, admin: str = Depends(require_admin)
) -> Any:
    return await _answer(partial(
        approve_lesson, lesson_id, version=payload.version, by=admin, store_path=_store(request)
    ))


@router.post("/api/admin/lessons/{lesson_id}/disable", response_model=None)
async def disable_lesson_route(lesson_id: str, request: Request, admin: str = Depends(require_admin)) -> Any:
    return await _answer(lambda: {"versions": disable_lesson(lesson_id, by=admin, store_path=_store(request))})
