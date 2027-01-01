"""Near-duplicate step 2 ("Possible repeat"): word-shingle similarity and labelled identity checks."""

from __future__ import annotations

import re
from typing import Any

from ...read.text_fingerprint import _page_text_or_none, clean_page_text
from ...reference import load_text_similarity_settings

_WORD_RE = re.compile(r"[a-z0-9]+")
_IDENTITY_KINDS = ("products", "identifiers", "revisions", "versions")


def word_shingles(pages: list[dict[str, Any]]) -> set[tuple[str, ...]] | None:
    """Return word N-grams of cleaned digital page text, or None if unreadable, or under min_words."""
    if not pages:
        return None
    settings = load_text_similarity_settings()
    shingle_n = int(settings["shingle_words"])
    min_words = int(settings["min_words"])

    cleaned_pages: list[str] = []
    for page in sorted(pages, key=lambda p: int(p.get("page") or 0)):
        raw = _page_text_or_none(page)
        if raw is None:
            return None
        cleaned_pages.append(clean_page_text(raw, strip_whitespace=False))

    words = _WORD_RE.findall("\n".join(cleaned_pages))
    if len(words) < min_words or len(words) < shingle_n:
        return None
    return {tuple(words[i : i + shingle_n]) for i in range(len(words) - shingle_n + 1)}


def similarity(a: set[tuple[str, ...]], b: set[tuple[str, ...]]) -> float:
    """Jaccard similarity of two word-shingle sets."""
    if not a and not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def same_identity(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True only when every shared identity kind overlaps and at least one kind overlaps."""
    shared_overlap = False
    for kind in _IDENTITY_KINDS:
        vals_a: frozenset[str] = a.get(kind) or frozenset()
        vals_b: frozenset[str] = b.get(kind) or frozenset()
        if vals_a and vals_b:
            if vals_a.isdisjoint(vals_b):
                return False
            shared_overlap = True

    roles_a: dict[str, frozenset[str]] = a.get("companies_by_role") or {}
    roles_b: dict[str, frozenset[str]] = b.get("companies_by_role") or {}
    for role in set(roles_a) & set(roles_b):
        vals_a = roles_a[role]
        vals_b = roles_b[role]
        if vals_a and vals_b:
            if vals_a.isdisjoint(vals_b):
                return False
            shared_overlap = True

    return shared_overlap


def find_possible_repeat(
    entry: dict[str, Any],
    shingles: set[tuple[str, ...]] | None,
    identity: dict[str, Any],
    seen: list[tuple[dict[str, Any], set[tuple[str, ...]], dict[str, Any]]],
) -> tuple[dict[str, Any], float] | None:
    """Return (earlier_entry, similarity) for the best similar non-identical match passing identity, or None."""
    if shingles is None:
        return None
    if entry.get("same_content_as") is not None or entry.get("near_duplicate"):
        return None

    min_sim = float(load_text_similarity_settings()["min_similarity"])
    best: tuple[dict[str, Any], float] | None = None
    for prev_entry, prev_shingles, prev_identity in seen:
        sim = similarity(shingles, prev_shingles)
        if sim < min_sim:  # 1.0 with another text hash: same words, reordered or repeated pages
            continue
        if not same_identity(identity, prev_identity):
            continue
        if best is None or sim > best[1]:
            best = (prev_entry, sim)

    if best is None:
        seen.append((entry, shingles, identity))
    return best
