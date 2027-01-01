"""The settings that lower what a file costs, and what the agent is told when one is on.

Every one is off unless reference/brain/savings.json turns it on. None sets the order of the agent's actions or
decides a value or a status.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from functools import lru_cache
from pathlib import Path

from ..reference.base import DEFAULT_REFERENCE_DIR

EFFORTS = ("low", "medium", "high")
LANGUAGE_HINT = "a language needs no printed line: leave page, quote and as_written null"

_LANGUAGE_NOTE = (
    "Languages: give page, quote and as_written only when a line prints the language's name. Otherwise leave all three "
    "null; a language needs no printed line as evidence."
)
_LAST_DRAFT_NOTE = (
    "To submit your last checked draft unchanged, call submit with record null. Write the record again only to change it."
)
_IF_CLEAN_NOTE = (
    "submit takes only_if_clean. True: the record is submitted only when check_draft would report nothing; otherwise "
    "you get that report, nothing is submitted and you choose what to do, so a separate check_draft is not needed "
    "first. False or null: it is submitted as it is."
)
_SHORT_NOTE = (
    "Keep replies short: the action's reason is one sentence, each reason inside a record is at most ten words, and "
    "notes stay null until Context passes half of its limit."
)


@dataclass(frozen=True)
class Savings:
    """Which cost settings are on."""

    reasoning_effort: str | None = None
    language_form_note: bool = False
    submit_last_draft: bool = False
    submit_if_clean: bool = False
    short_replies: bool = False
    first_text_max_chars: int = 0

    def instructions(self) -> str:
        """What the agent is told about the settings that are on; empty when none needs telling."""
        notes = [
            text for on, text in (
                (self.language_form_note, _LANGUAGE_NOTE), (self.submit_last_draft, _LAST_DRAFT_NOTE),
                (self.submit_if_clean, _IF_CLEAN_NOTE), (self.short_replies, _SHORT_NOTE),
            ) if on
        ]
        return "\n".join(["## Replying", *notes]) if notes else ""

    def label(self) -> str:
        """A suffix for the version label, so a saved result is not reused under other settings."""
        on = [
            f"{item.name}={getattr(self, item.name)}" for item in fields(self)
            if getattr(self, item.name) != item.default
        ]
        return f"+{','.join(on)}" if on else ""


@lru_cache(maxsize=1)
def load_savings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> Savings:
    """Read the cost settings once; an unknown name or a wrong kind of value is an error."""
    path = ref_dir / "brain" / "savings.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("description", None)
    kinds = {item.name: type(item.default) for item in fields(Savings)}
    for name, given in raw.items():
        if name not in kinds:
            raise ValueError(f"{path}: unknown setting {name!r}")
        if name == "reasoning_effort":
            if given is not None and given not in EFFORTS:
                raise ValueError(f"{path}: reasoning_effort must be null or one of {EFFORTS}")
        elif type(given) is not kinds[name]:
            raise ValueError(f"{path}: {name} must be a {kinds[name].__name__}")
    return Savings(**raw)
