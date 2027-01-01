"""Document type, heading, and page-signal reference loaders."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import (
    DEFAULT_REFERENCE_DIR,
    _load_cached,
    _require_non_empty_str_list,
)


def load_column_ignored_lines(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> tuple[re.Pattern[str], ...]:
    """Load the line patterns (numbered headings, page counters) that are never a shifted value (date_columns.json)."""
    return _load_cached(
        ref_dir,
        "date_columns.json",
        lambda d, p: _compile_pattern_list(
            _require_non_empty_str_list(d.get("ignored_line_patterns"), "ignored_line_patterns", p),
            p,
            "ignored_line_patterns",
        ),
        cache_tag="ignored_line_patterns",
    )


def load_excel_input_headers(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> set[str]:
    return _load_cached(
        ref_dir,
        "excel_input_headers.json",
        lambda d, p: {
            s.strip().lower() for s in _require_non_empty_str_list(d.get("headers"), "headers", p)
        },
    )


def _compile_pattern_list(patterns: tuple[str, ...], path: Path, label: str) -> tuple[re.Pattern[str], ...]:
    compiled: list[re.Pattern[str]] = []
    for idx, pat in enumerate(patterns):
        try:
            compiled.append(re.compile(pat))
        except re.error as exc:
            raise ValueError(f"Invalid regex in {label}[{idx}] of {path}: {exc}") from exc
    return tuple(compiled)


def load_page_headings(
    ref_dir: Path = DEFAULT_REFERENCE_DIR,
) -> dict[str, tuple[re.Pattern[str], ...]]:
    """Load and compile section, exposure-scenario, and TOC heading patterns."""
    def _parse(data: dict[str, Any], path: Path) -> dict[str, tuple[re.Pattern[str], ...]]:
        return {
            "section_headings": _compile_pattern_list(
                _require_non_empty_str_list(data.get("section_heading_patterns"), "section_heading_patterns", path),
                path,
                "section_heading_patterns",
            ),
            "exposure_scenarios": _compile_pattern_list(
                _require_non_empty_str_list(data.get("exposure_scenario_patterns"), "exposure_scenario_patterns", path),
                path,
                "exposure_scenario_patterns",
            ),
            "exposure_scenario_negations": _compile_pattern_list(
                _require_non_empty_str_list(
                    data.get("exposure_scenario_negation_patterns"),
                    "exposure_scenario_negation_patterns",
                    path,
                ),
                path,
                "exposure_scenario_negation_patterns",
            ),
            "exposure_mentions": _compile_pattern_list(
                _require_non_empty_str_list(data.get("exposure_mention_patterns"), "exposure_mention_patterns", path),
                path,
                "exposure_mention_patterns",
            ),
            "toc_headings": _compile_pattern_list(
                _require_non_empty_str_list(data.get("toc_heading_patterns"), "toc_heading_patterns", path),
                path,
                "toc_heading_patterns",
            ),
            "toc_lines": _compile_pattern_list(
                _require_non_empty_str_list(data.get("toc_line_patterns"), "toc_line_patterns", path),
                path,
                "toc_line_patterns",
            ),
        }

    return _load_cached(ref_dir, "page_headings.json", _parse)


def load_identity_signals(
    ref_dir: Path = DEFAULT_REFERENCE_DIR,
) -> dict[str, tuple[re.Pattern[str], ...]]:
    """Load and compile the labelled-value patterns of the repeat guard from reference/boundary_signals.json."""
    keys = (
        "extra_section_1_patterns",
        "product_label_patterns",
        "identifier_label_patterns",
        "revision_label_patterns",
        "version_label_patterns",
        "company_label_patterns",
    )

    def _parse(data: dict[str, Any], path: Path) -> dict[str, tuple[re.Pattern[str], ...]]:
        return {
            key: _compile_pattern_list(_require_non_empty_str_list(data.get(key), key, path), path, key)
            for key in keys
        }

    return _load_cached(ref_dir, "boundary_signals.json", _parse)


@dataclass(frozen=True)
class UnpunctuatedHeadings:
    """Compiled heading patterns the plain section-heading patterns do not read, and the per-page limit.

    patterns: "SECTION n Title" (one per section number). final_stop_patterns: "n. ALL-CAPS TITLE." with one
    final full stop (one per section number). Both accept only that section's own title vocabulary.
    """

    patterns: tuple[tuple[int, re.Pattern[str]], ...]
    max_per_page: int
    final_stop_patterns: tuple[tuple[int, re.Pattern[str]], ...]
    standard_patterns: tuple[tuple[int, re.Pattern[str]], ...] = ()


def _final_stop_patterns(block: Any, words: dict[int, str], path: Path) -> tuple[str, ...]:
    """Return the "n. ALL-CAPS TITLE." pattern text for sections 1 to 16 from the reference block."""
    if not isinstance(block, dict):
        raise TypeError(f"{path}: 'numbered_caps_final_stop_heading' must be an object")
    chars = _require_non_empty_str_list([block.get("title_chars")], "title_chars", path)[0]
    max_chars = block.get("max_title_chars")
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars <= 0:
        raise ValueError(f"{path}: max_title_chars must be a positive integer")
    return tuple(
        rf"^\s*{n}\.\s+(?=[{chars}]{{2,{max_chars}}}\.?$)(?i:{words[n]})[{chars}]*\.?$" for n in sorted(words)
    )


def load_unpunctuated_headings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> UnpunctuatedHeadings:
    """Build the headings the plain patterns do not read, one pattern per section and form.

    Forms: "SECTION n Title" with no punctuation after the number, and "n. ALL-CAPS TITLE." with a final full
    stop. The words allowed after the number come from whole_sds_page.section_titles in
    reference/boundary_signals.json, so each number accepts only its own section's title vocabulary.
    """

    def _parse(data: dict[str, Any], path: Path) -> UnpunctuatedHeadings:
        titles = (data.get("whole_sds_page") or {}).get("section_titles")
        if not isinstance(titles, dict) or {str(n) for n in range(1, 17)} - set(titles):
            raise ValueError(f"whole_sds_page.section_titles in {path} must hold a title pattern for sections 1 to 16")
        settings = data.get("unpunctuated_section_heading")
        if not isinstance(settings, dict):
            raise TypeError(f"{path}: 'unpunctuated_section_heading' must be an object")
        prefix = _require_non_empty_str_list([settings.get("prefix_pattern")], "prefix_pattern", path)[0]
        max_chars, max_per_page = settings.get("max_title_chars"), settings.get("max_headings_per_page")
        if not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in (max_chars, max_per_page)):
            raise ValueError(f"{path}: max_title_chars and max_headings_per_page must be positive integers")
        numbers = range(1, 17)
        words = {n: _require_non_empty_str_list([titles[str(n)]], f"section_titles.{n}", path)[0] for n in numbers}
        raw = tuple(
            rf"^\s*{prefix}\s+{(r'(?:10|1[Oo])' if n == 10 else str(n))}(?!\d)\s+(?i:{words[n]})[^.!?;]{{0,{max_chars}}}$"
            for n in numbers
        )
        compiled = _compile_pattern_list(raw, path, "unpunctuated_section_heading")
        stop_raw = _final_stop_patterns(data.get("numbered_caps_final_stop_heading"), words, path)
        stop_compiled = _compile_pattern_list(stop_raw, path, "numbered_caps_final_stop_heading")
        std_block = data.get("standard_section_headings") or {}
        std_titles = std_block.get("titles") if isinstance(std_block, dict) else None
        if not isinstance(std_titles, dict) or {str(n) for n in numbers} - set(std_titles):
            raise ValueError(f"standard_section_headings.titles in {path} must hold a title pattern for sections 1 to 16")
        std_raw = tuple(
            rf"^\s*{n}(?!\d)(?P<sep>\.(?!\d)\s*|\s+)(?P<title>(?i:{_require_non_empty_str_list([std_titles[str(n)]], f'standard_section_headings.titles.{n}', path)[0]})(?:\s*(?:\([^.!?;()]+\)|/\s*[^.!?;]+))?)(?P<dot>\.?)\s*$"
            for n in numbers
        )
        std_compiled = _compile_pattern_list(std_raw, path, "standard_section_headings")
        return UnpunctuatedHeadings(
            tuple(zip(numbers, compiled, strict=True)),
            max_per_page,
            tuple(zip(numbers, stop_compiled, strict=True)),
            tuple(zip(numbers, std_compiled, strict=True)),
        )

    return _load_cached(ref_dir, "boundary_signals.json", _parse, cache_tag="unpunctuated_headings")


