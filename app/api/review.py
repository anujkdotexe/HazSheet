"""Reviewable record storage, field editing, undo, code re-checks, and lifecycle transitions."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import status

from sds_core.extract import fields as f
from sds_core.extract.check_registry import has_mandatory_reasons
from sds_core.runtime.store.app_store import OPENED_NOTE, RERUN_REMOVED
from sds_core.runtime.store.review_sync import (
    stable_record_id,  # noqa: F401 (re-exported for backwards compatibility)
    sync_run_review_records_to_store,
)

from .review_values import (
    check_typed_value,
)
from .store import AppStore

_logger = logging.getLogger(__name__)
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_TEXT_LEN = 500
_MAX_LIST_ITEMS = 50
_MAX_NOTE_LEN = 2000

_OBJECT_FIELDS = frozenset({"title", "jurisdiction", "revision_date", "version_number"})
_OBJECT_LIST_FIELDS = frozenset({"manufacturers", "suppliers", "languages", "sds_identifiers"})
_NUMBER_LIST_FIELDS = frozenset({"numbers"})
_SCALAR_TEXT_FIELDS = frozenset({"doc_type", "container"})
_EDITABLE_FIELDS = (
    _OBJECT_FIELDS | _OBJECT_LIST_FIELDS | _NUMBER_LIST_FIELDS | _SCALAR_TEXT_FIELDS | {"has_exposure_scenario", "starting_page"}
)

_ALLOWED_DOC_TYPES = frozenset({"SDS", "TDS", "PDS", "Certificate", "Other"})
_ALLOWED_CONTAINERS = frozenset({"Single", "Kit"})

VALID_LIFECYCLES = frozenset(
    {"Not reviewed", "In review", "Approved", "Sent back", "Exported", "Not an SDS", "Left unresolved"}
)

FINISHED_LIFECYCLES = frozenset({"Approved", "Sent back", "Not an SDS", "Left unresolved", "Exported"})

LIFECYCLE_ROLES: dict[str, str] = {
    "approve": "Approved",
    "send_back": "Sent back",
    "non_sds": "Not an SDS",
    "unresolved": "Left unresolved",
    "exported": "Exported",
}

_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "Not reviewed": frozenset({"In review", "Approved", "Sent back", "Not an SDS", "Left unresolved"}),
    "In review": frozenset({"Approved", "Sent back", "Not an SDS", "Left unresolved"}),
    "Sent back": frozenset({"In review", "Approved", "Not an SDS", "Left unresolved"}),
    "Left unresolved": frozenset({"In review", "Approved", "Sent back", "Not an SDS"}),
    "Not an SDS": frozenset({"In review", "Approved", "Sent back", "Left unresolved"}),
    "Approved": frozenset({"In review", "Sent back"}),
    "Exported": frozenset({"In review"}),
}

APPROVABLE_STATUSES = frozenset({"Ready", "Needs Review", "Not an SDS"})

_REPEAT_CHECKS = frozenset(
    {
        f.REPEAT_REVIEW_CHECK,
        f.NEAR_DUPLICATE_CHECK,
        f.POSSIBLE_REPEAT_CHECK,
    }
)
_REPEAT_CASE_TYPES = frozenset({"Repeat", "Possible repeat"})
_REPEAT_TARGET_RE = re.compile(
    r"(?:Same (?:content|file) as|Near-identical text to|Possible duplicate of|Near-identical to)\s+(.+?)(?:\s*\(text similarity|:|\s*$)",
    re.IGNORECASE,
)

_EARLIER_RUN_RE = re.compile(r"Same file as (.+?) in run (\S+?):")

_FLAGGED_CHECKS_NOTE = "Only checks that flagged an issue are listed; unlisted checks are not shown as passed."


class ReviewValidationError(Exception):
    """Raised when a review edit, undo, or lifecycle request is invalid or conflicts."""

    def __init__(self, status_code: int, detail: str, *, extra: dict[str, Any] | None = None) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.extra = extra or {}


def validate_safe_id(value: str) -> bool:
    """Return True only when value is an ASCII server-issued identifier."""
    return bool(SAFE_ID_RE.fullmatch(value))


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _has_unsupported_chars(val: str) -> bool:
    """Return True if val contains ASCII control chars or invisible Unicode format (Cf) chars."""
    return any(
        (ord(ch) < 32 and ch not in ("\t", "\n", "\r"))
        or ord(ch) == 127
        or unicodedata.category(ch) == "Cf"
        for ch in val
    )


def _validate_text(val: Any, *, field_name: str, allow_none: bool = True) -> str | None:
    if val is None:
        if allow_none:
            return None
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"{field_name} cannot be null.")
    if not isinstance(val, str):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"{field_name} must be a text string.")
    if len(val) > _MAX_TEXT_LEN:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{field_name} exceeds maximum length of {_MAX_TEXT_LEN} characters.",
        )
    if _has_unsupported_chars(val):
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{field_name} contains unsupported control or invisible formatting characters.",
        )
    return val


def _validate_note(note: Any) -> str | None:
    if note is None:
        return None
    if not isinstance(note, str):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Note must be a string.")
    if len(note) > _MAX_NOTE_LEN:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"Note exceeds maximum length of {_MAX_NOTE_LEN} characters.",
        )
    if _has_unsupported_chars(note):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Note contains unsupported control or invisible formatting characters.")
    cleaned = note.strip()
    return cleaned or None


def _is_repeat_candidate(current: dict[str, Any], flagged_checks: list[dict[str, Any]]) -> bool:
    if str(current.get("case_type") or "") in _REPEAT_CASE_TYPES:
        return True
    return any(str(ch.get("check") or "") in _REPEAT_CHECKS for ch in flagged_checks)


def format_review_record(
    row: dict[str, Any],
    *,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Serialize a review_records DB row for API responses."""
    current = json.loads(row["current_record_json"])
    flagged_checks = json.loads(row["flagged_checks_json"])
    return {
        "record_id": row["record_id"],
        "run_id": row["run_id"],
        "user_id": row["user_id"],
        "unit_key": row["unit_key"],
        "file_id": row["file_id"],
        "file_name": row["file_name"],
        "page_from": row["page_from"],
        "page_to": row["page_to"],
        "system_status": row["system_status"],
        "lifecycle": row["lifecycle"],
        "is_finished": row["lifecycle"] in FINISHED_LIFECYCLES,
        "is_read_only": row["lifecycle"] == "Exported",
        "is_repeat_candidate": _is_repeat_candidate(current, flagged_checks),
        "case_type": str(current.get("case_type") or ""),
        "repeat_decision": row.get("repeat_decision"),
        "allowed_transitions": sorted(
            _ALLOWED_TRANSITIONS.get(row["lifecycle"], frozenset())
            - (frozenset() if row["system_status"] in APPROVABLE_STATUSES else {"Approved"})
        ),
        "approve_blocked_reason": None
        if row["system_status"] in APPROVABLE_STATUSES
        else f"A {row['system_status']} record cannot be approved. Process the file again.",
        "version": row["version"],
        "original_record": json.loads(row["original_record_json"]),
        "current_record": current,
        "flagged_checks": flagged_checks,
        "flagged_checks_note": _FLAGGED_CHECKS_NOTE,
        "rerun_conflict": row["rerun_conflict"],
        "rerun_removed": row["rerun_removed"],
        "rerun_record": json.loads(row["rerun_record_json"]) if row["rerun_record_json"] is not None else None,
        "rerun_at": row["rerun_at"],
        "last_note": row["last_note"],
        "updated_by": row["updated_by"],
        "updated_at": row["updated_at"],
        "events": events if events is not None else [],
    }


