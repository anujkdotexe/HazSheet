"""Make text comparable: case, accents and punctuation do not matter."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_WORD_RE = re.compile(r"[^\W_]+")
_SPACE_RE = re.compile(r"\s+")


@lru_cache(maxsize=8192)
def fold(text: str) -> str:
    """Lower case without accents."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def words(text: str) -> list[str]:
    """The folded words of a text."""
    return _WORD_RE.findall(fold(text or ""))


def title_key(text: str | None) -> str:
    """A product name reduced to its words."""
    return " ".join(words(text or ""))


def number_key(text: str) -> str:
    """An identifier without spaces and letter case. Punctuation stays: it can be part of the number."""
    return _SPACE_RE.sub("", text or "").casefold()
