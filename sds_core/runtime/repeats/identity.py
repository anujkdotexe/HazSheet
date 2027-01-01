"""The labelled values that tell two similar files apart: product, numbers, revision, version and companies.

Used only by the repeat guard. The patterns are in reference/boundary_signals.json. A page that starts a sheet
(it has a Section 1) is read whole; on other pages only the first and last lines are read.
"""

from __future__ import annotations

import re
from typing import Any

from ...read.page_headings import scan_page_headings
from ...reference import load_identity_signals, load_page_headings

_WHITESPACE_RE = re.compile(r"\s+")
_TOP_LINES, _BOTTOM_LINES = 6, 4
_CONTENTS_LINES = 3  # this many contents-list lines make a page a contents page
_VALUE_KINDS = (
    ("products", "product_label_patterns"), ("identifiers", "identifier_label_patterns"),
    ("revisions", "revision_label_patterns"), ("versions", "version_label_patterns"),
)


def _norm(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip().rstrip(".,;:").lower()


def _lines_to_read(
    text: str, headings: dict[str, tuple[re.Pattern[str], ...]], signals: dict[str, tuple[re.Pattern[str], ...]]
) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    contents = any(p.search(line) for line in lines for p in headings["toc_headings"]) or sum(
        1 for line in lines if any(p.search(line) for p in headings["toc_lines"])
    ) >= _CONTENTS_LINES
    sections = scan_page_headings(text, headings)[0]
    starts_sheet = 1 in sections or (
        not contents and any(p.search(line) for line in lines for p in signals["extra_section_1_patterns"])
    )
    if starts_sheet:
        return lines
    return lines[:_TOP_LINES] + (lines[-_BOTTOM_LINES:] if len(lines) > _TOP_LINES else [])


def page_identity_values(pages: list[dict[str, Any]]) -> dict[str, Any]:
    """The sets of labelled values found across all pages."""
    headings = load_page_headings()
    signals = load_identity_signals()
    found: dict[str, set[str]] = {kind: set() for kind, _ in _VALUE_KINDS}
    companies: dict[str, set[str]] = {}
    for page_obj in sorted(pages, key=lambda p: int(p.get("page") or 0)):
        for line in _lines_to_read(str(page_obj.get("text") or ""), headings, signals):
            for kind, key in _VALUE_KINDS:
                for pattern in signals[key]:
                    match = pattern.search(line)
                    if match is not None and (value := _norm(match.group("val"))):
                        found[kind].add(value)
            for pattern in signals["company_label_patterns"]:
                match = pattern.search(line)
                if match is not None:
                    role, value = _norm(match.group("role")), _norm(match.group("val"))
                    if role and value:
                        companies.setdefault(role, set()).add(value)
    return {
        **{kind: frozenset(values) for kind, values in found.items()},
        "companies_by_role": {role: frozenset(values) for role, values in companies.items()},
    }
