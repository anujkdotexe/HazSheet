"""The note that names the matching file of a repeat."""

from __future__ import annotations

from typing import Any

from ...extract import fields as f


def note_origin(note: str) -> dict[str, Any]:
    """A doubt origin for a plain note: shown in Model Notes, never a review reason."""
    return {"reason": note, "check": f.SAME_FILE_CHECK, "field": "File", "page": None, "causes_review": False}
