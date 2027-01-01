"""One SDS as the agents can look at it: page text, search, page images and the text read from an image."""

from __future__ import annotations

import base64
import io
import logging
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from PIL import Image

from ..read.pdf_reader import render_pdf_page_png_base64
from ..read.table_rows import layout_of, model_text, rows_of
from .text import holds, squash

_LOG = logging.getLogger(__name__)
SEARCH_SHOWN = 10
_CLOSE_ENOUGH = 0.8
_MIN_CLOSE_CHARS = 5
_VIEW_SCALE, _ZOOM_SCALE = 1.5, 4.0


class Pages:
    """Read access to the pages of one SDS, numbered from 1."""

    def __init__(
        self,
        page_texts: dict[int, str],
        *,
        unreadable: list[int],
        scanned: list[int],
        boxed: list[int],
        pdf_path: str | Path | None = None,
        physical_page_map: dict[int, int] | None = None,
    ) -> None:
        self.texts = page_texts
        self.unreadable = sorted(unreadable)
        self.scanned = sorted(scanned)
        self.boxed = sorted(boxed)
        self._pdf_path = Path(pdf_path) if pdf_path is not None else None
        self._map = physical_page_map

    @property
    def count(self) -> int:
        """Number of pages in this SDS."""
        return len(self.texts)

    def facts(self, page: int) -> list[str]:
        """What the reader noticed about a page, for the agent to weigh."""
        text = self.texts.get(page, "")
        found = []
        if page in self.unreadable:
            found.append("unreadable scan")
        if page in self.scanned:
            found.append("scanned: read it from its image with view_page")
        if getattr(text, "image_unchecked", False):
            found.append("mostly an image: only its typed text is here")
        if getattr(text, "column_conflicts", ()):
            found.append("columns may be mixed in this text")
        if getattr(text, "rotation", 0):
            found.append("rotated page")
        if page in self.boxed:
            found.append("a drawn box covers some printed text here: judge whether the covered words could change a value")
        return found

    def page_text(self, page: int) -> str:
        """The page's text with its rebuilt table rows."""
        return model_text(self.texts[page])

    def finds(self, page: int, quote: str) -> str | None:
        """Where the quote stands on the page: 'text', 'rows' (rebuilt table row) or None."""
        text = self.texts.get(page)
        if text is None:
            return None
        if holds(str(text), quote) or any(holds(line, quote) for line in layout_of(text).splitlines()):
            return "text"
        return "rows" if any(holds(line, quote) for line in rows_of(text).splitlines()) else None

    def search(self, query: str, skip: int = 0) -> dict[str, Any]:
        """Lines holding the query, forgiving spacing, accents and small spelling differences."""
        want = squash(query)
        hits: list[dict[str, Any]] = []
        if not want:
            return {"hits": [], "total": 0, "not_shown": 0}
        for page in sorted(self.texts):
            lines = str(self.texts[page]).splitlines()
            for index, line in enumerate(lines):
                have = squash(line)
                joined = have + squash(lines[index + 1] if index + 1 < len(lines) else "")
                if want in have:
                    how = "exact"
                elif want in joined and have:
                    how = "across two lines"
                    line = f"{line} / {lines[index + 1]}"
                elif _close(want, have):
                    how = "close spelling"
                else:
                    continue
                hits.append({"page": page, "line": line.strip(), "match": how})
        shown = hits[skip : skip + SEARCH_SHOWN]
        return {"hits": shown, "total": len(hits), "not_shown": max(0, len(hits) - skip - len(shown))}

    def _png(self, page: int, scale: float, region: dict[str, float] | None) -> bytes | None:
        physical = self._map.get(page) if self._map is not None else page
        if self._pdf_path is None or physical is None:
            return None
        try:
            png = base64.b64decode(render_pdf_page_png_base64(self._pdf_path, physical, scale=scale))
            if region is None:
                return png
            with Image.open(io.BytesIO(png)) as image:
                width, height = image.size
                box = (
                    int(width * region["left"] / 100), int(height * region["top"] / 100),
                    int(width * region["right"] / 100), int(height * region["bottom"] / 100),
                )
                out = io.BytesIO()
                image.crop(box).save(out, format="PNG")
            return out.getvalue()
        except (OSError, RuntimeError, ValueError) as exc:
            _LOG.warning("Page %s could not be rendered: %s", page, exc)
            return None

    def image(self, page: int, region: dict[str, float] | None = None) -> str | None:
        """The page, or a zoomed part of it, as a base64 PNG; None when it cannot be rendered."""
        png = self._png(page, _ZOOM_SCALE if region else _VIEW_SCALE, region)
        return base64.b64encode(png).decode("ascii") if png else None


def _close(want: str, have: str) -> bool:
    """True when some stretch of the line is nearly the query."""
    size = len(want)
    if size < _MIN_CLOSE_CHARS or len(have) < size - 1:
        return False
    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(want)
    for start in range(max(1, len(have) - size + 1)):
        matcher.set_seq1(have[start : start + size])
        if matcher.quick_ratio() >= _CLOSE_ENOUGH and matcher.ratio() >= _CLOSE_ENOUGH:
            return True
    return False