def sync_run_review_records(
    store: AppStore,
    *,
    run: dict[str, Any],
    run_dir: Path,
) -> list[dict[str, Any]]:
    """Sync all run output rows (records.json or state.sqlite fallback) into review_records."""
    run_id = str(run["run_id"])
    user_id = str(run["user_id"])
    sync_run_review_records_to_store(store, run=run, run_dir=run_dir, logger=_logger)
    db_rows = store.list_review_records(run_id, user_id)
    return [
        format_review_record(r, events=store.list_review_events(r["record_id"], user_id))
        for r in db_rows
    ]


def get_review_record_detail(
    store: AppStore,
    *,
    record_id: str,
    user_id: str,
    open_record: bool = False,
) -> dict[str, Any]:
    """Fetch a single review record for user_id, optionally moving Not reviewed -> In review."""
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if open_record and row["lifecycle"] == "Not reviewed":
        updated = store.update_review_record_cas(
            record_id=record_id,
            user_id=user_id,
            expected_version=row["version"],
            current_record_json=row["current_record_json"],
            lifecycle="In review",
            flagged_checks_json=row["flagged_checks_json"],
            last_note=row["last_note"],
            now_iso=_now_iso(),
            event_type="lifecycle",
            old_value_json=json.dumps("Not reviewed"),
            new_value_json=json.dumps("In review"),
            note=OPENED_NOTE,
        )
        if updated is not None:
            row = updated
    return format_review_record(row, events=store.list_review_events(record_id, user_id))


