"""The version label of the agents' instructions, saved with every record."""

from __future__ import annotations

from . import savings

BRAIN_PROMPT_VERSION = "brain-v28"


def effective_prompt_version(has_lessons: bool = False) -> str:
    """The version label, marked when case memory lessons are included."""
    version = f"{BRAIN_PROMPT_VERSION}{savings.load_savings().label()}"
    return f"{version}:mem" if has_lessons else version
