"""Settings and word lists of the agent, read from reference/."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..reference.base import DEFAULT_REFERENCE_DIR

BRAIN_DIR = DEFAULT_REFERENCE_DIR / "brain"


@dataclass(frozen=True)
class Words:
    """Word lists the hard limits need."""

    months: dict[str, int]
    jurisdiction_names: dict[str, str]
    not_evidence: re.Pattern[str]
    regulation: re.Pattern[str]
    print_date: re.Pattern[str]
    revision_date: re.Pattern[str]
    sds_title: re.Pattern[str]
    dgn_label: re.Pattern[str]
    supported_languages: frozenset[str]
    month_first: frozenset[str]
    day_first: frozenset[str]


def _any_of(patterns: list[str]) -> re.Pattern[str]:
    return re.compile("|".join(patterns), re.IGNORECASE)


@lru_cache(maxsize=1)
def load_words(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> Words:
    """Read the word lists once."""
    raw = json.loads((ref_dir / "brain" / "words.json").read_text(encoding="utf-8"))
    languages = json.loads((ref_dir / "supported_languages.json").read_text(encoding="utf-8"))
    order = json.loads((ref_dir / "date_order.json").read_text(encoding="utf-8"))
    return Words(
        months=raw["months"],
        jurisdiction_names=raw["jurisdiction_names"],
        not_evidence=_any_of(raw["not_jurisdiction_evidence"]),
        regulation=_any_of(raw["regulation_words"]),
        print_date=_any_of(raw["print_date_words"]),
        revision_date=_any_of(raw["revision_date_words"]),
        sds_title=_any_of(raw["sds_title_words"]),
        dgn_label=_any_of(raw["dgn_labels"]),
        supported_languages=frozenset(s.casefold() for s in languages["supported_languages"]),
        month_first=frozenset(order["month_first_jurisdictions"]),
        day_first=frozenset(order["day_first_jurisdictions"]),
    )


def load_instructions(name: str, ref_dir: Path = DEFAULT_REFERENCE_DIR) -> str:
    """The written instructions of one agent."""
    text = (ref_dir / "brain" / f"{name}.md").read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Instructions of {name} are empty")
    return text
