"""Decide whether two company names written differently name the same company (review reasons only).

Fail toward review: when unsure the answer is False, which adds a review reason in the callers.
Legal-form words (Ltd, GmbH, Inc, ...) are ignored, case, punctuation and accents do not matter. Beyond
that the names must be equal, or the longer string must start with the shorter name (optionally followed
by legal-form words) and continue with an address tail (beginning with a comma, semicolon, line break, or
spaced dash, and containing at least one digit), with the shorter name at least `min_contained_chars`
letters and digits long. Contained names without an address tail (such as "Acme Labs" and "Acme Labs Paris")
are treated as different companies.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_REFERENCE_FILE = Path(__file__).resolve().parent.parent.parent / "reference" / "company_suffixes.json"
_WORD_RE = re.compile(r"[^\W_]+")
_TAIL_DELIMITER_RE = re.compile(r"^(?:[ \t]*[,;\r\n]|[ \t]+[-\u2013\u2014](?:[ \t]|$))")


@dataclass(frozen=True)
class _Rules:
    suffixes: frozenset[str]
    min_contained_chars: int


@lru_cache(maxsize=1)
def _load_rules() -> _Rules:
    try:
        data = json.loads(_REFERENCE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Missing or malformed reference file {_REFERENCE_FILE}: {exc}") from exc
    suffixes, minimum = data.get("suffixes"), data.get("min_contained_chars")
    if not isinstance(suffixes, list) or not all(isinstance(s, str) for s in suffixes) or not isinstance(minimum, int):
        raise ValueError(f"{_REFERENCE_FILE} needs a list 'suffixes' and an integer 'min_contained_chars'")
    return _Rules(frozenset(s.lower() for s in suffixes), minimum)


@lru_cache(maxsize=4096)
def _fold(name: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(ch))


def _words(name: str) -> list[str]:
    """Lower-case words of a name without accents, punctuation and legal-form words."""
    folded = _fold(name)
    suffixes = _load_rules().suffixes
    return [w for w in _WORD_RE.findall(folded) if w not in suffixes]


def _has_address_tail(longer_raw: str, shorter_words: list[str]) -> bool:
    folded = _fold(longer_raw)
    suffixes = _load_rules().suffixes
    tokens = list(_WORD_RE.finditer(folded))
    non_suffix_indices = [i for i, m in enumerate(tokens) if m.group(0) not in suffixes]
    if len(non_suffix_indices) < len(shorter_words):
        return False
    if [tokens[i].group(0) for i in non_suffix_indices[: len(shorter_words)]] != shorter_words:
        return False
    tok_idx = non_suffix_indices[len(shorter_words) - 1] + 1
    consumed_suffix = False
    while tok_idx < len(tokens) and tokens[tok_idx].group(0) in suffixes:
        between = folded[tokens[tok_idx - 1].end() : tokens[tok_idx].start()]
        if _TAIL_DELIMITER_RE.match(between):
            break
        consumed_suffix = True
        tok_idx += 1
    end_pos = tokens[tok_idx - 1].end()
    rest = folded[end_pos:]
    if consumed_suffix and rest.startswith("."):
        rest = rest[1:]
    if _TAIL_DELIMITER_RE.match(rest) is None:
        return False
    return any(ch.isdigit() for ch in rest)


def same_company(a: str, b: str) -> bool:
    """True when the two names are the same company; False when different or unsure."""
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    if "".join(wa) == "".join(wb):
        return True
    shorter_words, longer_raw = (wa, b) if len(wa) <= len(wb) else (wb, a)
    return len("".join(shorter_words)) >= _load_rules().min_contained_chars and _has_address_tail(
        longer_raw, shorter_words
    )


def company_name_words(name: str) -> list[str]:
    """The words of a company name as compared here: no accents, punctuation or legal form words."""
    return _words(name)
