"""Find labelled lines whose label and value may belong to different columns.

The text layer can print "label value" on one line although the label and the value were
drawn in different columns. Word positions show this. Covers every field, dates included.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from ..reference import (
    DEFAULT_REFERENCE_DIR,
    load_column_ignored_lines,
    load_date_label_tiers,
    load_reviewed_date_pattern,
)
from .table_rows import group_rows, split_cell_words


@dataclass(frozen=True)
class _Cell:
    """One block of words on a visual row."""

    text: str
    left: float
    right: float
    y_mid: float
    row: int = 0


@lru_cache(maxsize=1)
def _settings() -> dict[str, Any]:
    """Load reference/date_columns.json."""
    return json.loads((DEFAULT_REFERENCE_DIR / "date_columns.json").read_text(encoding="utf-8"))


def _is_label(cell: _Cell) -> bool:
    """Return True for a cell that is only a label: it ends with a colon or is a date label."""
    text = " ".join(cell.text.split())
    if text.endswith(tuple(_settings()["label_endings"])):
        return True
    patterns = (*load_date_label_tiers()[:4], load_reviewed_date_pattern())
    for pat in patterns:
        match = pat.search(text.lower())
        if match is not None and not text[match.end():].strip(" :"):
            return True
    return False


def _overlaps(a: _Cell, b: _Cell) -> bool:
    return min(a.right, b.right) > max(a.left, b.left)


def _cells(words: list[dict[str, Any]], height: float) -> list[list[_Cell]]:
    """Return the page's visual rows, each split into cells."""
    rows: list[list[_Cell]] = []
    for row_no, row in enumerate(group_rows(words, height * 0.5)):
        rows.append(
            [
                _Cell(
                    " ".join(w["text"] for w in group),
                    group[0]["x_left"],
                    max(w["rect"][2] for w in group),
                    group[0]["y_mid"],
                    row_no,
                )
                for group in split_cell_words(row, height * _settings()["wide_gap_ratio"])
            ]
        )
    return rows


def _has_value_beside(cell: _Cell, cells: list[_Cell], height: float) -> bool:
    """Return True if cell's immediate right neighbour on the same row is a non-label within beside_gap_ratio."""
    right_mates = [mate for mate in cells if mate.row == cell.row and mate is not cell and mate.left > cell.left]
    if not right_mates:
        return False
    nearest = min(right_mates, key=lambda m: m.left)
    return not _is_label(nearest) and (nearest.left - cell.right) <= height * _settings()["beside_gap_ratio"]


def _label_above_value(label: _Cell, value: _Cell, cells: list[_Cell], height: float) -> bool:
    """Return True if another label without its own value sits just above the value, outside the label's column."""
    reach = height * _settings()["max_vertical_ratio"]
    return any(
        0 < other.y_mid - value.y_mid <= reach
        and _overlaps(other, value)
        and not _overlaps(other, label)
        and _is_label(other)
        and not _has_value_beside(other, cells, height)
        for other in cells
        if other is not label and other is not value
    )


def _nearest_below(label: _Cell, value: _Cell, cells: list[_Cell], height: float) -> _Cell | None:
    """Return the closest cell below the label, within reach, in the label's column."""
    reach = height * _settings()["max_vertical_ratio"]
    below = [
        other
        for other in cells
        if other is not label and other is not value and 0 < label.y_mid - other.y_mid <= reach and _overlaps(other, label)
    ]
    return max(below, key=lambda c: c.y_mid, default=None)


def _is_ignored_line(cell: _Cell) -> bool:
    """Return True for a numbered heading or a page counter: never the value of the label above it."""
    text = " ".join(cell.text.split())
    return any(pat.search(text) for pat in load_column_ignored_lines())


def _short_line_below_label(label: _Cell, value: _Cell, cells: list[_Cell], alone: set[int], height: float) -> bool:
    """Return True if the nearest cell below the label is a lone short line aligned with it that could be its value."""
    cfg = _settings()
    other = _nearest_below(label, value, cells, height)
    return (
        other is not None
        and not _overlaps(other, value)
        and not _is_label(other)
        and id(other) in alone
        and len(other.text) <= cfg["max_value_chars"]
        and abs(other.left - label.left) <= height * cfg["aligned_ratio"]
        and other.text != value.text
        and not _is_ignored_line(other)
    )


def _competes(label: _Cell, value: _Cell, cells: list[_Cell], alone: set[int], height: float) -> bool:
    """Return True if the value's column or the label's column suggests another pairing."""
    return _label_above_value(label, value, cells, height) or _short_line_below_label(label, value, cells, alone, height)


def _neighbour(cell: _Cell, away: _Cell, rows: list[list[_Cell]], step: int, reach: float) -> _Cell | None:
    """Return the nearest cell above (step -1) or below (step 1) in cell's column, outside away's column."""
    for no in range(cell.row + step, len(rows) if step > 0 else -1, step):
        for other in rows[no]:
            if abs(other.y_mid - cell.y_mid) > reach:
                return None
            if _overlaps(other, cell) and not _overlaps(other, away):
                return other
    return None


