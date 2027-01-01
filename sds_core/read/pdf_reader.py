"""Read PDF pages, classify page types, and render page PNGs on request."""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import ctypes
import io
import json
import threading
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image

from ..reference import load_max_pages_per_file
from .date_columns import find_column_conflicts
from .hidden_text import find_hidden_text
from .table_rows import build_layout_text, build_table_rows

MIN_TEXT_CHARS = 50
MAX_SCAN_TEXT_CHARS = 10
MIN_IMAGE_COVERAGE_FOR_SCAN = 0.50
HIGH_IMAGE_COVERAGE = 0.75
MIN_TEXT_CHARS_WITH_LARGE_IMAGE = 150
MIN_INVISIBLE_TEXT_RATIO = 0.50
MAX_GARBLED_RATIO = 0.15
DEFAULT_RENDER_SCALE = 2.0

THRESHOLDS: dict[str, int | float] = {
    "MIN_TEXT_CHARS": MIN_TEXT_CHARS,
    "MAX_SCAN_TEXT_CHARS": MAX_SCAN_TEXT_CHARS,
    "MIN_IMAGE_COVERAGE_FOR_SCAN": MIN_IMAGE_COVERAGE_FOR_SCAN,
    "HIGH_IMAGE_COVERAGE": HIGH_IMAGE_COVERAGE,
    "MIN_TEXT_CHARS_WITH_LARGE_IMAGE": MIN_TEXT_CHARS_WITH_LARGE_IMAGE,
    "MIN_INVISIBLE_TEXT_RATIO": MIN_INVISIBLE_TEXT_RATIO,
    "MAX_GARBLED_RATIO": MAX_GARBLED_RATIO,
    "DEFAULT_RENDER_SCALE": DEFAULT_RENDER_SCALE,
}

# pypdfium2 is not thread-safe; serialize all PDFium operations.
_PDFIUM_LOCK = threading.Lock()

_INVISIBLE_ANNOT_FLAGS = (
    pdfium_c.FPDF_ANNOT_FLAG_HIDDEN
    | pdfium_c.FPDF_ANNOT_FLAG_INVISIBLE
    | pdfium_c.FPDF_ANNOT_FLAG_NOVIEW
)
_IGNORED_ANNOT_SUBTYPES = frozenset({
    pdfium_c.FPDF_ANNOT_LINK,
    pdfium_c.FPDF_ANNOT_HIGHLIGHT,
    pdfium_c.FPDF_ANNOT_UNDERLINE,
    pdfium_c.FPDF_ANNOT_SQUIGGLY,
    pdfium_c.FPDF_ANNOT_STRIKEOUT,
    pdfium_c.FPDF_ANNOT_POPUP,
    pdfium_c.FPDF_ANNOT_CARET,
})
_TEXT_BOX_SUBTYPES = frozenset({
    pdfium_c.FPDF_ANNOT_WIDGET,
    pdfium_c.FPDF_ANNOT_FREETEXT,
    pdfium_c.FPDF_ANNOT_TEXT,
})
_OPAQUE_BOX_SUBTYPES = frozenset({
    pdfium_c.FPDF_ANNOT_SQUARE,
    pdfium_c.FPDF_ANNOT_CIRCLE,
    pdfium_c.FPDF_ANNOT_STAMP,
    pdfium_c.FPDF_ANNOT_REDACT,
    pdfium_c.FPDF_ANNOT_POLYGON,
    pdfium_c.FPDF_ANNOT_INK,
})
_NON_TEXT_WIDGET_TYPES = frozenset({
    pdfium_c.FPDF_FORMFIELD_CHECKBOX,
    pdfium_c.FPDF_FORMFIELD_RADIOBUTTON,
    pdfium_c.FPDF_FORMFIELD_PUSHBUTTON,
    pdfium_c.FPDF_FORMFIELD_SIGNATURE,
})


def _read_pdfium_utf16(getter: Any, *args: Any) -> str:
    """Call a PDFium UTF-16LE buffer-filling getter and return the decoded string."""
    needed = getter(*args, None, 0)
    if not needed or needed <= 2:
        return ""
    buf = ctypes.create_string_buffer(needed)
    getter(*args, ctypes.cast(buf, ctypes.POINTER(pdfium_c.FPDF_WCHAR)), needed)
    return buf.raw[: max(0, needed - 2)].decode("utf-16-le", errors="replace").strip()


