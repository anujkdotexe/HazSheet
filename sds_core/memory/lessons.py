"""Local JSON lesson store with versioning, validation, and atomic writes."""

from __future__ import annotations

import json
import os
import re
import tempfile
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from ..extract.fields import LESSON_FIELD_NAMES
from ..read.language import detect_document_languages
from ..reference import load_case_memory_settings

DEFAULT_LESSONS_PATH = Path(__file__).resolve().parents[2] / "data" / "memory" / "lessons.json"
VALID_STATUSES = ("proposed", "active", "disabled")
_LESSON_ID_RE = re.compile(r"^L-(\d{4,})$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def lesson_store_in(data_dir: Path | None) -> Path:
    """The lesson store of an app data folder; the default store without one."""
    return data_dir / "memory" / "lessons.json" if data_dir is not None else DEFAULT_LESSONS_PATH


class LessonStoreError(ValueError):
    """Raised when a lesson input or store file is invalid or damaged."""


def _today_str(today: date | None) -> str:
    return (today or datetime.now(UTC).date()).isoformat()


def _require_non_empty_str(val: Any, label: str, *, max_len: int | None = None) -> str:
    if not isinstance(val, str) or not val.strip():
        raise LessonStoreError(f"{label} must be a non-empty string")
    text = val.strip()
    if max_len is not None and len(text) > max_len:
        raise LessonStoreError(f"{label} exceeds max length {max_len} ({len(text)} chars)")
    return text


def _refused_unquoted_fields() -> set[str]:
    return set(load_case_memory_settings()["fields_without_quote_check"])


def _validate_situation(raw: Any, *, allow_unquoted_fields: bool = False) -> dict[str, str | None]:
    if not isinstance(raw, dict):
        raise LessonStoreError("situation must be a JSON object")
    allowed = {"field", "language"}
    unknown = set(raw) - allowed
    if unknown:
        raise LessonStoreError(f"Unknown situation keys: {sorted(unknown)}")
    field = _require_non_empty_str(raw.get("field"), "situation.field")
    known_fields = set(LESSON_FIELD_NAMES)
    if field not in known_fields:
        raise LessonStoreError(f"Unknown field name: {field!r}")
    if not allow_unquoted_fields and field in _refused_unquoted_fields():
        raise LessonStoreError(f"Lessons on {field} are refused: the field has no quote check")
    val = raw.get("language")
    language = _require_non_empty_str(val, "situation.language") if val is not None else None
    return {"field": field, "language": language}


def _validate_input_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise LessonStoreError("Lesson input must be a JSON object")
    for forbidden in ("status", "approver", "id", "version", "created", "date"):
        if forbidden in payload:
            raise LessonStoreError(f"Input must not set {forbidden!r}; code assigns it")
    allowed = {"situation", "what_to_do", "example", "scope", "trace"}
    unknown = set(payload) - allowed
    if unknown:
        raise LessonStoreError(f"Unknown lesson fields: {sorted(unknown)}")
    limits = load_case_memory_settings()
    return {
        "situation": _validate_situation(payload.get("situation")),
        "what_to_do": _require_non_empty_str(
            payload.get("what_to_do"), "what_to_do", max_len=limits["max_what_to_do_chars"]
        ),
        "example": _require_non_empty_str(
            payload.get("example"), "example", max_len=limits["max_example_chars"]
        ),
        "scope": _require_non_empty_str(
            payload.get("scope"), "scope", max_len=limits["max_scope_chars"]
        ),
        "trace": _require_non_empty_str(
            payload.get("trace"), "trace", max_len=limits["max_trace_chars"]
        ),
    }


def _validate_stored_entry(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise LessonStoreError("Stored lesson entry must be a JSON object")
    lid = entry.get("id")
    if not isinstance(lid, str) or _LESSON_ID_RE.match(lid) is None:
        raise LessonStoreError(f"Invalid lesson id: {lid!r}")
    ver = entry.get("version")
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
        raise LessonStoreError(f"Invalid lesson version for {lid}: {ver!r}")
    status = entry.get("status")
    if status not in VALID_STATUSES:
        raise LessonStoreError(f"Invalid status for {lid} v{ver}: {status!r}")
    approver = entry.get("approver")
    if status == "proposed":
        if approver is not None:
            raise LessonStoreError(f"Proposed lesson {lid} v{ver} must not have an approver")
    else:
        _require_non_empty_str(approver, f"{lid} v{ver} approver")
    for date_key in ("created", "date"):
        dval = entry.get(date_key)
        if not isinstance(dval, str) or _ISO_DATE_RE.match(dval) is None:
            raise LessonStoreError(f"Invalid {date_key} for {lid} v{ver}: {dval!r}")
    limits = load_case_memory_settings()
    extra = {"disabled_by": str(entry["disabled_by"])} if entry.get("disabled_by") else {}
    return {
        **extra,
        "id": lid,
        "version": ver,
        "status": status,
        "situation": _validate_situation(entry.get("situation"), allow_unquoted_fields=True),
        "what_to_do": _require_non_empty_str(
            entry.get("what_to_do"), "what_to_do", max_len=limits["max_what_to_do_chars"]
        ),
        "example": _require_non_empty_str(
            entry.get("example"), "example", max_len=limits["max_example_chars"]
        ),
        "scope": _require_non_empty_str(
            entry.get("scope"), "scope", max_len=limits["max_scope_chars"]
        ),
        "trace": _require_non_empty_str(
            entry.get("trace"), "trace", max_len=limits["max_trace_chars"]
        ),
        "approver": approver.strip() if isinstance(approver, str) else None,
        "created": entry["created"],
        "date": entry["date"],
    }


def load_lessons(store_path: Path = DEFAULT_LESSONS_PATH) -> list[dict[str, Any]]:
    """Load and validate all lesson versions from store_path (empty list if missing)."""
    if not store_path.exists():
        return []
    try:
        raw = json.loads(store_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LessonStoreError(f"Damaged lesson store {store_path}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("lessons"), list):
        raise LessonStoreError(f"Invalid lesson store {store_path}: expected object with 'lessons' list")
    validated = [_validate_stored_entry(item) for item in raw["lessons"]]
    seen_pairs: set[tuple[str, int]] = set()
    active_ids: set[str] = set()
    for item in validated:
        pair = (item["id"], item["version"])
        if pair in seen_pairs:
            raise LessonStoreError(f"Duplicate lesson version {item['id']} v{item['version']}")
        seen_pairs.add(pair)
        if item["status"] == "active":
            if item["id"] in active_ids:
                raise LessonStoreError(f"Multiple active versions for {item['id']}")
            active_ids.add(item["id"])
    return validated


def _write_atomic(store_path: Path, lessons: list[dict[str, Any]]) -> None:
    store_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"lessons": lessons}, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(store_path.parent), prefix=".lessons_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
        os.replace(tmp_name, store_path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _next_id(lessons: list[dict[str, Any]]) -> str:
    nums = [int(m.group(1)) for item in lessons if (m := _LESSON_ID_RE.match(item["id"]))]
    return f"L-{(max(nums, default=0) + 1):04d}"


def add_lesson(
    payload: dict[str, Any],
    *,
    store_path: Path = DEFAULT_LESSONS_PATH,
    today: date | None = None,
) -> dict[str, Any]:
    """Add a new lesson as v1 with status 'proposed'."""
    lessons = load_lessons(store_path)
    clean = _validate_input_payload(payload)
    today_iso = _today_str(today)
    entry = {
        "id": _next_id(lessons),
        "version": 1,
        "status": "proposed",
        **clean,
        "approver": None,
        "created": today_iso,
        "date": today_iso,
    }
    lessons.append(entry)
    _write_atomic(store_path, lessons)
    return deepcopy(entry)


def edit_lesson(
    lesson_id: str,
    payload: dict[str, Any],
    *,
    store_path: Path = DEFAULT_LESSONS_PATH,
    today: date | None = None,
) -> dict[str, Any]:
    """Add a new 'proposed' version to an existing lesson; any active version stays active."""
    lessons = load_lessons(store_path)
    versions = [item for item in lessons if item["id"] == lesson_id]
    if not versions:
        raise LessonStoreError(f"Unknown lesson id: {lesson_id!r}")
    clean = _validate_input_payload(payload)
    today_iso = _today_str(today)
    next_ver = max(item["version"] for item in versions) + 1
    entry = {
        "id": lesson_id,
        "version": next_ver,
        "status": "proposed",
        **clean,
        "approver": None,
        "created": today_iso,
        "date": today_iso,
    }
    lessons.append(entry)
    _write_atomic(store_path, lessons)
    return deepcopy(entry)


def approve_lesson(
    lesson_id: str,
    *,
    version: int | None = None,
    by: str,
    store_path: Path = DEFAULT_LESSONS_PATH,
    today: date | None = None,
) -> dict[str, Any]:
    """Approve a lesson version (latest if version is None), making it the only active version."""
    approver = _require_non_empty_str(by, "--by")
    lessons = load_lessons(store_path)
    versions = [item for item in lessons if item["id"] == lesson_id]
    if not versions:
        raise LessonStoreError(f"Unknown lesson id: {lesson_id!r}")
    target_ver = version if version is not None else max(item["version"] for item in versions)
    target = next((item for item in versions if item["version"] == target_ver), None)
    if target is None:
        raise LessonStoreError(f"Unknown version {target_ver} for lesson {lesson_id!r}")
    field = str((target.get("situation") or {}).get("field") or "")
    if field in _refused_unquoted_fields():
        raise LessonStoreError(f"Lessons on {field} are refused: the field has no quote check")
    today_iso = _today_str(today)
    for item in versions:
        if item["version"] != target_ver and item["status"] == "active":
            item["status"] = "disabled"
            item["date"] = today_iso
    target["status"] = "active"
    target["approver"] = approver
    target["date"] = today_iso
    _write_atomic(store_path, lessons)
    return deepcopy(target)


def disable_lesson(
    lesson_id: str,
    *,
    by: str,
    store_path: Path = DEFAULT_LESSONS_PATH,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Disable all versions of a lesson."""
    disabled_by = _require_non_empty_str(by, "--by")
    lessons = load_lessons(store_path)
    versions = [item for item in lessons if item["id"] == lesson_id]
    if not versions:
        raise LessonStoreError(f"Unknown lesson id: {lesson_id!r}")
    today_iso = _today_str(today)
    for item in versions:
        item["status"] = "disabled"
        item["approver"] = item["approver"] or disabled_by
        item["disabled_by"] = disabled_by
        item["date"] = today_iso
    _write_atomic(store_path, lessons)
    return deepcopy(versions)


def rollback_lesson(
    lesson_id: str,
    *,
    to_version: int,
    store_path: Path = DEFAULT_LESSONS_PATH,
    today: date | None = None,
) -> dict[str, Any]:
    """Create a new 'proposed' version copied from an earlier version."""
    lessons = load_lessons(store_path)
    versions = [item for item in lessons if item["id"] == lesson_id]
    if not versions:
        raise LessonStoreError(f"Unknown lesson id: {lesson_id!r}")
    source = next((item for item in versions if item["version"] == to_version), None)
    if source is None:
        raise LessonStoreError(f"Unknown version {to_version} for lesson {lesson_id!r}")
    today_iso = _today_str(today)
    next_ver = max(item["version"] for item in versions) + 1
    entry = {
        "id": lesson_id,
        "version": next_ver,
        "status": "proposed",
        "situation": deepcopy(source["situation"]),
        "what_to_do": source["what_to_do"],
        "example": source["example"],
        "scope": source["scope"],
        "trace": source["trace"],
        "approver": None,
        "created": today_iso,
        "date": today_iso,
    }
    lessons.append(entry)
    _write_atomic(store_path, lessons)
    return deepcopy(entry)


def active_lessons(store_path: Path = DEFAULT_LESSONS_PATH) -> list[dict[str, Any]]:
    """Return the active version of each lesson."""
    return [deepcopy(item) for item in load_lessons(store_path) if item["status"] == "active"]


def list_lessons(store_path: Path = DEFAULT_LESSONS_PATH) -> list[dict[str, Any]]:
    """Return all stored lesson versions."""
    return load_lessons(store_path)


def show_lesson(lesson_id: str, *, store_path: Path = DEFAULT_LESSONS_PATH) -> list[dict[str, Any]]:
    """Return all versions of lesson_id, raising LessonStoreError if not found."""
    versions = [item for item in load_lessons(store_path) if item["id"] == lesson_id]
    if not versions:
        raise LessonStoreError(f"Unknown lesson id: {lesson_id!r}")
    return versions


def select_lessons_for_document(
    lessons: list[dict[str, Any]],
    languages: tuple[str, ...] | list[str] = (),
    *,
    max_lessons: int | None = None,
) -> list[dict[str, Any]]:
    """Select active lessons matching document languages, ordered and capped."""
    doc_langs = {lang.strip().lower() for lang in languages if isinstance(lang, str) and lang.strip()}
    cap = int(load_case_memory_settings()["max_lessons_per_record"]) if max_lessons is None else max_lessons
    if cap <= 0 or not lessons:
        return []

    matched: list[tuple[int, dict[str, Any]]] = []
    refused = _refused_unquoted_fields()
    for entry in lessons:
        if entry.get("status") != "active":
            continue
        sit = entry.get("situation") or {}
        if sit.get("field") in refused:
            continue
        lang = sit.get("language")
        if lang is None or not str(lang).strip():
            matched.append((1, entry))
        elif str(lang).strip().lower() in doc_langs:
            matched.append((0, entry))

    matched.sort(key=lambda pair: str(pair[1].get("id") or ""))
    matched.sort(key=lambda pair: str(pair[1].get("date") or ""), reverse=True)
    matched.sort(key=lambda pair: pair[0])
    return [deepcopy(pair[1]) for pair in matched[:cap]]


def select_lessons_for_pages(
    lessons: list[dict[str, Any]],
    text_pages: list[dict[str, Any]],
    *,
    max_lessons: int | None = None,
) -> list[dict[str, Any]]:
    """Detect languages from text_pages and select matching active lessons."""
    if not lessons:
        return []
    page_texts = {
        int(p["page"]): str(p.get("text") or "")
        for p in text_pages
        if p.get("page") is not None
    }
    lang_res = detect_document_languages(page_texts)
    return select_lessons_for_document(lessons, lang_res.languages, max_lessons=max_lessons)


def format_lessons_guidance_block(lessons: list[dict[str, Any]] | None) -> str:
    """Format approved case memory lessons into a delimited guidance block for the system prompt."""
    if not lessons:
        return ""
    lines = [
        "--- APPROVED GUIDANCE (CASE MEMORY) ---",
        "Guidance only. Never copy a value from a lesson; every extracted value must still be quoted verbatim from this document's pages.",
    ]
    for item in lessons:
        sit = item.get("situation") or {}
        field = sit.get("field") or ""
        lid = item.get("id") or ""
        ver = item.get("version") or ""
        what = item.get("what_to_do") or ""
        example = item.get("example") or ""
        lines.append(f"- [{lid} v{ver}] field={field}: {what} | example: {example}")
    lines.append("--- END APPROVED GUIDANCE ---")
    return "\n".join(lines)
