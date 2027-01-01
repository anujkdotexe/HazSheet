"""Recognise the numbered section and exposure scenario headings on one page."""

from __future__ import annotations

from typing import Any

from .section_headings import section_number, unpunctuated_section_numbers


def scan_page_headings(
    text: str,
    headings: dict[str, tuple[Any, ...]],
) -> tuple[list[int], list[str], bool]:
    """Return (section_numbers, heading_lines, has_exposure_scenario) for one page."""
    lines = text.splitlines()
    has_toc_header = any(
        pat.search(line)
        for line in lines
        for pat in headings["toc_headings"]
    )

    unpunctuated = {} if has_toc_header else unpunctuated_section_numbers(lines)
    found_sections: list[int] = []
    heading_lines: list[str] = []
    has_exposure = False

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if any(pat.search(line) for pat in headings["toc_lines"]):
            continue

        if any(pat.search(line) for pat in headings["exposure_scenarios"]):
            if not any(pat.search(line) for pat in headings["exposure_scenario_negations"]):
                has_exposure = True
                if line not in heading_lines:
                    heading_lines.append(line)
            continue

        sec_num = None if has_toc_header else section_number(line, headings["section_headings"], unpunctuated)
        matched_section = sec_num is not None
        if sec_num is not None:
            if sec_num not in found_sections:
                found_sections.append(sec_num)
            if line not in heading_lines:
                heading_lines.append(line)

        if (
            not matched_section
            and any(pat.search(line) for pat in headings["exposure_mentions"])
            and line not in heading_lines
        ):
            heading_lines.append(line)

    return found_sections, heading_lines, has_exposure
