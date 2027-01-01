"""Data-driven tool permissions: what the agent may call."""

from __future__ import annotations

AGENT_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "brain": (
        "get_pages", "search_text", "view_page", "check_draft", "split_kit", "submit",
        "reuse_record",  # offered only for an exact copy of an earlier file
    ),
    "brain_filing": ("search_archive", "get_pages", "submit"),  # comparing with the archive: read only
}


