"""Plain wording for the activity log's Detail column, so no internal name is stored there."""

from __future__ import annotations

from sds_core.matching.creation import ACTION_LABELS as FILING_LABELS

from .meta import _field_label

_EXPORT_MODES = {
    "ready_only": "Ready only",
    "ready_unapproved": "Ready, not approved",
    "everything": "Everything with status",
}
_EXPORT_FORMATS = {"xlsx": "Excel", "zip": "ZIP"}
_RERUN_CHOICES = {"keep": "kept the reviewed version", "take_new": "took the new result"}
_REPEAT_DECISIONS = {"repeat": "Marked repeat", "different": "Marked different"}


def edited_field(field: str) -> str:
    """Detail for a field edit."""
    return f"field: {_field_label(field)}"


def export_choice(mode: str, fmt: str) -> str:
    """Detail for an export."""
    return f"{_EXPORT_MODES.get(mode, mode)}, {_EXPORT_FORMATS.get(fmt, fmt)}"


def rerun_choice(choice: str) -> str:
    """Detail for settling a newer re-run result."""
    return f"newer result: {_RERUN_CHOICES.get(choice, choice)}"


def repeat_decision(decision: str) -> str:
    """Detail for a repeat decision."""
    return _REPEAT_DECISIONS.get(decision, decision)


def filing_prepared(action: str) -> str:
    """Detail for a prepared filing."""
    return FILING_LABELS.get(action, action)


def filing_done(action: str, document_id: str, verified: bool) -> str:
    """Detail for a completed filing."""
    checked = "checked after creation" if verified else "check after creation failed"
    return f"{FILING_LABELS.get(action, action)}: {document_id}, {checked}"
