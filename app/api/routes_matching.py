"""Routes for the mock archive, referencing, company matching and record creation."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from sds_core.matching.creation import Choices, CompanyChoice
from sds_core.runtime.store.app_accounts import (
    ACTION_RECORD_FILED,
    ACTION_RECORD_PREPARED,
)

from . import activity_text
from .matching import (
    archive_overview,
    compare_record,
    create_filing,
    get_matching,
    prepare_filing,
)
from .review import ReviewValidationError
from .security import current_user_id, refuse_uncapped_unless_admin

router = APIRouter(tags=["matching"])

_TEXT = Field(default="", max_length=256)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ComparePayload(_Strict):
    """Whether a hosted comparison may run without a saved spending cap."""

    no_cap: StrictBool = False


class CompanyChoicePayload(_Strict):
    """A person's answer for one printed company name."""

    name: str = Field(min_length=1, max_length=512)
    company_id: str = Field(min_length=1, max_length=32)
    website: str = _TEXT
    street: str = _TEXT
    city: str = _TEXT
    postcode: str = _TEXT
    country: str = _TEXT


class ChoicesPayload(_Strict):
    """Everything a person chose for one record."""

    action: Literal["link_existing", "add_revision", "new_document"]
    document_id: str = Field(default="", max_length=32)
    product_id: str = Field(default="", max_length=32)
    companies: list[CompanyChoicePayload] = Field(default_factory=list, max_length=20)

    def to_choices(self) -> Choices:
        data = self.model_dump(exclude={"token"})
        data["companies"] = [CompanyChoice(**c) for c in data["companies"]]
        return Choices(**data)


class CreatePayload(ChoicesPayload):
    """The choices a person approved, with the token of the prepared record they saw."""

    token: str = Field(min_length=64, max_length=64)


async def _run(call: Callable[[], Any]) -> Any:
    try:
        return await anyio.to_thread.run_sync(call)
    except ReviewValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


def _parts(request: Request) -> tuple[Any, Any, Any]:
    manager = request.app.state.run_manager
    return manager.store, request.app.state.archive, manager.settings.data_dir


@router.get("/api/archive", response_model=None)
async def archive_route(request: Request, user_id: str = Depends(current_user_id)) -> Any:
    """The caller's archive and the approved records that can be filed."""
    store, archive, _ = _parts(request)
    return await _run(lambda: archive_overview(store, archive, user_id=user_id))


@router.get("/api/records/{record_id}/matching", response_model=None)
async def matching_route(record_id: str, request: Request, user_id: str = Depends(current_user_id)) -> Any:
    """Referencing outcome and company matches for one record; changes nothing."""
    store, archive, data_dir = _parts(request)
    return await _run(
        lambda: get_matching(store, archive, data_dir=data_dir, record_id=record_id, user_id=user_id)
    )


@router.post("/api/records/{record_id}/matching/compare", response_model=None)
async def compare_route(
    record_id: str, payload: ComparePayload, request: Request, user_id: str = Depends(current_user_id)
) -> Any:
    """Let the agent compare the record with the archive; a model call, then the same view as the GET."""
    refuse_uncapped_unless_admin(request, user_id, payload.no_cap)
    manager, archive = request.app.state.run_manager, request.app.state.archive
    return await _run(
        lambda: compare_record(manager, archive, record_id=record_id, user_id=user_id, no_cap=payload.no_cap)
    )


@router.post("/api/records/{record_id}/matching/prepare", response_model=None)
async def prepare_route(
    record_id: str, payload: ChoicesPayload, request: Request, user_id: str = Depends(current_user_id)
) -> Any:
    """Show what would be created for the caller's choices."""
    store, archive, data_dir = _parts(request)
    result = await _run(
        lambda: prepare_filing(
            store, archive, data_dir=data_dir, record_id=record_id, user_id=user_id, choices=payload.to_choices()
        )
    )
    if not isinstance(result, JSONResponse):
        store.log_activity(user_id, ACTION_RECORD_PREPARED, record_id=record_id, detail=activity_text.filing_prepared(payload.action))
    return result


@router.post("/api/records/{record_id}/matching/create", response_model=None)
async def create_route(
    record_id: str, payload: CreatePayload, request: Request, user_id: str = Depends(current_user_id)
) -> Any:
    """Create the prepared record in the mock archive after the caller approves it, then verify it."""
    store, archive, data_dir = _parts(request)
    result = await _run(
        lambda: create_filing(
            store, archive, data_dir=data_dir, record_id=record_id, user_id=user_id,
            choices=payload.to_choices(), token=payload.token,
        )
    )
    if isinstance(result, JSONResponse):
        return result
    store.log_activity(
        user_id, ACTION_RECORD_FILED, record_id=record_id,
        detail=activity_text.filing_done(result.action, result.document_id, result.verified),
    )
    return vars(result)