class _ItemsByValue:
    """Hand out each list item once, by its value, so an item keeps its own page and quote when a list changes.

    Current items come first; an item removed earlier is found again in the original record.
    """

    def __init__(self, current: list[Any], original: list[Any], value_of: Callable[[dict[str, Any]], Any]) -> None:
        self._value_of = value_of
        self._current = [i for i in current if isinstance(i, dict)]
        self._original = [i for i in original if isinstance(i, dict)]

    def take(self, value: Any, item_type: str | None = None) -> dict[str, Any] | None:
        """Return a copy of an unused item holding value, one of item_type first, or None."""
        same_type = [item_type, None] if item_type is not None else [None]
        for wanted, pool in ((w, p) for w in same_type for p in (self._current, self._original)):
            for index, item in enumerate(pool):
                if self._value_of(item) == value and wanted in (None, item.get("type")):
                    del pool[index]
                    if pool is self._current:
                        self._drop_original(value)
                    return dict(item)
        return None

    def _drop_original(self, value: Any) -> None:
        for index, item in enumerate(self._original):
            if self._value_of(item) == value:
                del self._original[index]
                return


def _checked_value(field_name: str, value: str | None) -> str | None:
    try:
        return check_typed_value(field_name, value)
    except ValueError as exc:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


def _apply_field_edit(
    current: dict[str, Any],
    original: dict[str, Any],
    *,
    field_name: str,
    new_value: Any,
) -> tuple[dict[str, Any], Any, Any]:
    """Validate and apply an edit to current[field_name]; return (updated_current, old_val, new_val)."""
    if field_name not in _EDITABLE_FIELDS:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Field {field_name!r} is not editable.")

    if field_name in _OBJECT_FIELDS:
        cleaned = _validate_text(new_value, field_name=field_name, allow_none=True)
        cur_obj = dict(current.get(field_name) or {})
        orig_obj = dict(original.get(field_name) or {})
        old_val = cur_obj.get("value")
        orig_val = orig_obj.get("value")
        if cleaned != old_val:
            cleaned = _checked_value(field_name, cleaned)
        cur_obj["value"] = cleaned
        if cleaned == orig_val:
            cur_obj.pop("edited", None)
            cur_obj.pop("original_value", None)
        else:
            cur_obj["edited"] = True
            cur_obj["original_value"] = orig_val
        current[field_name] = cur_obj
        return current, old_val, cleaned

    if field_name in _OBJECT_LIST_FIELDS:
        if not isinstance(new_value, list):
            raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"{field_name} must be a list of strings.")
        if len(new_value) > _MAX_LIST_ITEMS:
            raise ReviewValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{field_name} exceeds maximum of {_MAX_LIST_ITEMS} items.",
            )
        cleaned_list = [_validate_text(item, field_name=field_name, allow_none=False) for item in new_value]
        cur_items = list(current.get(field_name) or [])
        orig_items = list(original.get(field_name) or [])
        old_val = [item.get("value") for item in cur_items]
        orig_val = [item.get("value") for item in orig_items]
        rebuilt: list[dict[str, Any]] = []
        sources = _ItemsByValue(cur_items, orig_items, lambda item: item.get("value"))
        for idx, txt in enumerate(cleaned_list):
            entry = sources.take(txt) or {"value": txt, "as_written": None, "page": None, "quote": None, "basis": "assigned"}
            if cleaned_list != orig_val:
                entry["edited"] = True
                entry["original_value"] = orig_val[idx] if idx < len(orig_val) else None
            else:
                entry.pop("edited", None)
                entry.pop("original_value", None)
            rebuilt.append(entry)
        current[field_name] = rebuilt
        return current, old_val, cleaned_list

    if field_name in _NUMBER_LIST_FIELDS:
        if not isinstance(new_value, list):
            raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"{field_name} must be a list of objects.")
        if len(new_value) > _MAX_LIST_ITEMS:
            raise ReviewValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{field_name} exceeds maximum of {_MAX_LIST_ITEMS} items.",
            )
        cur_items = list(current.get(field_name) or [])
        orig_items = list(original.get(field_name) or [])
        old_val = [
            {"type": i.get("type"), "value": (i.get("value") or {}).get("value")}
            for i in cur_items
            if isinstance(i, dict)
        ]
        rebuilt_nums: list[dict[str, Any]] = []
        cleaned_summary: list[dict[str, Any]] = []
        number_sources = _ItemsByValue(cur_items, orig_items, lambda item: (item.get("value") or {}).get("value"))
        for idx, raw_item in enumerate(new_value):
            if not isinstance(raw_item, dict):
                raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"{field_name} items must be objects.")
            ntype = _validate_text(raw_item.get("type"), field_name=f"{field_name}.type", allow_none=False)
            nval = _validate_text(raw_item.get("value"), field_name=f"{field_name}.value", allow_none=True)
            source = number_sources.take(nval, ntype)
            base_val = (
                dict(source.get("value") or {})
                if source is not None
                else {"as_written": None, "page": None, "quote": None, "basis": "assigned"}
            )
            base_val["value"] = nval
            orig_item_val = (
                (orig_items[idx].get("value") or {}).get("value")
                if idx < len(orig_items) and isinstance(orig_items[idx], dict)
                else None
            )
            if nval != orig_item_val:
                base_val["edited"] = True
                base_val["original_value"] = orig_item_val
            else:
                base_val.pop("edited", None)
                base_val.pop("original_value", None)
            entry = {"type": ntype, "value": base_val}
            if source is not None and source.get("label") is not None:
                entry["label"] = source["label"]
            rebuilt_nums.append(entry)
            cleaned_summary.append({"type": ntype, "value": nval})
        current[field_name] = rebuilt_nums
        return current, old_val, cleaned_summary

    if field_name == "has_exposure_scenario":
        if not isinstance(new_value, bool):
            raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "has_exposure_scenario must be a boolean.")
        old_val = current.get(field_name)
        current[field_name] = new_value
        return current, old_val, new_value

    if field_name == "starting_page":
        if new_value is not None and (isinstance(new_value, bool) or not isinstance(new_value, int) or new_value < 1):
            raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "starting_page must be an integer >= 1 or null.")
        old_val = current.get(field_name)
        current[field_name] = new_value
        return current, old_val, new_value

    # Scalar text fields
    cleaned_scalar = _validate_text(
        new_value,
        field_name=field_name,
    )
    if field_name == "doc_type" and cleaned_scalar not in _ALLOWED_DOC_TYPES:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"doc_type must be one of {sorted(_ALLOWED_DOC_TYPES)}.",
        )
    if field_name == "container" and cleaned_scalar not in _ALLOWED_CONTAINERS:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"container must be one of {sorted(_ALLOWED_CONTAINERS)}.",
        )
    old_val = current.get(field_name)
    current[field_name] = cleaned_scalar
    return current, old_val, cleaned_scalar


