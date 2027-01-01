"""Read-only metadata route exposing backend fields, statuses, lifecycles, reasons, and limits."""

from __future__ import annotations

import logging
from dataclasses import fields as dataclass_fields
from typing import Any

from fastapi import APIRouter, Depends, Request

from sds_core.extract import fields as f
from sds_core.extract.check_registry import list_check_metadata
from sds_core.io.excel_io import RESULTS_HEADERS
from sds_core.reference import load_max_pages_per_file
from sds_core.runtime.spend.monthly_ledger import (
    load_monthly_limit_usd,
    resolve_effective_monthly_limit_usd,
)

from .review import (
    _EDITABLE_FIELDS,
    _NUMBER_LIST_FIELDS,
    _OBJECT_FIELDS,
    _OBJECT_LIST_FIELDS,
    FINISHED_LIFECYCLES,
    LIFECYCLE_ROLES,
    VALID_LIFECYCLES,
)
from .security import current_user_id
from .settings import AppSettings
from .store import AppStore
from .uploads import (
    LIST_ACCEPT_EXTENSIONS,
    PDF_ACCEPT_EXTENSIONS,
    ZIP_ACCEPT_EXTENSIONS,
)

_logger = logging.getLogger(__name__)

router = APIRouter(tags=["meta"])

_MANDATORY_FIELDS: frozenset[str] = frozenset({"doc_type", "title", "suppliers", "languages", "jurisdiction"})
_MAIN_RESULTS_COLUMNS: frozenset[str] = frozenset(
    {"doc_type", "title", "manufacturers", "suppliers", "jurisdiction", "languages", "case_type"}
)
_RESULTS_KEY_BY_FIELD: dict[str, str] = {
    "manufacturers": "manufacturer",
    "suppliers": "supplier",
    "languages": "language",
}

_STATUS_TONES: dict[str, str] = {
    "Ready": "ready",
    "Needs Review": "review",
    "Not an SDS": "not_an_sds",
    "Failed": "failed",
}

# Map SdsRecord keys to their RESULTS_HEADERS label index where a column header exists.
_HEADER_INDEX_BY_KEY: dict[str, int] = {
    "file_name": RESULTS_HEADERS.index("File Name"),
    "status": RESULTS_HEADERS.index("Status"),
    "review_reasons": RESULTS_HEADERS.index("Review Reason"),
    "page_from": RESULTS_HEADERS.index("Page From"),
    "page_to": RESULTS_HEADERS.index("Page To"),
    "doc_type": RESULTS_HEADERS.index("Doc Type"),
    "title": RESULTS_HEADERS.index("Title (product name)"),
    "manufacturers": RESULTS_HEADERS.index("Manufacturer"),
    "suppliers": RESULTS_HEADERS.index("Supplier"),
    "languages": RESULTS_HEADERS.index("Language"),
    "jurisdiction": RESULTS_HEADERS.index("Jurisdiction"),
    "jurisdiction_source": RESULTS_HEADERS.index("Jurisdiction Source"),
    "revision_date": RESULTS_HEADERS.index("Revision Date (MM/DD/YYYY)"),
    "version_number": RESULTS_HEADERS.index("Version Number"),
    "sds_identifiers": RESULTS_HEADERS.index("Document Number"),
    "container": RESULTS_HEADERS.index("Container"),
    "kit_id": RESULTS_HEADERS.index("Kit ID"),
    "kit_role": RESULTS_HEADERS.index("Kit Role"),
    "has_exposure_scenario": RESULTS_HEADERS.index("Has Exposure Scenario"),
    "starting_page": RESULTS_HEADERS.index("Starting Page"),
    "format_type": RESULTS_HEADERS.index("Format Type"),
    "sections_found": RESULTS_HEADERS.index("Sections Found"),
    "incomplete": RESULTS_HEADERS.index("Incomplete"),
    "doubts": RESULTS_HEADERS.index("Model Notes"),
    "case_type": RESULTS_HEADERS.index("Case Type"),
}

_LIFECYCLE_ORDER: tuple[str, ...] = (
    "Not reviewed",
    "In review",
    "Approved",
    "Sent back",
    "Left unresolved",
    "Not an SDS",
    "Exported",
)


def _field_label(key: str) -> str:
    idx = _HEADER_INDEX_BY_KEY.get(key)
    if idx is not None:
        return RESULTS_HEADERS[idx]
    return key.replace("_", " ").capitalize()


