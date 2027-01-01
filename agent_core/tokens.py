"""A conservative estimate of the tokens of a model request."""

from __future__ import annotations

import math
from typing import Any


def estimate_prompt_tokens(messages: list[dict[str, Any]]) -> int:
    """Conservative token estimate (~3 chars/token + per-message overhead, with a flat figure for each non-text part)."""
    total_chars = 0
    other_tokens = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        total_chars += len(str(part.get("text", "")))
                    elif part.get("type") == "image_url":
                        other_tokens += 258
        else:
            total_chars += len(str(content))
    return math.ceil(total_chars / 3) + other_tokens + 64
