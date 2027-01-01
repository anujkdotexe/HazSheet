"""Test decorators for optional local setup files (the abbreviation workbook)."""

from __future__ import annotations

import atexit
import functools
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any


_REPO_ROOT = Path(__file__).resolve().parents[1]
_ABBREVIATION_WORKBOOK = _REPO_ROOT / "data" / "reference_list" / "Language_Jurisdiction_Abbreviation_List.xlsx"

_SKIPPED_BY_REASON: dict[str, list[str]] = {}


def _print_skip_summary() -> None:
    for label, names in _SKIPPED_BY_REASON.items():
        if names:
            print(f"[skipped: {len(names)} missing {label}] {', '.join(names)}")


atexit.register(_print_skip_summary)


def _record_skip(label: str, test_obj: Any, func: Callable[..., Any]) -> None:
    name = test_obj.id() if hasattr(test_obj, "id") else f"{func.__module__}.{func.__qualname__}"
    _SKIPPED_BY_REASON.setdefault(label, []).append(name)


def needs_abbreviation_workbook(func: Callable[..., Any]) -> Callable[..., Any]:
    """Skip the test at runtime when data/reference_list/Language_Jurisdiction_Abbreviation_List.xlsx is missing."""

    @functools.wraps(func)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        if not _ABBREVIATION_WORKBOOK.is_file():
            _record_skip(
                "abbreviation workbook (data/reference_list/Language_Jurisdiction_Abbreviation_List.xlsx)",
                self,
                func,
            )
            raise unittest.SkipTest(
                f"Missing {_ABBREVIATION_WORKBOOK}; see README 'Setup'."
            )
        return func(self, *args, **kwargs)

    return wrapper
