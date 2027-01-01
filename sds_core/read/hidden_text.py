"""Text that is in a PDF page but that a person cannot see on it. Read only; nothing is removed.

Settings: reference/hidden_text.json. Text inside form objects is examined where it is drawn on the page.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from ..reference.base import DEFAULT_REFERENCE_DIR, _load_cached


@dataclass(frozen=True)
class HiddenTextSettings:
    """When a text object counts as not visible."""

    min_height_pt: float
    min_contrast: int
    render_scale: float


def _parse(data: dict, path: Path) -> HiddenTextSettings:
    values = [data.get(key) for key in ("min_height_pt", "min_contrast", "render_scale")]
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in values):
        raise ValueError(f"min_height_pt, min_contrast and render_scale in {path} must be positive numbers")
    return HiddenTextSettings(float(values[0]), int(values[1]), float(values[2]))


def load_hidden_text_settings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> HiddenTextSettings:
    """Load the hidden text settings."""
    return _load_cached(ref_dir, "hidden_text.json", _parse)


def _object_text(obj: pdfium.PdfObject, textpage: pdfium.PdfTextPage) -> str:
    size = pdfium_c.FPDFTextObj_GetText(obj.raw, textpage.raw, None, 0)
    buffer = ctypes.create_string_buffer(size)
    pdfium_c.FPDFTextObj_GetText(obj.raw, textpage.raw, ctypes.cast(buffer, ctypes.POINTER(pdfium_c.FPDF_WCHAR)), size)
    return buffer.raw.decode("utf-16-le", errors="ignore").rstrip("\x00")


def _page_bounds(obj: pdfium.PdfObject) -> tuple[float, float, float, float]:
    """The object's bounds on the page; inside a form object PDFium gives them in the form's own coordinates."""
    bounds = obj.get_bounds()
    form = obj.container
    while form is not None:
        bounds = form.get_matrix().on_rect(*bounds)
        form = form.container
    return bounds


def _device_box(
    page: pdfium.PdfPage, bounds: tuple[float, float, float, float], size: tuple[int, int]
) -> tuple[int, int, int, int]:
    """The pixel rectangle of page bounds on a rendering of the given size (page rotation included)."""
    left, bottom, right, top = bounds
    xs: list[int] = []
    ys: list[int] = []
    for x, y in ((left, bottom), (right, top)):
        device_x, device_y = ctypes.c_int(), ctypes.c_int()
        pdfium_c.FPDF_PageToDevice(page.raw, 0, 0, size[0], size[1], 0, x, y, device_x, device_y)
        xs.append(device_x.value)
        ys.append(device_y.value)
    return max(0, min(xs)), max(0, min(ys)), min(size[0], max(xs) + 1), min(size[1], max(ys) + 1)


def find_hidden_text(page: pdfium.PdfPage, textpage: pdfium.PdfTextPage) -> str:
    """Return the text objects of a page that cannot be seen, one per line (empty when all are visible)."""
    settings = load_hidden_text_settings()
    bitmap = page.render(scale=settings.render_scale, may_draw_forms=False, draw_annots=False, grayscale=True)
    try:
        image = bitmap.to_pil()
        hidden: list[str] = []
        for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_TEXT]):
            text = _object_text(obj, textpage)
            if sum(ch.isalnum() for ch in text) < 2:
                continue
            if pdfium_c.FPDFTextObj_GetTextRenderMode(obj.raw) == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE:
                hidden.append(text)
                continue
            bounds = _page_bounds(obj)
            if min(bounds[2] - bounds[0], bounds[3] - bounds[1]) < settings.min_height_pt:
                hidden.append(text)
                continue
            box = _device_box(page, bounds, image.size)
            if box[2] <= box[0] or box[3] <= box[1]:
                hidden.append(text)  # off the page
                continue
            low, high = image.crop(box).getextrema()
            if high - low < settings.min_contrast:
                hidden.append(text)
        return "\n".join(hidden)
    finally:
        bitmap.close()


__all__ = ["HiddenTextSettings", "find_hidden_text", "load_hidden_text_settings"]