def _restore_field_value(
    current: dict[str, Any],
    original: dict[str, Any],
    *,
    field_name: str,
    restore_val: Any,
) -> dict[str, Any]:
    if field_name in _OBJECT_FIELDS:
        cur_obj = dict(current.get(field_name) or {})
        orig_val = (original.get(field_name) or {}).get("value")
        cur_obj["value"] = restore_val
        if restore_val == orig_val:
            cur_obj.pop("edited", None)
            cur_obj.pop("original_value", None)
        else:
            cur_obj["edited"] = True
            cur_obj["original_value"] = orig_val
        current[field_name] = cur_obj
        return current
    if field_name in _OBJECT_LIST_FIELDS:
        cur_items = list(current.get(field_name) or [])
        orig_items = list(original.get(field_name) or [])
        orig_vals = [i.get("value") for i in orig_items]
        vals = list(restore_val or [])
        rebuilt: list[dict[str, Any]] = []
        sources = _ItemsByValue(cur_items, orig_items, lambda item: item.get("value"))
        for idx, txt in enumerate(vals):
            entry = sources.take(txt) or {"as_written": None, "page": None, "quote": None, "basis": "assigned"}
            entry["value"] = txt
            if vals != orig_vals:
                entry["edited"] = True
                entry["original_value"] = orig_vals[idx] if idx < len(orig_vals) else None
            else:
                entry.pop("edited", None)
                entry.pop("original_value", None)
            rebuilt.append(entry)
        current[field_name] = rebuilt
        return current
    if field_name in _NUMBER_LIST_FIELDS:
        updated, _, _ = _apply_field_edit(current, original, field_name=field_name, new_value=restore_val)
        return updated
    current[field_name] = restore_val
    return current


