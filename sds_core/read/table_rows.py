"""Rebuild printed table rows whose cells the PDF text layer puts on separate lines.

The page text itself is never changed. Rebuilt rows travel beside it, so page
boundaries, SDS evidence and kit detection read exactly what they read before.
"""

from __future__ import annotations

import json
import statistics
from functools import lru_cache
from typing import Any, Self

from ..reference import DEFAULT_REFERENCE_DIR


@lru_cache(maxsize=1)
def load_table_row_settings() -> dict[str, Any]:
    """Load row rebuilding settings from reference/table_rows.json."""
    path = DEFAULT_REFERENCE_DIR / "table_rows.json"
    return json.loads(path.read_text(encoding="utf-8"))


class PageText(str):
    """Page text that also carries what word positions showed about the same page."""

    rows: str
    column_conflicts: tuple[str, ...]
    rotation: int
    image_unchecked: bool
    layout: str
    hidden: str

    def __new__(
        cls,
        text: str,
        rows: str = "",
        column_conflicts: tuple[str, ...] = (),
        rotation: int = 0,
        image_unchecked: bool = False,
        layout: str = "",
        hidden: str = "",
    ) -> Self:
        obj = super().__new__(cls, text)
        obj.rows = rows
        obj.column_conflicts = column_conflicts
        obj.rotation = rotation
        obj.image_unchecked = image_unchecked
        obj.layout = layout
        obj.hidden = hidden
        return obj


def rows_of(text: str) -> str:
    """Return the rebuilt rows carried by a page text, or an empty string."""
    return getattr(text, "rows", "")


def layout_of(text: str) -> str:
    """Return the lines rebuilt from word positions that a page text carries, or an empty string."""
    return getattr(text, "layout", "")


def build_layout_rows(words: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Return every printed word grouped into visual lines, top to bottom and left to right."""
    if not words:
        return []
    height = statistics.median(w["rect"][3] - w["rect"][1] for w in words)
    rows = group_rows(words, height * load_table_row_settings()["row_tolerance_ratio"])
    return [sorted(row, key=lambda w: w["x_left"]) for row in rows]


def build_layout_text(words: list[dict[str, Any]]) -> str:
    """Return the page's words as visual lines, for text layers stored out of reading order."""
    return "\n".join(" ".join(w["text"] for w in row) for row in build_layout_rows(words))


def model_text(text: str, rows: str | None = None) -> str:
    """Return page text for a model: unchanged, or followed by its rebuilt rows."""
    block = rows_of(text) if rows is None else rows
    if not block:
        return str(text)
    return f"{text}\n{load_table_row_settings()['block_header']}\n{block}"


def group_rows(words: list[dict[str, Any]], tolerance: float) -> list[list[dict[str, Any]]]:
    """Group words whose vertical centres match, top of page first."""
    rows: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda w: -w["y_mid"]):
        if rows and abs(rows[-1][0]["y_mid"] - word["y_mid"]) <= tolerance:
            rows[-1].append(word)
        else:
            rows.append([word])
    return rows


def split_cell_words(row: list[dict[str, Any]], min_gap: float) -> list[list[dict[str, Any]]]:
    """Split one visual row into cells, left to right, at wide horizontal gaps."""
    ordered = sorted(row, key=lambda w: w["x_left"])
    cells = [[ordered[0]]]
    right = ordered[0]["rect"][2]
    for word in ordered[1:]:
        if word["x_left"] - right > min_gap:
            cells.append([])
        cells[-1].append(word)
        right = max(right, word["rect"][2])
    return cells


def build_table_row_entries(words: list[dict[str, Any]]) -> list[list[list[dict[str, Any]]]]:
    """Return visual rows as lists of cells (each cell a list of word dicts) for multi-line table rows."""
    if not words:
        return []
    settings = load_table_row_settings()
    height = statistics.median(w["rect"][3] - w["rect"][1] for w in words)
    rows_out: list[list[list[dict[str, Any]]]] = []
    for row in group_rows(words, height * settings["row_tolerance_ratio"]):
        if len({w["line_idx"] for w in row}) < 2:
            continue
        cell_lists = split_cell_words(row, height * settings["cell_gap_ratio"])
        if len(cell_lists) < 2:
            continue
        if max(len(" ".join(w["text"] for w in cell)) for cell in cell_lists) > settings["max_cell_chars"]:
            continue
        rows_out.append(cell_lists)
    return rows_out


def build_table_rows(words: list[dict[str, Any]]) -> str:
    """Return one line per visual row that has several cells on several text lines.

    words are dicts with text, rect (left, bottom, right, top), y_mid, x_left and line_idx.
    Rows with a long cell are left out: they are columns of prose, not table cells.
    """
    row_entries = build_table_row_entries(words)
    if not row_entries:
        return ""
    settings = load_table_row_settings()
    sep = settings["cell_separator"]
    return "\n".join(
        sep.join(" ".join(w["text"] for w in cell) for cell in cell_lists)
        for cell_lists in row_entries
    )
