"""A fingerprint of a file's cleaned page text, so a re-saved copy of the same document can be recognised.

Only the text already read from the pages is used (the text layer). No model
is called and nothing is guessed: a file with a page that has no readable text, or with too little text, gets
no fingerprint and is never matched.

What is removed, exactly, before two files are compared, page by page:
  1. Unicode is folded to NFKC (so a no-break space, a ligature or a full-width letter match its plain form).
  2. Everything is lowercased.
  3. A line that is only a page number is dropped. After steps 1 and 2 and trimming spaces, that is a line made of:
     the page word from reference/text_fingerprint.json ("page") and a number, optionally followed by "of" or
     "/" and a total ("page 3", "page 3 of 12", "page 3/12"), or a number, "of" or "/", and a total ("3/12",
     "3 of 12"), anywhere on the page; or a lone number of at most max_page_number_digits digits ("7"), but only
     when it is one of the first or last lone_number_edge_lines non-empty lines of the page. A number alone in
     the middle of a page is usually a table cell, so it is kept: a changed value must never be hidden. A line
     with any other text in it (a footer with a company name and a page number, a four-digit year, a decimal)
     is kept.
  4. All whitespace (spaces, tabs, line breaks) is removed.
Nothing else is removed or changed. The pages are then joined in order with a separator, so page boundaries and
page order count, and the SHA-256 of the result is the fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

from ..reference import DEFAULT_REFERENCE_DIR

_PAGE_SEPARATOR = "\x1f"
_WHITESPACE = re.compile(r"\s+")


def _load_settings() -> dict[str, Any]:
    """Read and check reference/text_fingerprint.json."""
    path = DEFAULT_REFERENCE_DIR / "text_fingerprint.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    words = data.get("page_words")
    if not isinstance(words, list) or not words or not all(isinstance(w, str) and w.strip() for w in words):
        raise ValueError(f"{path}: page_words must be a non-empty list of words")
    for key in ("min_cleaned_chars", "max_page_number_digits", "lone_number_edge_lines"):
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{path}: {key} must be an integer of at least 1")
    return data


_SETTINGS = _load_settings()
_NUMBER = rf"\d{{1,{_SETTINGS['max_page_number_digits']}}}"
_PAGE_WORDS = "|".join(re.escape(w.strip().lower()) for w in _SETTINGS["page_words"])
_PAGE_NUMBER_LINE = re.compile(
    rf"^(?:(?:{_PAGE_WORDS})\s*{_NUMBER}(?:\s*(?:of|/)\s*{_NUMBER})?|{_NUMBER}\s*(?:of|/)\s*{_NUMBER})$"
)
_LONE_NUMBER_LINE = re.compile(rf"^{_NUMBER}$")


def min_cleaned_chars() -> int:
    """The fewest cleaned characters a file must have to be compared at all."""
    return int(_SETTINGS["min_cleaned_chars"])


def clean_page_text(text: str | None, *, strip_whitespace: bool = True) -> str:
    """Return one page's text cleaned as described in the module docstring (empty for no text)."""
    folded = unicodedata.normalize("NFKC", text or "").lower()
    stripped = [line.strip() for line in folded.splitlines()]
    filled = [line for line in stripped if line]
    edge = int(_SETTINGS["lone_number_edge_lines"])
    kept: list[str] = []
    position = 0  # index among the non-empty lines
    for line in stripped:
        if line:
            in_edge = position < edge or position >= len(filled) - edge
            position += 1
            if _PAGE_NUMBER_LINE.match(line) or (in_edge and _LONE_NUMBER_LINE.match(line)):
                continue
        kept.append(line)
    joined = "\n".join(kept)
    return _WHITESPACE.sub("", joined) if strip_whitespace else joined


def _page_text_or_none(page: dict[str, Any]) -> str | None:
    """The page's text when it is readable (the text layer); None for any other page."""
    text = str(page.get("text") or "")
    if page.get("type") == "text":
        return text
    return None


def text_fingerprint(pages: list[dict[str, Any]]) -> str | None:
    """SHA-256 of a file's cleaned page texts, or None when the file must not be compared.

    None when there are no pages, when any page has no readable text (a scan, a doubtful
    page), or when all cleaned text together is shorter than min_cleaned_chars.
    """
    if not pages:
        return None
    cleaned: list[str] = []
    for page in pages:
        text = _page_text_or_none(page)
        if text is None:
            return None
        cleaned.append(clean_page_text(text))
    if sum(len(c) for c in cleaned) < min_cleaned_chars():
        return None
    return hashlib.sha256(_PAGE_SEPARATOR.join(cleaned).encode("utf-8")).hexdigest()