def edit_review_record(
    store: AppStore,
    *,
    record_id: str,
    user_id: str,
    data_dir: Path,
    field_name: str,
    value: Any,
    expected_version: int,
) -> dict[str, Any]:
    """Apply a field edit with optimistic locking and return the updated record.

    The reasons for review stay as the run gave them: the person settles them, no code judges the new value.
    """
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if row["lifecycle"] == "Exported":
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Exported records are read-only.")
    if row["version"] != expected_version:
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(row, events=store.list_review_events(record_id, user_id))},
        )

    current = json.loads(row["current_record_json"])
    original = json.loads(row["original_record_json"])
    updated_current, old_val, new_val = _apply_field_edit(current, original, field_name=field_name, new_value=value)

    updated_row = store.update_review_record_cas(
        record_id=record_id,
        user_id=user_id,
        expected_version=expected_version,
        current_record_json=json.dumps(updated_current, ensure_ascii=False),
        lifecycle="In review",
        flagged_checks_json=row["flagged_checks_json"],
        last_note=row["last_note"],
        now_iso=_now_iso(),
        event_type="edit",
        field_name=field_name,
        old_value_json=json.dumps(old_val, ensure_ascii=False),
        new_value_json=json.dumps(new_val, ensure_ascii=False),
    )
    if updated_row is None:
        latest = store.get_review_record(record_id, user_id)
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(latest, events=store.list_review_events(record_id, user_id))} if latest else {},
        )
    return format_review_record(updated_row, events=store.list_review_events(record_id, user_id))


def undo_review_record(
    store: AppStore,
    *,
    record_id: str,
    user_id: str,
    data_dir: Path,
    expected_version: int,
    only_event_type: str | None = None,
) -> dict[str, Any]:
    """Undo the most recent non-undone edit on record_id with optimistic locking."""
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if row["lifecycle"] == "Exported":
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Exported records are read-only.")
    if row["version"] != expected_version:
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(row, events=store.list_review_events(record_id, user_id))},
        )
    last_edit = store.latest_undoable_edit_event(record_id, user_id)
    if last_edit is None:
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "No edits to undo.")
    if only_event_type is not None and last_edit.get("event_type") != only_event_type:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST, "The last change is not a repeat decision; undo it on the record page."
        )

    if last_edit.get("event_type") == "repeat_decision":
        next_lifecycle = "In review" if row["lifecycle"] in ("Approved", "Exported") else row["lifecycle"]
        updated_row = store.update_review_record_cas(
            record_id=record_id,
            user_id=user_id,
            expected_version=expected_version,
            current_record_json=row["current_record_json"],
            lifecycle=next_lifecycle,
            flagged_checks_json=row["flagged_checks_json"],
            last_note=row["last_note"],
            now_iso=_now_iso(),
            event_type="undo",
            field_name="repeat_decision",
            old_value_json=json.dumps(last_edit["new_value"], ensure_ascii=False),
            new_value_json=json.dumps(last_edit["old_value"], ensure_ascii=False),
            mark_undone_event_id=int(last_edit["event_id"]),
            update_repeat_decision=True,
            repeat_decision=last_edit["old_value"],
        )
        if updated_row is None:
            latest = store.get_review_record(record_id, user_id)
            raise ReviewValidationError(
                status.HTTP_409_CONFLICT,
                "Record was modified by another request.",
                extra={"current_record": format_review_record(latest, events=store.list_review_events(record_id, user_id))}
                if latest
                else {},
            )
        return format_review_record(updated_row, events=store.list_review_events(record_id, user_id))

    current = json.loads(row["current_record_json"])
    original = json.loads(row["original_record_json"])
    restored = _restore_field_value(
        current,
        original,
        field_name=last_edit["field_name"],
        restore_val=last_edit["old_value"],
    )

    next_lifecycle = "In review" if row["lifecycle"] in ("Approved", "Exported") else row["lifecycle"]
    updated_row = store.update_review_record_cas(
        record_id=record_id,
        user_id=user_id,
        expected_version=expected_version,
        current_record_json=json.dumps(restored, ensure_ascii=False),
        lifecycle=next_lifecycle,
        flagged_checks_json=row["flagged_checks_json"],
        last_note=row["last_note"],
        now_iso=_now_iso(),
        event_type="undo",
        field_name=last_edit["field_name"],
        old_value_json=json.dumps(last_edit["new_value"], ensure_ascii=False),
        new_value_json=json.dumps(last_edit["old_value"], ensure_ascii=False),
        mark_undone_event_id=int(last_edit["event_id"]),
    )
    if updated_row is None:
        latest = store.get_review_record(record_id, user_id)
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(latest, events=store.list_review_events(record_id, user_id))} if latest else {},
        )
    return format_review_record(updated_row, events=store.list_review_events(record_id, user_id))


