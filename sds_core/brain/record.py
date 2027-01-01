"""What an agent submits, and how it becomes the output record. Only fixed conversions of format happen here."""

from __future__ import annotations

from datetime import date
from typing import Any

from agent_core.schema import closed, nullable

from ..extract import fields as f

CONFIDENCE = ("high", "medium", "low")
DOC_TYPES = ("SDS", "TDS", "PDS", "Certificate", "Other")
NUMBER_TYPES = ("Mfr Part Number", "Mfr Alias", "Other Number")
DATE_KINDS = ("revision", "issue", "creation", "supersedes", "reviewed")
_SINGLE = ("title", "jurisdiction", "revision_date", "version_number")
_LISTS = ("manufacturers", "suppliers", "languages", "sds_identifiers")


_TEXT, _INTEGER = nullable("string"), nullable("integer")
_VALUE_PROPERTIES = {
    "value": _TEXT, "as_written": _TEXT, "page": _INTEGER, "quote": _TEXT, "reason": _TEXT,
    "confidence": {"type": "string", "enum": list(CONFIDENCE)},
}
_VALUE = closed(_VALUE_PROPERTIES)
_DATE = closed({**_VALUE_PROPERTIES, "day": _INTEGER, "month": _INTEGER, "year": _INTEGER})

RECORD_SCHEMA: dict[str, Any] = closed(
    {
        "doc_type": {"type": "string", "enum": list(DOC_TYPES)},
        "title": _VALUE,
        "manufacturers": {"type": "array", "items": _VALUE},
        "suppliers": {"type": "array", "items": _VALUE},
        "company_from_logo": {"type": "boolean"},
        "languages": {"type": "array", "items": _VALUE},
        "jurisdiction": _VALUE,
        "jurisdiction_source": {"type": ["string", "null"], "enum": [*f.JURISDICTION_SOURCES, None]},
        "revision_date": _DATE,
        "revision_date_kind": {"type": ["string", "null"], "enum": [*DATE_KINDS, None]},
        "version_number": _VALUE,
        "numbers": {
            "type": "array",
            "items": closed({"type": {"type": "string", "enum": list(NUMBER_TYPES)}, "value": _VALUE, "label": _TEXT}),
        },
        "sds_identifiers": {"type": "array", "items": _VALUE},
        "container": {"type": ["string", "null"], "enum": [*f.CONTAINERS, None]},
        "has_exposure_scenario": {"type": ["boolean", "null"]},
        "starting_page": _INTEGER,
        "format_type": {"type": ["string", "null"], "enum": [*f.FORMAT_TYPES, None]},
        "sections_found": _INTEGER,
        "incomplete": {"type": ["boolean", "null"]},
        "several_sds": {"type": "boolean"},
        "this_sds": {**closed({"page_from": {"type": "integer"}, "page_to": {"type": "integer"}}),
                     "type": ["object", "null"]},
        "other_sds": {"type": "array",
                      "items": closed({"page_from": {"type": "integer"}, "page_to": {"type": "integer"}})},
        "doubts": {"type": "array", "items": {"type": "string"}},
        "case_type": {"type": ["string", "null"], "enum": [*f.CASE_TYPES, None]},
        "status": {"type": "string", "enum": ["Ready", "Needs Review"]},
        "review_reason": _TEXT,
    }
)


def check_shape(value: Any, schema: dict[str, Any], path: str = "record") -> None:
    """Raise ValueError where the value does not fit the schema (the subset used above)."""
    kinds = schema.get("type")
    kinds = [kinds] if isinstance(kinds, str) else list(kinds or [])
    if value is None and "null" in kinds:
        return
    expected = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "number": (int, float)}
    if kinds and not any(
        kind in expected and isinstance(value, expected[kind]) and not (kind != "boolean" and isinstance(value, bool))
        for kind in kinds
    ):
        raise ValueError(f"{path} must be {' or '.join(kinds)}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} must be one of {schema['enum']}")
    if isinstance(value, dict):
        missing = [key for key in schema.get("required", []) if key not in value]
        if missing:
            raise ValueError(f"{path} is missing {', '.join(missing)}")
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                check_shape(value[key], sub, f"{path}.{key}")
    if isinstance(value, list):
        for index, item in enumerate(value):
            check_shape(item, schema["items"], f"{path}[{index}]")


def check_ranges(raw: dict[str, Any], page_count: int) -> None:
    """Raise ValueError when the page ranges of the file's SDS do not fit the file or cross each other."""
    others, own = raw.get("other_sds") or [], raw.get("this_sds")
    if others and not own:
        raise ValueError("with other_sds, give this_sds: the pages of the SDS this record describes")
    taken: set[int] = set()
    for one in [own, *others] if own else []:
        first, last = one["page_from"], one["page_to"]
        pages = set(range(first, last + 1))
        if not 1 <= first <= last <= page_count or pages & taken:
            raise ValueError(f"page ranges must lie in 1-{page_count} and not cross each other")
        taken |= pages


