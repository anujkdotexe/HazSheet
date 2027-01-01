"""Load and check reference/matching.json."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..reference.base import DEFAULT_REFERENCE_DIR, _load_cached

SHARED_OWNER = "shared-archive"


@dataclass(frozen=True)
class MatchingSettings:
    """What comparing with the archive is given, and the limits code keeps."""

    text_pages: int  # first pages of a record shown to the agent
    budget_usd: float  # spending cap of one comparison when no default run budget is saved
    shared_archive: bool
    size_code_rules: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (supplier name, size codes)

    def archive_owner(self, user_id: str) -> str:
        """Whose archive entries a user works on: their own, or the one shared archive."""
        return SHARED_OWNER if self.shared_archive else user_id


def _parse(data: dict[str, Any], path: Path) -> MatchingSettings:
    for key in ("text_pages",):
        if not isinstance(data.get(key), int) or data[key] <= 0:
            raise ValueError(f"{key} in {path} must be a positive integer")
    budget = data.get("budget_usd")
    if not isinstance(budget, int | float) or budget <= 0:
        raise ValueError(f"budget_usd in {path} must be a positive number")
    if not isinstance(data.get("shared_archive"), bool):
        raise TypeError(f"shared_archive in {path} must be true or false")
    rules = data.get("size_code_rules")
    if not isinstance(rules, list):
        raise TypeError(f"size_code_rules in {path} must be a list")
    return MatchingSettings(
        text_pages=data["text_pages"], budget_usd=float(budget), shared_archive=data["shared_archive"],
        size_code_rules=tuple((str(r["supplier"]), tuple(str(c) for c in r["codes"])) for r in rules),
    )


def load_matching_settings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> MatchingSettings:
    """Return the checked matching settings."""
    return _load_cached(ref_dir, "matching.json", _parse)