def resolve_rerun_conflict(
    store: AppStore,
    *,
    record_id: str,
    user_id: str,
    choice: str,
    expected_version: int,
) -> dict[str, Any]:
    """Settle a newer re-run result: keep the reviewed row, or take the new one.

    When the newer run no longer produces the row, taking the new result removes it from export.
    """
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if row["lifecycle"] == "Exported":
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST, "Exported records are read-only. Move it back to In review first."
        )
    if row["version"] != expected_version:
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(row, events=store.list_review_events(record_id, user_id))},
        )
    if not (row["rerun_conflict"] or (row["rerun_removed"] and choice == "keep")):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "This record has no newer result to settle.")

    newer = json.loads(row["rerun_record_json"] or "null")
    state, new_record, new_value, note = 0, None, "kept", "Kept my version"
    if choice == "take_new" and newer is None:
        state, new_value, note = RERUN_REMOVED, "removed", "Removed from export"
    elif choice == "take_new":
        new_record = (
            row["rerun_record_json"],
            str(newer.get("status") or ""),
            json.dumps(newer.get("review_origins") or [], ensure_ascii=False),
        )
        new_value, note = newer, "Took the new result"
    updated = store.resolve_rerun_cas(
        record_id=record_id,
        user_id=user_id,
        expected_version=expected_version,
        state=state,
        new_record=new_record,
        old_value_json=row["current_record_json"],
        new_value_json=json.dumps(new_value, ensure_ascii=False),
        note=note,
        now_iso=_now_iso(),
    )
    if updated is None:
        raise ReviewValidationError(status.HTTP_409_CONFLICT, "Record was modified by another request.")
    return format_review_record(updated, events=store.list_review_events(record_id, user_id))


def transition_review_lifecycle(
    store: AppStore,
    *,
    record_id: str,
    user_id: str,
    target_lifecycle: str,
    note: str | None,
    expected_version: int,
) -> dict[str, Any]:
    """Move a record's lifecycle with transition, mandatory-reason note, and version checks."""
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if target_lifecycle not in VALID_LIFECYCLES:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"Unsupported lifecycle {target_lifecycle!r}.",
        )
    if target_lifecycle == "Exported":
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            "Exported can only be set by the export task.",
        )
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if row["version"] != expected_version:
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(row, events=store.list_review_events(record_id, user_id))},
        )

    current_lc = row["lifecycle"]
    if target_lifecycle == current_lc:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"Record is already in lifecycle {current_lc!r}.",
        )
    if target_lifecycle == "Approved" and row["system_status"] not in APPROVABLE_STATUSES:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"A {row['system_status']} record cannot be approved; only Ready, Needs Review and Not an SDS records can.",
        )
    allowed = _ALLOWED_TRANSITIONS.get(current_lc, frozenset())
    if target_lifecycle not in allowed:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"Cannot move record from {current_lc!r} to {target_lifecycle!r}.",
        )

    cleaned_note = _validate_note(note)
    current = json.loads(row["current_record_json"])
    if target_lifecycle == "Approved" and has_mandatory_reasons(current) and not cleaned_note:
        raise ReviewValidationError(
            status.HTTP_400_BAD_REQUEST,
            "Approving a record with a mandatory review reason requires a note.",
            extra={"code": "note_required"},
        )

    updated_row = store.update_review_record_cas(
        record_id=record_id,
        user_id=user_id,
        expected_version=expected_version,
        current_record_json=row["current_record_json"],
        lifecycle=target_lifecycle,
        flagged_checks_json=row["flagged_checks_json"],
        last_note=cleaned_note if cleaned_note is not None else row["last_note"],
        now_iso=_now_iso(),
        event_type="lifecycle",
        old_value_json=json.dumps(current_lc),
        new_value_json=json.dumps(target_lifecycle),
        note=cleaned_note,
    )
    if updated_row is None:
        latest = store.get_review_record(record_id, user_id)
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(latest, events=store.list_review_events(record_id, user_id))} if latest else {},
        )
    return format_review_record(updated_row, events=store.list_review_events(record_id, user_id))