_SDS_ONLY = (
    "jurisdiction_source", "revision_date_kind", "container", "has_exposure_scenario", "starting_page",
    "format_type", "sections_found", "incomplete",
)


def check_non_sds(raw: dict[str, Any]) -> None:
    """Raise ValueError when a document that is not an SDS was given more than its type."""
    if raw["doc_type"] == "SDS":
        return
    filled = [label for label, _ in submitted_values(raw)]
    filled += [key for key in _SDS_ONLY if raw.get(key) is not None]
    if filled:
        raise ValueError(
            "a document that is not an SDS keeps only its type: leave empty (null) " + ", ".join(sorted(set(filled)))
        )


def given(item: dict[str, Any] | None) -> bool:
    """True when a submitted value object holds a value."""
    return bool(item) and bool(str(item.get("value") or item.get("as_written") or "").strip())


def submitted_values(raw: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every value of a submitted record that is filled, with its field label."""
    labels = {
        "title": "Title", "jurisdiction": "Jurisdiction", "revision_date": "Revision date",
        "version_number": "Version number", "manufacturers": "Manufacturer", "suppliers": "Supplier",
        "languages": "Language", "sds_identifiers": "Document number",
    }
    found = [(labels[key], raw.get(key)) for key in _SINGLE]
    found += [(labels[key], item) for key in _LISTS for item in raw.get(key) or []]
    found += [(number["type"], number["value"]) for number in raw.get("numbers") or []]
    return [(label, item) for label, item in found if given(item)]


def _value(item: dict[str, Any]) -> f.Value:
    if not given(item):
        return f.Value()
    text = str(item.get("value") or item.get("as_written")).strip()
    return f.Value(value=text, as_written=item.get("as_written"), page=item.get("page"), quote=item.get("quote"))


def read_date(item: dict[str, Any]) -> date | None:
    """The calendar date of the parts the agent read; a missing day or month is 1."""
    year = item.get("year")
    if year is None:
        return None
    if year < 100:
        year += 2000 if year < 70 else 1900
    try:
        return date(year, item.get("month") or 1, item.get("day") or 1)
    except ValueError:
        return None


def formatted_date(item: dict[str, Any]) -> str | None:
    """MM/DD/YYYY, or None when the parts are not a date."""
    read = read_date(item)
    return read.strftime(f.DATE_FORMAT) if read else None


def build_record(raw: dict[str, Any], *, file_name: str, page_count: int) -> f.SdsRecord:
    """The output record for a well-formed submission, with the fixed conversions applied."""
    record = f.SdsRecord(file_name=file_name, page_from=1, page_to=page_count, doc_type=raw["doc_type"])
    others = [[o["page_from"], o["page_to"]] for o in raw.get("other_sds") or []]
    if others:
        record.page_from, record.page_to = raw["this_sds"]["page_from"], raw["this_sds"]["page_to"]
        record.conversion_events.append({"rule": "agent_found_documents", "ranges": others})
    record.title = _value(raw["title"])
    record.manufacturers = [_value(v) for v in raw["manufacturers"] if given(v)]
    record.suppliers = [_value(v) for v in raw["suppliers"] if given(v)]
    record.languages = [_value(v) for v in raw["languages"] if given(v)]
    record.jurisdiction = _value(raw["jurisdiction"])
    record.jurisdiction_source = raw["jurisdiction_source"]
    record.revision_date = _value(raw["revision_date"])
    if record.revision_date.value:
        record.revision_date.value = formatted_date(raw["revision_date"]) or record.revision_date.as_written
    record.revision_date_kind = raw["revision_date_kind"]
    record.version_number = _value(raw["version_number"])
    record.numbers = [
        f.Number(type=n["type"], value=_value(n["value"]), label=n["label"])
        for n in raw["numbers"] if given(n["value"])
    ]
    record.sds_identifiers = [_value(v) for v in raw["sds_identifiers"] if given(v)]
    record.container = raw["container"]
    record.has_exposure_scenario = raw["has_exposure_scenario"]
    record.starting_page = raw["starting_page"] if raw["has_exposure_scenario"] else None
    record.format_type = raw["format_type"]
    record.sections_found = raw["sections_found"]
    record.incomplete = raw["incomplete"]
    record.multiple_sds_checked = True
    record.doubts = list(raw["doubts"])
    record.case_type = raw.get("case_type")
    return record
