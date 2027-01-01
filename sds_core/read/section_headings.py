"""One definition of a numbered section heading, shared by page selection, boundaries and the SDS evidence.

The punctuated headings ("SECTION 1: ...", "1. TITLE") come from reference/page_headings.json. Additional forms
count only when the words after the number are that section's own title words (reference/boundary_signals.json),
and never on a contents list: unpunctuated "Section 1 ...", all-capitals "1. TITLE.", and strict standard-title
numbered headings ("1. Product and company identification", "1 Identification", "1.Identification") in any case.
"""

from __future__ import annotations

import re

from ..reference import load_page_headings, load_unpunctuated_headings

_TRAILING_FILL_RE = re.compile(r"\s*[_=\-*]{3,}\s*$")


def _strip_trailing_fill(line: str) -> str:
    """Drop a trailing fill run (3+ of _, -, =, *) without touching dot leaders."""
    return _TRAILING_FILL_RE.sub("", line).strip()


def _parse_section_num(raw_num: str) -> int:
    return 10 if raw_num.upper() == "1O" else int(raw_num)


def _match_standard_heading(
    line: str,
    standard_patterns: tuple[tuple[int, re.Pattern[str]], ...],
) -> int | None:
    for num, pat in standard_patterns:
        match = pat.search(line)
        if match is None:
            continue
        if match.group("dot") == "." and (
            not match.group("sep").startswith(".") or not match.group("title").isupper()
        ):
            continue
        return num
    return None


def unpunctuated_section_numbers(lines: list[str]) -> dict[str, int]:
    """Return {line: section number} for the headings on one page that the plain patterns do not read.

    Covers unpunctuated "SECTION n Title", "n. ALL-CAPS TITLE." with a final full stop, and strict
    standard-title numbered headings ("n. Title", "n Title", "n.Title"). Empty on contents lists.
    """
    headings = load_page_headings()
    settings = load_unpunctuated_headings()
    stripped = [ln.strip() for ln in lines if ln.strip()]
    cleaned = [_strip_trailing_fill(ln) for ln in stripped]
    if any(pat.search(c) for c in cleaned for pat in headings["toc_headings"]):
        return {}

    found: dict[str, int] = {}
    legacy_hits = 0
    standard_indices: list[int] = []
    is_any_heading = [False] * len(stripped)

    for idx, (raw_ln, clean_ln) in enumerate(zip(stripped, cleaned, strict=True)):
        if any(pat.search(clean_ln) for pat in headings["toc_lines"]):
            continue
        std_num = _match_standard_heading(clean_ln, settings.standard_patterns)
        legacy_num = next(
            (num for num, pat in (*settings.patterns, *settings.final_stop_patterns) if pat.search(clean_ln)),
            None,
        )
        if std_num is not None:
            found[raw_ln] = std_num
            standard_indices.append(idx)
            is_any_heading[idx] = True
        elif legacy_num is not None:
            found[raw_ln] = legacy_num
            legacy_hits += 1
            is_any_heading[idx] = True
        elif any(pat.search(clean_ln) for pat in headings["section_headings"]):
            is_any_heading[idx] = True

    if legacy_hits > settings.max_per_page:
        return {}
    if len(standard_indices) > settings.max_per_page:
        adjacent = sum(1 for i in standard_indices if (i + 1) < len(stripped) and is_any_heading[i + 1])
        if adjacent * 3 > len(standard_indices):
            return {}
    return found


def section_number(line: str, patterns: tuple[re.Pattern[str], ...], unpunctuated: dict[str, int]) -> int | None:
    """Return the section number a (stripped) line announces, or None when it is not a heading."""
    cleaned = _strip_trailing_fill(line)
    for pat in patterns:
        match = pat.search(cleaned)
        if match is not None:
            return _parse_section_num(match.group("num"))
    result = unpunctuated.get(line)
    return result if result is not None else unpunctuated.get(cleaned)
