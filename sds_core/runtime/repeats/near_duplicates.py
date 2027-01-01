"""Find a listed file that is a near-identical copy of an earlier listed file (same cleaned text, other bytes)."""

from __future__ import annotations

from typing import Any


def find_near_duplicate(
    entry: dict[str, Any], text_hash: str | None, seen_texts: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    """The earlier preflight entry this file is a near-identical copy of, or None.

    seen_texts maps a cleaned-text fingerprint to the first listed file that had it. A file with no
    fingerprint is never matched. The fingerprint covers the text page by page, so a match has the same pages.
    A file that is not a copy is remembered, so later files can match it.
    """
    if text_hash is None:
        return None
    first = seen_texts.get(text_hash)
    if first is None:
        seen_texts[text_hash] = entry
    return first