def _field_kind(key: str) -> str:
    if key in _OBJECT_FIELDS:
        return "object"
    if key in _OBJECT_LIST_FIELDS:
        return "object_list"
    if key in _NUMBER_LIST_FIELDS:
        return "number_list"
    if key in ("has_exposure_scenario", "incomplete", "multiple_sds_checked"):
        return "boolean"
    if key in ("page_from", "page_to", "starting_page", "sections_found"):
        return "integer"
    if key in ("kit_cover_pages", "jurisdiction_evidence", "doubts", "doubt_origins", "conversion_events", "review_reasons", "review_origins"):
        return "list"
    return "text"


def build_meta_payload(settings: AppSettings, *, store: AppStore | None = None) -> dict[str, Any]:
    """Assemble backend metadata for the web UI without exposing secrets."""
    fields_out = [
        {
            "key": dc_field.name,
            "results_key": _RESULTS_KEY_BY_FIELD.get(dc_field.name, dc_field.name),
            "label": _field_label(dc_field.name),
            "kind": _field_kind(dc_field.name),
            "editable": dc_field.name in _EDITABLE_FIELDS,
            "mandatory": dc_field.name in _MANDATORY_FIELDS,
            "main_column": dc_field.name in _MAIN_RESULTS_COLUMNS,
        }
        for dc_field in dataclass_fields(f.SdsRecord)
    ]
    statuses_out = [
        {"value": val, "order": idx, "tone": _STATUS_TONES.get(val, "unknown")}
        for idx, val in enumerate(f.STATUSES)
    ]
    lifecycles_out = [lc for lc in _LIFECYCLE_ORDER if lc in VALID_LIFECYCLES]
    finished_lifecycles_out = [lc for lc in _LIFECYCLE_ORDER if lc in FINISHED_LIFECYCLES]
    reasons_out = list_check_metadata()
    default_budget: float | None = None
    try:
        if store is not None:
            app_prefs = store.get_app_preferences()
            default_budget = app_prefs.get("default_run_budget_usd")
            monthly_limit, _, _ = resolve_effective_monthly_limit_usd(app_prefs.get("monthly_limit_usd"))
        else:
            monthly_limit = load_monthly_limit_usd()
    except ValueError as exc:
        _logger.warning("The monthly limit setting is not a valid amount; none is shown: %s", exc)
        monthly_limit = None

    return {
        "fields": fields_out,
        "system_statuses": statuses_out,
        "run_statuses": [
            {"value": "running", "label": "Running"},
            {"value": "finished", "label": "Finished"},
            {"value": "stopped", "label": "Stopped"},
            {"value": "failed", "label": "Failed"},
            {"value": "interrupted", "label": "Interrupted"},
        ],
        "lifecycle_values": lifecycles_out,
        "finished_lifecycles": finished_lifecycles_out,
        "lifecycle_roles": dict(LIFECYCLE_ROLES),
        "uploads": {
            "pdf_extensions": list(PDF_ACCEPT_EXTENSIONS),
            "zip_extensions": list(ZIP_ACCEPT_EXTENSIONS),
            "list_extensions": list(LIST_ACCEPT_EXTENSIONS),
        },
        "reasons": reasons_out,
        "case_types": list(f.CASE_TYPES),
        "unknown_reason_is_mandatory": True,
        "limits": {
            "max_pages_per_file": load_max_pages_per_file(),
            "max_files_per_batch": settings.max_files_per_batch,
            "max_file_bytes": settings.max_file_bytes,
            "max_batch_bytes": settings.max_batch_bytes,
            "max_list_names": settings.max_list_names,
            "max_list_file_bytes": settings.max_list_file_bytes,
            "max_zip_file_bytes": settings.max_zip_file_bytes,
            "max_zip_entries": settings.max_zip_entries,
            "max_zip_uncompressed_bytes": settings.max_zip_uncompressed_bytes,
        },
        "settings": {
            "monthly_limit_configured": monthly_limit is not None,
            "monthly_limit_usd": monthly_limit,
            "default_budget_usd": default_budget,
        },
    }


@router.get("/api/meta")
def get_meta(request: Request, _user_id: str = Depends(current_user_id)) -> dict[str, Any]:
    """Return fields, statuses, lifecycles, reasons, limits, and safe settings."""
    settings: AppSettings = request.app.state.settings
    store: AppStore | None = getattr(request.app.state, "store", None)
    payload = build_meta_payload(settings, store=store)
    public = request.app.state.public
    if public is not None:  # a visitor sees the run cap, never the site's monthly figure
        payload["limits"]["max_pages_per_file"] = public.max_pages_per_file
        payload["settings"] = {
            "monthly_limit_configured": True,
            "monthly_limit_usd": None,
            "default_budget_usd": public.run_budget_usd,
        }
    return payload