def _annot_has_opaque_fill(annot: Any, subtype: int) -> bool:
    """Return True if an annotation is a stamp/redaction or has non-zero interior alpha."""
    if subtype in (pdfium_c.FPDF_ANNOT_STAMP, pdfium_c.FPDF_ANNOT_REDACT):
        return True
    r, g, b, a = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
    # Color type 1 = InteriorColor
    if pdfium_c.FPDFAnnot_GetColor(annot, 1, ctypes.byref(r), ctypes.byref(g), ctypes.byref(b), ctypes.byref(a)):
        return int(a.value) > 0
    return False


def _extract_page_boxes(page: pdfium.PdfPage, form_env: Any) -> list[dict[str, Any]]:
    """Return visible form boxes, free-text notes, and opaque boxes on page."""
    count = pdfium_c.FPDFPage_GetAnnotCount(page.raw)
    if count <= 0:
        return []
    boxes: list[dict[str, Any]] = []
    form_raw = form_env.raw if form_env is not None else None

    for idx in range(count):
        annot = pdfium_c.FPDFPage_GetAnnot(page.raw, idx)
        if not annot:
            continue
        try:
            flags = pdfium_c.FPDFAnnot_GetFlags(annot)
            if flags & _INVISIBLE_ANNOT_FLAGS:
                continue
            subtype = pdfium_c.FPDFAnnot_GetSubtype(annot)
            if subtype in _IGNORED_ANNOT_SUBTYPES:
                continue

            rect = pdfium_c.FS_RECTF()
            if not pdfium_c.FPDFAnnot_GetRect(annot, ctypes.byref(rect)):
                continue
            bbox = (
                min(float(rect.left), float(rect.right)),
                min(float(rect.bottom), float(rect.top)),
                max(float(rect.left), float(rect.right)),
                max(float(rect.bottom), float(rect.top)),
            )

            value = ""
            undrawn_reason: str | None = None
            if subtype == pdfium_c.FPDF_ANNOT_WIDGET:
                ftype = pdfium_c.FPDFAnnot_GetFormFieldType(form_raw, annot) if form_raw is not None else pdfium_c.FPDF_FORMFIELD_UNKNOWN
                fflags = pdfium_c.FPDFAnnot_GetFormFieldFlags(form_raw, annot) if form_raw is not None else 0
                raw_val = _read_pdfium_utf16(pdfium_c.FPDFAnnot_GetFormFieldValue, form_raw, annot) if form_raw is not None else ""
                if not raw_val:
                    raw_val = _read_pdfium_utf16(pdfium_c.FPDFAnnot_GetStringValue, annot, b"V\0")
                if ftype in _NON_TEXT_WIDGET_TYPES:
                    value = ""
                elif ftype == pdfium_c.FPDF_FORMFIELD_TEXTFIELD and (fflags & pdfium_c.FPDF_FORMFLAG_TEXT_PASSWORD):
                    value = ""
                    if raw_val:
                        undrawn_reason = "password_field_masked"
                else:
                    value = raw_val
            elif subtype == pdfium_c.FPDF_ANNOT_FREETEXT:
                value = _read_pdfium_utf16(pdfium_c.FPDFAnnot_GetStringValue, annot, b"Contents\0")
            elif subtype == pdfium_c.FPDF_ANNOT_TEXT:
                note_txt = _read_pdfium_utf16(pdfium_c.FPDFAnnot_GetStringValue, annot, b"Contents\0")
                if note_txt:
                    undrawn_reason = "undrawn_sticky_note"
            elif subtype in _OPAQUE_BOX_SUBTYPES:
                note_txt = _read_pdfium_utf16(pdfium_c.FPDFAnnot_GetStringValue, annot, b"Contents\0")
                if note_txt:
                    undrawn_reason = "undrawn_popup_note"
            else:
                continue

            is_opaque = _annot_has_opaque_fill(annot, subtype)
            if subtype in _OPAQUE_BOX_SUBTYPES and not is_opaque and not value and not undrawn_reason:
                continue

            boxes.append(
                {
                    "subtype": subtype,
                    "rect": bbox,
                    "value": value,
                    "is_opaque": is_opaque,
                    "undrawn_reason": undrawn_reason,
                }
            )
        finally:
            pdfium_c.FPDFPage_CloseAnnot(annot)
    return boxes


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    """Return True if two (left, bottom, right, top) boxes intersect with positive area."""
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _extract_printed_words(textpage: pdfium.PdfTextPage) -> list[dict[str, Any]]:
    """Extract non-whitespace words with character boxes grouped by line."""
    n_chars = pdfium_c.FPDFText_CountChars(textpage.raw)
    if n_chars <= 0:
        return []

    words: list[dict[str, Any]] = []
    cur_chars: list[dict[str, Any]] = []
    line_idx = 0

    def _flush_word() -> None:
        if not cur_chars:
            return
        w_text = "".join(c["ch"] for c in cur_chars)
        w_rect = (
            min(c["rect"][0] for c in cur_chars),
            min(c["rect"][1] for c in cur_chars),
            max(c["rect"][2] for c in cur_chars),
            max(c["rect"][3] for c in cur_chars),
        )
        words.append(
            {
                "text": w_text,
                "rect": w_rect,
                "chars": list(cur_chars),
                "line_idx": line_idx,
                "y_mid": (w_rect[1] + w_rect[3]) / 2.0,
                "x_left": w_rect[0],
            }
        )
        cur_chars.clear()

    left = ctypes.c_double()
    right = ctypes.c_double()
    bottom = ctypes.c_double()
    top = ctypes.c_double()

    for idx in range(n_chars):
        code = pdfium_c.FPDFText_GetUnicode(textpage.raw, idx)
        if code <= 0:
            continue
        ch = chr(code)
        if ch in ("\r", "\n"):
            _flush_word()
            if ch == "\n":
                line_idx += 1
            continue
        if ch.isspace():
            _flush_word()
            continue
        ok = pdfium_c.FPDFText_GetCharBox(
            textpage.raw, idx, ctypes.byref(left), ctypes.byref(right), ctypes.byref(bottom), ctypes.byref(top)
        )
        c_rect = (float(left.value), float(bottom.value), float(right.value), float(top.value)) if ok else (0.0, 0.0, 0.0, 0.0)
        cur_chars.append({"ch": ch, "rect": c_rect})

    _flush_word()
    return words


