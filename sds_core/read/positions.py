"""Locate quotes and as_written values on digital PDF pages as normalized display rectangles."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

from ..extract import fields as f
from .pdf_reader import (
    _PDFIUM_LOCK,
    _build_box_resolved_lines,
    _extract_page_boxes,
    _extract_printed_words,
    _page_visual_info,
    _rects_overlap,
    classify_page,
)
from .table_rows import (
    build_layout_rows,
    build_table_row_entries,
    load_table_row_settings,
)

_Rect = tuple[float, float, float, float]
_TokenItem = tuple[str, _Rect | None, tuple[Any, ...]]


_TM_GARBLED_RE = re.compile(r"[\u2122\u00ae\u00a9\u2120\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffd\ue000-\uf8ff]+")
_LEADING_EDGE_PUNCT = "([{\"'“‘«•·"
_TRAILING_EDGE_PUNCT = ".,;:!?)]}\"'”’»•·"
# A run of dot leaders ("Date:.........May") separates two words; three dots or fewer are left alone.
_DOT_LEADER_RE = re.compile(r"\.{4,}|(?=[.\u2026]{2})\.*\u2026[.\u2026]*")
_DIGIT_COMMA_LETTER_RE = re.compile(r"(?<=\d),(?=[^\W\d_])")
_COLON_DATE_SPLIT_RE = re.compile(
    r"^(?P<prefix>[a-z]*):(?P<date>(?:\d{4}(?P<s1>[/.-])\d{1,2}\3\d{1,2}|\d{1,2}(?P<s2>[/.-])\d{1,2}\4\d{4}))$"
)


def _tokenize_printed_text(text: str) -> tuple[str, ...]:
    """Tokenize printed text preserving intra-token punctuation and value signs (<, >, +, -, %)."""
    cleaned = _TM_GARBLED_RE.sub("", text.lower())
    cleaned = _DOT_LEADER_RE.sub(" ", cleaned)
    cleaned = _DIGIT_COMMA_LETTER_RE.sub(" ", cleaned)
    tokens: list[str] = []
    for raw_tok in cleaned.split():
        tok = raw_tok.lstrip(_LEADING_EDGE_PUNCT).rstrip(_TRAILING_EDGE_PUNCT)
        m = _COLON_DATE_SPLIT_RE.match(tok)
        if m is not None:
            if m.group("prefix"):
                tokens.append(m.group("prefix"))
            tokens.append(m.group("date"))
        elif tok:
            tokens.append(tok)
    return tuple(tokens)


def _visible_crop_box(page: pdfium.PdfPage) -> _Rect:
    """Return unrotated PDF user-space (left, bottom, right, top) visible area (media intersected with crop)."""
    raw = page.get_bbox()
    box = (
        min(float(raw[0]), float(raw[2])),
        min(float(raw[1]), float(raw[3])),
        max(float(raw[0]), float(raw[2])),
        max(float(raw[1]), float(raw[3])),
    )
    if box[2] > box[0] and box[3] > box[1]:
        return box
    w, h = page.get_size()
    if int(page.get_rotation() or 0) % 180 == 90:
        return (0.0, 0.0, float(h), float(w))
    return (0.0, 0.0, float(w), float(h))


def _normalize_rect_to_display(rect: _Rect, crop_box: _Rect, rotation: int) -> list[float]:
    """Convert PDF user-space (left, bottom, right, top) to [x0, y0, x1, y1] fractions as displayed."""
    cx0, cy0, cx1, cy1 = crop_box
    cw = cx1 - cx0
    ch = cy1 - cy0
    if cw <= 0 or ch <= 0:
        return [0.0, 0.0, 0.0, 0.0]

    ix0 = max(cx0, min(cx1, rect[0]))
    iy0 = max(cy0, min(cy1, rect[1]))
    ix1 = max(cx0, min(cx1, rect[2]))
    iy1 = max(cy0, min(cy1, rect[3]))

    def _transform_point(px: float, py: float) -> tuple[float, float]:
        u = (px - cx0) / cw
        v = (cy1 - py) / ch
        rot = rotation % 360
        if rot == 90:
            return (1.0 - v, u)
        if rot == 180:
            return (1.0 - u, 1.0 - v)
        if rot == 270:
            return (v, 1.0 - u)
        return (u, v)

    p1 = _transform_point(ix0, iy1)
    p2 = _transform_point(ix1, iy0)
    return [
        max(0.0, min(1.0, min(p1[0], p2[0]))),
        max(0.0, min(1.0, min(p1[1], p2[1]))),
        max(0.0, min(1.0, max(p1[0], p2[0]))),
        max(0.0, min(1.0, max(p1[1], p2[1]))),
    ]


def _build_printed_tokens(
    words: list[dict[str, Any]],
    boxes: list[dict[str, Any]],
    crop_box: _Rect,
) -> tuple[list[_TokenItem], int, bool]:
    """Build reading-order token stream for visible printed words and boxes."""
    if boxes:
        ordered_lines, box_count, box_unresolved, _ = _build_box_resolved_lines(words, boxes)
        if box_count > 0:
            tokens: list[_TokenItem] = []
            for line_items in ordered_lines:
                for txt, rect, line_key in line_items:
                    if not _rects_overlap(rect, crop_box):
                        continue
                    for tok in _tokenize_printed_text(txt):
                        tokens.append((tok, rect, line_key))
            return tokens, box_count, box_unresolved
    else:
        box_unresolved = False

    tokens = []
    for word in words:
        if not _rects_overlap(word["rect"], crop_box):
            continue
        for tok in _tokenize_printed_text(word["text"]):
            tokens.append((tok, word["rect"], ("printed", word["line_idx"])))
    return tokens, 0, box_unresolved


def _build_table_row_tokens(
    words: list[dict[str, Any]],
    crop_box: _Rect,
    *,
    rotation: int = 0,
) -> list[_TokenItem]:
    """Build token stream matching build_table_rows grouping for visible words."""
    visible_words = [w for w in words if _rects_overlap(w["rect"], crop_box)]
    if not visible_words:
        return []
    if rotation % 360 != 0:
        # Group rows in display orientation while keeping the original unrotated PDF rect for each token.
        display_words: list[dict[str, Any]] = []
        for w in visible_words:
            dx0, dy0, dx1, dy1 = _normalize_rect_to_display(w["rect"], crop_box, rotation)
            # Scale display fractions to a 1000pt canvas so build_table_row_entries tolerances apply uniformly.
            d_rect = (dx0 * 1000.0, (1.0 - dy1) * 1000.0, dx1 * 1000.0, (1.0 - dy0) * 1000.0)
            display_words.append(
                {
                    **w,
                    "orig_rect": w["rect"],
                    "rect": d_rect,
                    "y_mid": (d_rect[1] + d_rect[3]) / 2.0,
                    "x_left": d_rect[0],
                }
            )
        row_entries = build_table_row_entries(display_words)
    else:
        row_entries = build_table_row_entries(visible_words)
    if not row_entries:
        return []
    sep_tokens = _tokenize_printed_text(load_table_row_settings()["cell_separator"])
    tokens: list[_TokenItem] = []
    for row_idx, cell_lists in enumerate(row_entries):
        for c_idx, cell in enumerate(cell_lists):
            if c_idx > 0:
                for s_tok in sep_tokens:
                    tokens.append((s_tok, None, ("sep", row_idx, c_idx)))
            for w in cell:
                orig_rect = w.get("orig_rect", w["rect"])
                for tok in _tokenize_printed_text(w["text"]):
                    tokens.append((tok, orig_rect, ("row", row_idx, w["line_idx"])))
    return tokens


def _build_layout_tokens(words: list[dict[str, Any]], crop_box: _Rect, *, rotation: int) -> list[_TokenItem]:
    """Token stream of the visual lines rebuilt from word positions (unrotated pages, as the checks read them)."""
    if rotation % 360:
        return []
    visible = [w for w in words if _rects_overlap(w["rect"], crop_box)]
    return [
        (tok, w["rect"], ("layout", row_idx))
        for row_idx, row in enumerate(build_layout_rows(visible))
        for w in row
        for tok in _tokenize_printed_text(w["text"])
    ]


def _extract_page_data(page: pdfium.PdfPage, form_env: Any) -> dict[str, Any]:
    """Extract normalized page token streams if the page is a valid digital text page."""
    crop_box = _visible_crop_box(page)
    rotation = int(page.get_rotation() or 0)
    textpage = page.get_textpage()
    try:
        raw_text = textpage.get_text_range()
        boxes = _extract_page_boxes(page, form_env)
        words = _extract_printed_words(textpage)
    finally:
        textpage.close()

    printed_tokens, box_count, box_unresolved = _build_printed_tokens(words, boxes, crop_box)
    resolved_text = " ".join(tok for tok, _, _ in printed_tokens) if (boxes and box_count > 0) else raw_text
    image_count, image_ratio, invisible_ratio = _page_visual_info(page)
    page_type = classify_page(resolved_text, image_count, image_ratio, invisible_ratio)
    if page_type == "scan" or not printed_tokens:
        return {"is_text": False, "crop_box": crop_box, "rotation": rotation, "printed_tokens": [], "row_tokens": []}

    row_tokens: list[_TokenItem] = []
    layout_tokens: list[_TokenItem] = []
    if not box_count and not box_unresolved:
        row_tokens = _build_table_row_tokens(words, crop_box, rotation=rotation)
        layout_tokens = _build_layout_tokens(words, crop_box, rotation=rotation)

    return {
        "is_text": True,
        "crop_box": crop_box,
        "rotation": rotation,
        "printed_tokens": printed_tokens,
        "row_tokens": row_tokens,
        "layout_tokens": layout_tokens,
    }


def _read_single_page_data(pdf_path: str | Path, page_number: int) -> dict[str, Any] | None:
    """Open pdf_path once and return extracted page data for 1-based page_number."""
    path = Path(pdf_path)
    if page_number < 1 or not path.is_file():
        return None
    with _PDFIUM_LOCK:
        try:
            doc = pdfium.PdfDocument(str(path))
        except (pdfium.PdfiumError, OSError, ValueError):
            return None
        try:
            if hasattr(doc, "init_forms"):
                doc.init_forms()
            form_env = getattr(doc, "formenv", None)
            if page_number > len(doc):
                return None
            page = doc[page_number - 1]
            try:
                return _extract_page_data(page, form_env)
            finally:
                page.close()
        finally:
            doc.close()


def build_page_word_tokens(pdf_path: str | Path, page_number: int) -> list[_TokenItem]:
    """Return the visible word-by-word token stream for a 1-based PDF page."""
    data = _read_single_page_data(pdf_path, page_number)
    return data["printed_tokens"] if data is not None else []


def build_page_table_row_tokens(pdf_path: str | Path, page_number: int) -> list[_TokenItem]:
    """Return the visible rebuilt table-row token stream for a 1-based PDF page."""
    data = _read_single_page_data(pdf_path, page_number)
    return data["row_tokens"] if data is not None else []


def _find_contiguous_matches(needle: tuple[str, ...], haystack: list[_TokenItem]) -> list[int]:
    """Return all start indices (including overlapping) where needle matches haystack whole tokens."""
    n = len(needle)
    if n == 0 or n > len(haystack):
        return []
    first = needle[0]
    return [
        idx
        for idx in range(len(haystack) - n + 1)
        if haystack[idx][0] == first and tuple(t[0] for t in haystack[idx : idx + n]) == needle
    ]


def _group_line_rects(
    slice_items: list[_TokenItem],
    crop_box: _Rect,
    rotation: int,
    *,
    already_normalized: bool = False,
) -> list[list[float]]:
    """Group token rectangles by printed line key and convert to display coordinates."""
    grouped: dict[tuple[Any, ...], _Rect] = {}
    order: list[tuple[Any, ...]] = []
    for _, rect, line_key in slice_items:
        if rect is None:
            continue
        if line_key not in grouped:
            grouped[line_key] = rect
            order.append(line_key)
        else:
            prev = grouped[line_key]
            grouped[line_key] = (
                min(prev[0], rect[0]),
                min(prev[1], rect[1]),
                max(prev[2], rect[2]),
                max(prev[3], rect[3]),
            )
    if already_normalized:
        return [list(grouped[k]) for k in order]
    return [_normalize_rect_to_display(grouped[k], crop_box, rotation) for k in order]


def _locate_on_page(
    page_data: dict[str, Any],
    quote: str,
    as_written: str | None,
) -> tuple[str, list[dict[str, Any]]]:
    """Locate all occurrences of quote (and optional as_written) on one extracted page."""
    if not page_data["is_text"]:
        return "not_found", []
    quote_tokens = _tokenize_printed_text(quote)
    if not quote_tokens:
        return "not_found", []

    stream = page_data["printed_tokens"]
    starts = _find_contiguous_matches(quote_tokens, stream)
    if not starts and page_data["row_tokens"]:
        stream = page_data["row_tokens"]
        starts = _find_contiguous_matches(quote_tokens, stream)
    if not starts and page_data.get("layout_tokens"):
        stream = page_data["layout_tokens"]
        starts = _find_contiguous_matches(quote_tokens, stream)
    if not starts:
        return "not_found", []

    val_tokens = _tokenize_printed_text(as_written) if as_written else ()
    val_offsets: list[int] = []
    if val_tokens and len(val_tokens) <= len(quote_tokens):
        val_offsets = [
            off
            for off in range(len(quote_tokens) - len(val_tokens) + 1)
            if quote_tokens[off : off + len(val_tokens)] == val_tokens
        ]

    crop_box: _Rect = page_data["crop_box"]
    rotation: int = page_data["rotation"]
    already_normalized = bool(page_data.get("already_normalized"))
    q_len = len(quote_tokens)
    places: list[dict[str, Any]] = []
    for start in starts:
        q_slice = stream[start : start + q_len]
        q_rects = _group_line_rects(q_slice, crop_box, rotation, already_normalized=already_normalized)
        v_rects: list[list[float]] = []
        for off in val_offsets:
            v_slice = q_slice[off : off + len(val_tokens)]
            v_rects.extend(_group_line_rects(v_slice, crop_box, rotation, already_normalized=already_normalized))
        places.append({"quote_rects": q_rects, "value_rects": v_rects})

    status = "found" if len(places) == 1 else "several"
    return status, places


def locate_quotes(
    pdf_path: str | Path,
    queries: Sequence[tuple[int, str, str | None]],
) -> list[dict[str, Any]]:
    """Locate each (page, quote, as_written) query on a PDF page, opening the file once."""
    path = Path(pdf_path)
    if not queries:
        return []
    if not path.is_file():
        return [{"status": "not_found", "page": p, "places": []} for p, _, _ in queries]

    page_cache: dict[int, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []

    with _PDFIUM_LOCK:
        try:
            doc = pdfium.PdfDocument(str(path))
        except (pdfium.PdfiumError, OSError, ValueError):
            return [{"status": "not_found", "page": p, "places": []} for p, _, _ in queries]
        try:
            if hasattr(doc, "init_forms"):
                doc.init_forms()
            form_env = getattr(doc, "formenv", None)
            page_count = len(doc)
            for page_num, quote, as_written in queries:
                if page_num < 1 or page_num > page_count:
                    results.append({"status": "not_found", "page": page_num, "places": []})
                    continue
                if page_num not in page_cache:
                    page = doc[page_num - 1]
                    try:
                        page_cache[page_num] = _extract_page_data(page, form_env)
                    finally:
                        page.close()
                status, places = _locate_on_page(page_cache[page_num], quote, as_written)
                results.append({"status": status, "page": page_num, "places": places})
        except (pdfium.PdfiumError, OSError, ValueError):
            while len(results) < len(queries):
                p = queries[len(results)][0]
                results.append({"status": "not_found", "page": p, "places": []})
        finally:
            doc.close()

    return results


def _walk_record_quotes(
    obj: Any,
    path: str,
    out: list[tuple[str, int, str, str | None]],
) -> None:
    """Recursively collect (field_path, page, quote, as_written) for every Value in obj."""
    if isinstance(obj, f.Value):
        if obj.quote and obj.quote.strip() and isinstance(obj.page, int) and not isinstance(obj.page, bool):
            out.append((path, obj.page, obj.quote, obj.as_written))
        return
    if isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _walk_record_quotes(item, f"{path}[{idx}]", out)
        return
    if is_dataclass(obj) and not isinstance(obj, type):
        # Wrapper entries (e.g. Number, JurisdictionEvidence) store their Value in .value under the item path.
        if hasattr(obj, "value") and isinstance(obj.value, f.Value):
            _walk_record_quotes(obj.value, path, out)
            return
        for fld in fields(obj):
            child_path = f"{path}.{fld.name}" if path else fld.name
            _walk_record_quotes(getattr(obj, fld.name), child_path, out)


def locate_record_positions(
    pdf_path: str | Path,
    record: Any,
    *,
    physical_page_map: dict[int, int] | None = None,
) -> list[dict[str, Any]]:
    """Locate every quoted Value in record on pdf_path using physical_page_map."""
    collected: list[tuple[str, int, str, str | None]] = []
    _walk_record_quotes(record, "", collected)
    if not collected:
        return []
    queries: list[tuple[int, str, str | None]] = []
    for _, val_page, quote, as_written in collected:
        phys_page = physical_page_map.get(val_page, 0) if physical_page_map is not None else val_page
        queries.append((phys_page, quote, as_written))
    located = locate_quotes(pdf_path, queries)
    return [
        {
            "field": field_path,
            "page": loc["page"],
            "status": loc["status"],
            "places": loc["places"],
        }
        for (field_path, _, _, _), loc in zip(collected, located, strict=True)
    ]
