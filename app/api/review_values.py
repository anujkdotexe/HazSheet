"""Check the values a person types into a record."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sds_core.matching.models import parse_date
from sds_core.reference.base import (
    DEFAULT_REFERENCE_DIR,
    _load_cached,
    _require_non_empty_str_list,
)
from sds_core.reference.jurisdiction import (
    load_abbreviation_lists,
    load_canonical_jurisdictions,
)

_DATE_FIELDS = ("revision_date",)


def _jurisdiction_names(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> tuple[str, ...]:
    return _load_cached(
        ref_dir,
        "jurisdiction_names.json",
        lambda data, path: tuple(_require_non_empty_str_list(data.get("names"), "names", path)),
    )


def _standard_jurisdiction(text: str) -> str | None:
    """The standard spelling of a typed jurisdiction, or None when it is not one."""
    known = {name.casefold(): name for name in _jurisdiction_names()}
    known.update(load_canonical_jurisdictions())
    for listed in load_abbreviation_lists().country_codes.values():
        for name in listed:
            known.setdefault(name.casefold(), name.title())
    return known.get(text.casefold())


def check_typed_value(field_name: str, value: str | None) -> str | None:
    """The value to store for a typed date or jurisdiction; empty is None. Raise ValueError when invalid."""
    if field_name not in (*_DATE_FIELDS, "jurisdiction"):
        return value
    text = (value or "").strip()
    if not text:
        return None
    if field_name == "jurisdiction":
        name = _standard_jurisdiction(text)
        if name is None:
            raise ValueError("Jurisdiction must be the name of a country or of Europe.")
        return name
    parsed = parse_date(text)
    if parsed is None:
        raise ValueError(f"{field_name} must be a real date written MM/DD/YYYY.")
    if parsed > datetime.now(UTC).date():  # the pipeline's run date is the UTC date too
        raise ValueError(f"{field_name} cannot be in the future.")
    return text