def _analyze_page_boxes(
    words: list[dict[str, Any]],
    boxes: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute covered printed word indices, inline boxes, blank boxes, and overlap reasons."""
    unresolved_reasons: list[str] = []
    covered_word_ids: set[int] = set()
    inline_boxes: dict[int, list[tuple[float, str, tuple[float, float, float, float]]]] = {}
    blank_boxes: list[tuple[float, float, str, tuple[float, float, float, float]]] = []
    box_count = 0

    # Check overlapping boxes with each other.
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if _rects_overlap(boxes[i]["rect"], boxes[j]["rect"]) and (boxes[i]["value"] or boxes[j]["value"]):
                unresolved_reasons.append("overlapping_boxes")

    for box in boxes:
        if box.get("undrawn_reason"):
            unresolved_reasons.append(str(box["undrawn_reason"]))
        rect = box["rect"]
        val = box["value"]
        overlapping_word_indices: list[int] = []
        partial = False

        for w_idx, word in enumerate(words):
            if not _rects_overlap(word["rect"], rect):
                continue
            overlapping_word_indices.append(w_idx)
            char_hits = [_rects_overlap(c["rect"], rect) for c in word["chars"]]
            if any(char_hits) and not all(char_hits):
                partial = True

        if partial:
            unresolved_reasons.append("partial_overlap")
        elif overlapping_word_indices and not val:
            if box["subtype"] in _TEXT_BOX_SUBTYPES:
                unresolved_reasons.append("box_over_text_without_value")
            else:
                unresolved_reasons.append("opaque_box_hides_text")
        elif val:
            box_count += 1
            if overlapping_word_indices:
                for w_idx in overlapping_word_indices:
                    covered_word_ids.add(w_idx)
                target_line = words[overlapping_word_indices[0]]["line_idx"]
                inline_boxes.setdefault(target_line, []).append((rect[0], val, rect))
            else:
                y_mid = (rect[1] + rect[3]) / 2.0
                blank_boxes.append((y_mid, rect[0], val, rect))

    return {
        "covered_word_ids": covered_word_ids,
        "inline_boxes": inline_boxes,
        "blank_boxes": blank_boxes,
        "box_count": box_count,
        "unresolved_reasons": unresolved_reasons,
    }


def _build_box_resolved_lines(
    words: list[dict[str, Any]],
    boxes: list[dict[str, Any]],
) -> tuple[list[list[tuple[str, tuple[float, float, float, float], tuple[Any, ...]]]], int, bool, list[str]]:
    """Resolve printed words and boxes into ordered lines of (text, rect, line_key) items."""
    analysis = _analyze_page_boxes(words, boxes)
    covered_word_ids: set[int] = analysis["covered_word_ids"]
    inline_boxes = analysis["inline_boxes"]
    blank_boxes = analysis["blank_boxes"]
    box_count: int = analysis["box_count"]
    unresolved_reasons: list[str] = analysis["unresolved_reasons"]
    deduped_reasons = list(dict.fromkeys(unresolved_reasons))

    if box_count == 0:
        return [], 0, bool(unresolved_reasons), deduped_reasons

    # Preserve exact textpage line_idx reading order for all printed lines.
    lines_by_idx: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    for w_idx, word in enumerate(words):
        lines_by_idx.setdefault(word["line_idx"], []).append((w_idx, word))

    ordered_lines: list[tuple[float, list[tuple[str, tuple[float, float, float, float], tuple[Any, ...]]]]] = []
    for l_idx in sorted(lines_by_idx):
        l_entries = lines_by_idx[l_idx]
        line_y = sum(w["y_mid"] for _, w in l_entries) / len(l_entries)
        uncovered = [
            (w["x_left"], w["text"], w["rect"], ("printed", l_idx))
            for w_idx, w in l_entries
            if w_idx not in covered_word_ids
        ]
        replaced = [
            (x_l, b_val, b_rect, ("box", l_idx, b_idx))
            for b_idx, (x_l, b_val, b_rect) in enumerate(inline_boxes.get(l_idx, []))
        ]
        combined = uncovered + replaced
        if not combined:
            continue
        if uncovered and replaced:
            combined.sort(key=lambda item: item[0])
        ordered_lines.append((line_y, [(txt, rect, lkey) for _, txt, rect, lkey in combined]))

    # Insert blank-space boxes at their vertical position without re-sorting printed lines.
    for b_idx, (y_mid, _, val, b_rect) in enumerate(
        sorted(blank_boxes, key=lambda item: (-item[0], item[1]))
    ):
        insert_pos = 0
        for idx, (line_y, _) in enumerate(ordered_lines):
            if line_y >= y_mid:
                insert_pos = idx + 1
        ordered_lines.insert(insert_pos, (y_mid, [(val, b_rect, ("blank_box", b_idx))]))

    return [items for _, items in ordered_lines], box_count, bool(unresolved_reasons), deduped_reasons


def _resolve_page_text_with_boxes(
    textpage: pdfium.PdfTextPage,
    default_text: str,
    boxes: list[dict[str, Any]],
) -> tuple[str, int, bool, list[str]]:
    """Resolve page text by replacing covered printed text with visible box values and flagging overlaps."""
    if not boxes:
        return default_text, 0, False, []

    words = _extract_printed_words(textpage)
    ordered_lines, box_count, box_unresolved, reasons = _build_box_resolved_lines(words, boxes)
    if box_count == 0:
        return default_text, 0, box_unresolved, reasons

    resolved_text = "\n".join(" ".join(txt for txt, _, _ in line_items) for line_items in ordered_lines)
    return resolved_text, box_count, box_unresolved, reasons


def _is_garbled_char(ch: str) -> bool:
    """Return True if ch is a replacement, control, or private-use character."""
    code = ord(ch)
    if ch == "\ufffd":
        return True
    if 0xE000 <= code <= 0xF8FF:
        return True
    return bool(code < 32 and ch not in ("\n", "\r", "\t"))


def _garbled_ratio(text: str) -> float:
    """Compute the fraction of non-whitespace characters that look garbled."""
    non_ws = [ch for ch in text if not ch.isspace()]
    if not non_ws:
        return 0.0
    garbled = sum(1 for ch in non_ws if _is_garbled_char(ch))
    return garbled / len(non_ws)


def _page_visual_info(page: pdfium.PdfPage) -> tuple[int, float, float]:
    """Return (image_count, image_area_ratio, invisible_text_ratio) for page."""
    width, height = page.get_size()
    page_area = width * height

    image_count = 0
    image_area = 0.0
    text_obj_count = 0
    invisible_text_count = 0

    for obj in page.get_objects():
        if obj.type == pdfium_c.FPDF_PAGEOBJ_IMAGE:
            image_count += 1
            if page_area > 0:
                try:
                    left, bottom, right, top = obj.get_bounds()
                except pdfium.PdfiumError:
                    continue
                obj_area = max(0.0, right - left) * max(0.0, top - bottom)
                image_area += obj_area
        elif obj.type == pdfium_c.FPDF_PAGEOBJ_TEXT:
            text_obj_count += 1
            render_mode = pdfium_c.FPDFTextObj_GetTextRenderMode(obj.raw)
            if render_mode == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE:
                invisible_text_count += 1

    image_ratio = min(1.0, image_area / page_area) if page_area > 0 else 0.0
    invisible_ratio = (invisible_text_count / text_obj_count) if text_obj_count > 0 else 0.0
    return image_count, image_ratio, invisible_ratio


def classify_page(
    text: str,
    image_count: int,
    image_ratio: float,
    invisible_text_ratio: float = 0.0,
) -> str:
    """Classify a PDF page as 'text', 'scan', or 'doubtful'."""
    stripped = "".join(text.split())
    char_count = len(stripped)

    if char_count == 0:
        if image_count > 0:
            return "scan"
        return "doubtful"

    if _garbled_ratio(text) > MAX_GARBLED_RATIO:
        return "doubtful"

    if invisible_text_ratio >= MIN_INVISIBLE_TEXT_RATIO:
        return "doubtful"

    if char_count <= MAX_SCAN_TEXT_CHARS and image_count > 0 and image_ratio >= MIN_IMAGE_COVERAGE_FOR_SCAN:
        return "scan"

    if char_count < MIN_TEXT_CHARS:
        return "doubtful"

    if image_ratio >= HIGH_IMAGE_COVERAGE and char_count < MIN_TEXT_CHARS_WITH_LARGE_IMAGE:
        return "doubtful"

    return "text"


def _render_page_to_png_bytes(page: pdfium.PdfPage, scale: float, *, with_boxes: bool = True) -> bytes:
    """Render an already-open PdfPage to PNG bytes."""
    bitmap = page.render(scale=scale, may_draw_forms=with_boxes, draw_annots=with_boxes)
    try:
        pil_image = bitmap.to_pil()
        buffer = io.BytesIO()
        pil_image.save(buffer, format="PNG")
        return buffer.getvalue()
    finally:
        bitmap.close()


def render_pdf_page_png_base64(pdf_path: str | Path, page_num: int, *, scale: float = 1.5) -> str:
    """Render 1-based page_num of pdf_path to base64-encoded PNG."""
    path = Path(pdf_path)
    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(path))
        try:
            if hasattr(doc, "init_forms"):
                doc.init_forms()  # without it filled form fields are not drawn, unlike what a person sees
            if page_num < 1 or page_num > len(doc):
                raise ValueError(f"Page {page_num} out of range (1..{len(doc)})")
            page = doc[page_num - 1]
            try:
                png_bytes = _render_page_to_png_bytes(page, scale=scale)
            finally:
                page.close()
        finally:
            doc.close()
    return base64.b64encode(png_bytes).decode("ascii")


def _classify_pdfium_error(exc: Exception) -> str:
    """Map an exception from opening/reading a PDF to a stable error_type."""
    if isinstance(exc, FileNotFoundError):
        return "missing_file"
    if isinstance(exc, OSError):
        return "read_error"
    message = str(exc).lower()
    if "password" in message or "encrypt" in message:
        return "encrypted"
    return "damaged_or_invalid_pdf"


def _error_result(path: Path, error_type: str, message: str) -> dict[str, Any]:
    """Build a structured error result that never crashes a batch."""
    return {
        "file_name": path.name,
        "path": str(path),
        "ok": False,
        "error_type": error_type,
        "error": message,
        "page_count": 0,
        "pages": [],
        "thresholds": dict(THRESHOLDS),
    }


def render_page_png(
    pdf_path: str | Path,
    page_number: int,
    scale: float = DEFAULT_RENDER_SCALE,
) -> bytes:
    """Render a single 1-based page from a PDF file to PNG bytes."""
    path = Path(pdf_path)
    if page_number < 1:
        raise ValueError(f"page_number must be >= 1, got {page_number}")
    if not path.is_file():
        raise FileNotFoundError(f"PDF file not found: {path}")

    with _PDFIUM_LOCK:
        doc = pdfium.PdfDocument(str(path))
        try:
            if hasattr(doc, "init_forms"):
                doc.init_forms()
            page_count = len(doc)
            if page_number > page_count:
                raise ValueError(f"page_number {page_number} exceeds page_count {page_count}")
            page = doc[page_number - 1]
            try:
                return _render_page_to_png_bytes(page, scale)
            finally:
                page.close()
        finally:
            doc.close()


def read_pdf(
    pdf_path: str | Path,
    render_pages: list[int] | None = None,
    image_dir: str | Path | None = None,
    scale: float = DEFAULT_RENDER_SCALE,
    *,
    max_pages: int | None = None,
) -> dict[str, Any]:
    """Extract per-page text and page type from one PDF file.

    Page PNGs are rendered only for 1-based page numbers listed in render_pages.
    Damaged, encrypted, missing, or non-PDF inputs return an error dict.
    Image directory or per-page render failures are reported without losing text.
    """
    path = Path(pdf_path)
    if not path.exists():
        return _error_result(path, "missing_file", f"File does not exist: {path}")
    if not path.is_file():
        return _error_result(path, "read_error", f"Path is not a file: {path}")

    requested_pages = set(render_pages or [])
    out_image_dir = Path(image_dir) if image_dir is not None else None
    image_dir_error: str | None = None
    if out_image_dir is not None and requested_pages:
        try:
            out_image_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            image_dir_error = f"Unusable image_dir {out_image_dir}: {exc}"

    with _PDFIUM_LOCK:
        try:
            doc = pdfium.PdfDocument(str(path))
        except (pdfium.PdfiumError, OSError, ValueError) as exc:
            return _error_result(path, _classify_pdfium_error(exc), str(exc))

        try:
            if hasattr(doc, "init_forms"):
                doc.init_forms()
            form_env = getattr(doc, "formenv", None)
            page_count = len(doc)
            effective_max_pages = max_pages if max_pages is not None else load_max_pages_per_file()
            if page_count > effective_max_pages:
                return {
                    "ok": False,
                    "file_name": path.name,
                    "page_count": page_count,
                    "page_limit": effective_max_pages,
                    "error_type": "page_limit_exceeded",
                    "error": f"File has {page_count} pages, exceeding the {effective_max_pages}-page limit",
                    "pages": [],
                }
            invalid_render_pages = sorted(p for p in requested_pages if p < 1 or p > page_count)
            pages: list[dict[str, Any]] = []
            for index in range(page_count):
                page_number = index + 1
                page = doc[index]
                try:
                    textpage = page.get_textpage()
                    try:
                        raw_text = textpage.get_text_bounded()
                        boxes = _extract_page_boxes(page, form_env)
                        text, box_count, box_unresolved, box_unresolved_reasons = _resolve_page_text_with_boxes(
                            textpage, raw_text, boxes
                        )
                        # Not rebuilt where boxes replace or hide print, or the page is rotated.
                        rotation = int(page.get_rotation() or 0) % 360
                        words = [] if rotation else _extract_printed_words(textpage)
                        table_rows = "" if box_count or box_unresolved else build_table_rows(words)
                        layout_text = "" if box_count or box_unresolved else build_layout_text(words)
                        column_conflicts = find_column_conflicts(words)
                        hidden_text = find_hidden_text(page, textpage)
                    finally:
                        textpage.close()

                    image_count, image_ratio, invisible_ratio = _page_visual_info(page)
                    page_type = classify_page(text, image_count, image_ratio, invisible_ratio)

                    page_entry: dict[str, Any] = {
                        "page": page_number,
                        "type": page_type,
                        "text": text,
                        "box_count": box_count,
                        "box_text_used": box_count > 0,
                        "box_unresolved": box_unresolved,
                        "box_unresolved_reasons": box_unresolved_reasons,
                    }

                    if page_type == "text" and image_ratio >= HIGH_IMAGE_COVERAGE:
                        page_entry["image_text_unchecked"] = True  # what the image shows is not read
                    if rotation:
                        page_entry["rotation"] = rotation
                    if table_rows and page_type == "text":
                        page_entry["table_rows"] = table_rows
                    if layout_text and page_type == "text":
                        page_entry["layout_text"] = layout_text
                    if column_conflicts:
                        page_entry["column_conflicts"] = column_conflicts
                    if hidden_text and page_type == "text":
                        page_entry["hidden_text"] = hidden_text

                    # No text engine here: the model reads such a page from its image, and the record is held.
                    picture = image_ratio >= MIN_IMAGE_COVERAGE_FOR_SCAN
                    if page_type in ("scan", "doubtful") and (box_count == 0 or picture):
                        page_entry["needs_image_read"] = bool(
                            page_type == "scan" or image_count > 0 or invisible_ratio >= MIN_INVISIBLE_TEXT_RATIO
                            or not text.strip() or _garbled_ratio(text) > MAX_GARBLED_RATIO
                        )

                    if page_number in requested_pages and image_dir_error is None:
                        try:
                            png_bytes = _render_page_to_png_bytes(page, scale)
                            if out_image_dir is not None:
                                img_path = out_image_dir / f"{path.stem}_page_{page_number}.png"
                                img_path.write_bytes(png_bytes)
                                page_entry["image_path"] = str(img_path)
                            else:
                                page_entry["image_base64"] = base64.b64encode(png_bytes).decode("ascii")
                        except (pdfium.PdfiumError, OSError, ValueError) as exc:
                            page_entry["image_error"] = f"Failed to render/save page {page_number}: {exc}"

                    pages.append(page_entry)
                finally:
                    page.close()
        except (pdfium.PdfiumError, OSError, ValueError) as exc:
            return _error_result(path, _classify_pdfium_error(exc), str(exc))
        finally:
            doc.close()

    result: dict[str, Any] = {
        "file_name": path.name,
        "path": str(path),
        "ok": True,
        "page_count": page_count,
        "pages": pages,
        "thresholds": dict(THRESHOLDS),
    }
    if invalid_render_pages:
        result["invalid_render_pages"] = invalid_render_pages
    if image_dir_error is not None:
        result["image_dir_error"] = image_dir_error
    return result


def _has_cli_failure(result: dict[str, Any]) -> bool:
    """Return True if the read result has a file, directory, or page-render failure."""
    if not result["ok"]:
        return True
    if result.get("image_dir_error") or result.get("invalid_render_pages"):
        return True
    return any("image_error" in page for page in result.get("pages", []))


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for reading one PDF file and printing JSON."""
    parser = argparse.ArgumentParser(description="Read a PDF file and classify each page.")
    parser.add_argument("pdf_path", help="Path to the PDF file.")
    parser.add_argument(
        "--render-pages",
        type=int,
        nargs="*",
        default=None,
        help="Optional 1-based page numbers to render as PNG.",
    )
    parser.add_argument(
        "--image-dir",
        default=None,
        help="Optional folder to save rendered PNGs instead of embedding base64.",
    )
    parser.add_argument(
        "--scale",
        type=float,
        default=DEFAULT_RENDER_SCALE,
        help="Render scale factor when --render-pages is used.",
    )
    args = parser.parse_args(argv)

    result = read_pdf(
        args.pdf_path,
        render_pages=args.render_pages,
        image_dir=args.image_dir,
        scale=args.scale,
    )
    print(json.dumps(result, indent=2))
    return 1 if _has_cli_failure(result) else 0


if __name__ == "__main__":
    raise SystemExit(main())
