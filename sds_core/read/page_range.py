"""A run of pages inside one file, and the part of a read PDF that lies on them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PageRange:
    """First and last page of a document inside a file, counted from 1."""

    page_from: int
    page_to: int


def slice_pdf_result(pdf_result: dict[str, Any], pages: PageRange) -> tuple[dict[str, Any], dict[int, int]]:
    """The read_pdf result of these pages alone, renumbered from 1, with the new-to-file page map."""
    sliced_pages: list[dict[str, Any]] = []
    physical_page_map: dict[int, int] = {}
    for page_obj in pdf_result.get("pages") or []:
        physical = int(page_obj["page"])
        if pages.page_from <= physical <= pages.page_to:
            relative = physical - pages.page_from + 1
            sliced_pages.append({**page_obj, "page": relative, "physical_page": physical})
            physical_page_map[relative] = physical
    return {**pdf_result, "pages": sliced_pages, "page_count": len(sliced_pages)}, physical_page_map