def _find_matched_other_record(
    row: dict[str, Any],
    siblings: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str | None]:
    flagged = json.loads(row["flagged_checks_json"])
    target_names: list[str] = []
    notes = json.loads(row["current_record_json"]).get("doubts") or []  # the note naming the matching file
    for reason in [str(ch.get("reason") or "") for ch in flagged] + [str(note) for note in notes]:
        m = _REPEAT_TARGET_RE.search(reason)
        if m:
            target_names.append(m.group(1).strip())

    for reason in (str(ch.get("reason") or "") for ch in flagged):
        if m := _EARLIER_RUN_RE.search(reason):
            return None, f"The earlier file {m.group(1)!r} is in run {m.group(2)}; open that run to see it."

    for name in target_names:
        matches = [sib for sib in siblings if sib["record_id"] != row["record_id"] and sib["file_name"] == name]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, f"Multiple records in this run share the file name {name!r}; open the record or review queue to inspect them."

    if target_names:
        return None, f"Matched file {target_names[0]!r} could not be found in this run."
    return None, "The other file for this record could not be found in this run."


def get_compare_records(
    store: AppStore,
    *,
    record_id: str,
    user_id: str,
) -> dict[str, Any]:
    """Return the target repeat-candidate record and its matched counterpart in the same run."""
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    current = json.loads(row["current_record_json"])
    flagged = json.loads(row["flagged_checks_json"])
    if not _is_repeat_candidate(current, flagged):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Record is not a repeat candidate.")
    siblings = store.list_review_records(row["run_id"], user_id)
    other_row, missing_reason = _find_matched_other_record(row, siblings)
    return {
        "record": format_review_record(row, events=store.list_review_events(record_id, user_id)),
        "other_record": (
            format_review_record(other_row, events=store.list_review_events(other_row["record_id"], user_id))
            if other_row is not None
            else None
        ),
        "other_file_missing_reason": missing_reason,
    }


def set_repeat_decision(
    store: AppStore,
    *,
    record_id: str,
    user_id: str,
    decision: str,
    expected_version: int,
) -> dict[str, Any]:
    """Record a human repeat/different decision with optimistic locking and audit event."""
    if not validate_safe_id(record_id):
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    if decision not in ("repeat", "different"):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, f"Unsupported decision {decision!r}.")
    row = store.get_review_record(record_id, user_id)
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    current = json.loads(row["current_record_json"])
    flagged = json.loads(row["flagged_checks_json"])
    if not _is_repeat_candidate(current, flagged):
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Record is not a repeat candidate.")
    if row["lifecycle"] == "Exported":
        raise ReviewValidationError(status.HTTP_400_BAD_REQUEST, "Exported records are read-only.")
    if row["version"] != expected_version:
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(row, events=store.list_review_events(record_id, user_id))},
        )
    old_decision = row.get("repeat_decision")
    next_lifecycle = "In review" if row["lifecycle"] == "Not reviewed" else row["lifecycle"]
    updated_row = store.update_review_record_cas(
        record_id=record_id,
        user_id=user_id,
        expected_version=expected_version,
        current_record_json=row["current_record_json"],
        lifecycle=next_lifecycle,
        flagged_checks_json=row["flagged_checks_json"],
        last_note=row["last_note"],
        now_iso=_now_iso(),
        event_type="repeat_decision",
        field_name="repeat_decision",
        old_value_json=json.dumps(old_decision, ensure_ascii=False),
        new_value_json=json.dumps(decision, ensure_ascii=False),
        update_repeat_decision=True,
        repeat_decision=decision,
    )
    if updated_row is None:
        latest = store.get_review_record(record_id, user_id)
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT,
            "Record was modified by another request.",
            extra={"current_record": format_review_record(latest, events=store.list_review_events(record_id, user_id))}
            if latest
            else {},
        )
    return format_review_record(updated_row, events=store.list_review_events(record_id, user_id))