def _has_partner(cell: _Cell, away: _Cell, rows: list[list[_Cell]]) -> bool:
    """Return True if cell's row has another cell in away's column."""
    return any(o is not cell and _overlaps(o, away) and not _overlaps(o, cell) for o in rows[cell.row])


def _is_orphan(cell: _Cell, away: _Cell, rows: list[list[_Cell]], step: int, reach: float) -> bool:
    """Return True if cell has no partner in away's column and does not continue a row that has one."""
    if _has_partner(cell, away, rows):
        return False
    before = _neighbour(cell, away, rows, step, reach)
    return before is None or not _has_partner(before, away, rows)


def _short_orphan(cell: _Cell | None, away: _Cell, rows: list[list[_Cell]], step: int, reach: float) -> bool:
    """Return True for a label-sized cell alone on its row that has no partner in away's column."""
    return (
        cell is not None
        and len(cell.text) <= _settings()["max_label_chars"]
        and len(rows[cell.row]) == 1
        and _is_orphan(cell, away, rows, step, reach)
    )


def _same_column(a: _Cell, b: _Cell, height: float) -> bool:
    """Return True when left edges, right edges, or centres are within aligned_ratio * height."""
    tol = height * _settings()["aligned_ratio"]
    a_mid = (a.left + a.right) / 2.0
    b_mid = (b.left + b.right) / 2.0
    return abs(a.left - b.left) <= tol or abs(a.right - b.right) <= tol or abs(a_mid - b_mid) <= tol


def _is_hanging_indent(value: _Cell, near_value: _Cell, step: int, height: float) -> bool:
    """Return True when a colon-prefixed value wraps onto an indented line immediately below."""
    if step != 1 or near_value.row != value.row + 1:
        return False
    cfg = _settings()
    if not value.text.lstrip().startswith(tuple(cfg["label_endings"])):
        return False
    return near_value.left > value.left and 0 < value.y_mid - near_value.y_mid <= height * cfg["hanging_indent_ratio"]


def _same_step(near_value: _Cell, near_label: _Cell, value: _Cell, label: _Cell, height: float) -> bool:
    """Return True if both orphan cells sit about the same distance from their rows: one shifted row."""
    gap_value = abs(near_value.y_mid - value.y_mid)
    gap_label = abs(near_label.y_mid - label.y_mid)
    return abs(gap_value - gap_label) <= height * _settings()["same_step_ratio"]


def _structure_conflicts(rows: list[list[_Cell]], height: float) -> list[str]:
    """Return values of short two-cell lines whose neighbouring cells look shifted by one row.

    Needs no colon. The value's column has an orphan label-sized cell on one side and the
    label's column has one on the other side (mode "crossed"); mode "orphan" needs only the
    first. Sentences and wide tables do not count: only two-cell rows with a short label.
    """
    cfg = _settings()
    reach = height * cfg["max_vertical_ratio"]
    limit = cfg["max_label_chars"]
    crossed = cfg["structure_mode"] == "crossed"
    found: list[str] = []
    for row in rows:
        if len(row) != 2:
            continue
        for label, value in (row, row[::-1]):
            if len(label.text) > limit or len(value.text) > cfg["max_value_chars"] + limit:
                continue
            for step in (-1, 1):
                near_value = _neighbour(value, label, rows, step, reach)
                if (
                    not _short_orphan(near_value, label, rows, step, reach)
                    or not _same_column(near_value, value, height)
                    or _is_hanging_indent(value, near_value, step, height)
                ):
                    continue
                near_label = _neighbour(label, value, rows, -step, reach)
                shifted = (
                    _short_orphan(near_label, value, rows, -step, reach)
                    and _same_column(near_label, label, height)
                    and not _is_hanging_indent(label, near_label, -step, height)
                    and _same_step(near_value, near_label, value, label, height)
                )
                if shifted or not crossed:
                    found.append(value.text)
    return found


def find_column_conflicts(words: list[dict[str, Any]]) -> list[str]:
    """Return printed values on a page whose pairing with the label on their line is in doubt."""
    if not words:
        return []
    height = statistics.median(w["rect"][3] - w["rect"][1] for w in words)
    rows = _cells(words, height)
    cells = [cell for row in rows for cell in row]
    # A cell alone on its row cannot be the label of a row that has its own value.
    alone = {id(row[0]) for row in rows if len(row) == 1}
    found: list[str] = []
    for row in rows:
        labels = [c for c in row if _is_label(c)]
        for value in row:
            if _is_label(value) or not labels:
                continue
            nearest = min(labels, key=lambda c: abs(c.left - value.left))
            if _competes(nearest, value, cells, alone, height):
                found.append(value.text)
    found += _structure_conflicts(rows, height)
    return list(dict.fromkeys(found))
