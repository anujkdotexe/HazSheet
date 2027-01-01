"""Mandatory review origins for records that end before a full extraction (Failed, Not Done, stopped)."""

from __future__ import annotations

from typing import Any

from . import fields as f

TERMINAL_CHECK = "extraction_stopped_check"


def terminal_origins(reasons: list[str]) -> list[dict[str, Any]]:
    """One mandatory origin per reason, carrying the real cause."""
    return [
        {"reason": r, "check": TERMINAL_CHECK, "field": "Document", "page": None, "mandatory": True}
        for r in reasons
    ]


def mark_terminal(record: f.SdsRecord) -> f.SdsRecord:
    """Give a record that ended before extraction its review reasons and mandatory origins."""
    record.doubt_origins = terminal_origins(record.doubts)
    record.review_origins = terminal_origins(record.doubts)
    record.review_reasons = list(record.doubts)
    return record
