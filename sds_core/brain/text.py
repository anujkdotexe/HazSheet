"""How the agent's evidence checks compare a quote with what is printed."""

from __future__ import annotations

import re
import unicodedata

_LEADERS_RE = re.compile(r"\.{4,}|…+")
_TOKEN_RE = re.compile(r"\w+|[^\w\s]")
_NOT_ALNUM_RE = re.compile(r"[\W_]+")
# Left out of a value by rule; NFKD would otherwise turn the sign into the letters "TM".
_MARKS_RE = re.compile(r"[\u2122\u00ae\u00a9\u2120]|\((?:tm|sm)\)", re.IGNORECASE)
# A model can send one of these where the page has a sign it cannot write, such as a trademark sign.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_JOINED_BEFORE_RE = re.compile(r"(\w|\w[-/.])$")
_JOINED_AFTER_RE = re.compile(r"(\w|[-/.]\w)")
_WORD_AFTER_RE = re.compile(r"[ \t]*\w")
_SAME_CHARS = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "−": "-"})


def tokens(text: str) -> tuple[str, ...]:
    """Words and punctuation marks, ignoring case, spacing, dot leaders and typographic variants.

    Trademark signs and control characters are left out: they are no words, and values are written without them.
    """
    plain = _CONTROL_RE.sub(" ", _MARKS_RE.sub(" ", text or ""))
    plain = unicodedata.normalize("NFKC", plain).translate(_SAME_CHARS).casefold()
    return tuple(_TOKEN_RE.findall(_LEADERS_RE.sub(" ", plain)))


def holds(haystack: str, needle: str) -> bool:
    """True when the needle's words stand together, in order, in the haystack."""
    want = tokens(needle)
    if not want:
        return False
    have = tokens(haystack)
    size = len(want)
    return any(have[i : i + size] == want for i in range(len(have) - size + 1))


def squash(text: str) -> str:
    """Only the letters and digits, without accents: for lenient finding, never for proving a quote."""
    split = unicodedata.normalize("NFKD", _MARKS_RE.sub("", text or ""))
    return _NOT_ALNUM_RE.sub("", "".join(c for c in split if not unicodedata.combining(c)).casefold())


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", _MARKS_RE.sub("", text or "")).translate(_SAME_CHARS).casefold()


def cut_off(value: str, quote: str, *, a_name: bool) -> bool:
    """True when every place the value stands in the quote continues past it.

    A code continues when characters are joined to it; a name also when another word follows on the same line.
    """
    words = _plain(value).split()
    if not words:
        return False
    line = _plain(quote)
    after = _WORD_AFTER_RE if a_name else _JOINED_AFTER_RE
    places = list(re.finditer(r"\s+".join(map(re.escape, words)), line))
    return bool(places) and all(
        (words[0][0].isalnum() and _JOINED_BEFORE_RE.search(line[: at.start()])) or after.match(line, at.end())
        for at in places
    )

