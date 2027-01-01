"""An exact copy of an earlier file: what was recorded for it, and the rows made by reusing that.

The same bytes read with the same instructions and approved lessons are an exact repeat: code takes the earlier rows
without a model call and holds each as a Repeat. Otherwise (a re-run a person asked for, or
other instructions or lessons) code offers the earlier record and the agent chooses whether to take it or read the
file, giving each row its case type and status. A check that held the earlier row still applies to the same bytes
until a person has settled it.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, fields
from typing import Any

from ..extract import fields as f
from .limits import OWN_JUDGEMENT, finish

TOOL = "reuse_record"
_READ_WITH = "read_with"  # the conversion event naming what a row was read with
_SETTLED = ("Approved", "Exported")  # a person accepted the row as it stands
_SHOWN = (
    "page_from", "page_to", "kit_role", "doc_type", "title", "manufacturers", "suppliers", "languages",
    "jurisdiction", "revision_date", "version_number", "numbers", "sds_identifiers", "container",
    "incomplete", "case_type", "status", "review_reasons",
)
_EDITABLE_LABELS = {
    "title": "Title", "manufacturers": "Manufacturer", "suppliers": "Supplier", "languages": "Language",
    "jurisdiction": "Jurisdiction", "revision_date": "Revision date", "version_number": "Version number",
    "sds_identifiers": "Document number",
}


def _plain(value: Any) -> Any:
    """A record value without its evidence."""
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict) and "value" in value:
        return _plain(value["value"])
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items() if key in ("type", "value", "label")}
    return value


def _edited(value: Any) -> bool:
    if isinstance(value, list):
        return any(_edited(item) for item in value)
    return isinstance(value, dict) and (bool(value.get("edited")) or _edited(value.get("value")))


def _value_only(item: Any) -> Any:
    """A saved value without the marks a person's edit added to it."""
    known = {field.name for field in fields(f.Value)}
    return {key: val for key, val in item.items() if key in known} if isinstance(item, dict) else item


def mark_read_with(record: f.SdsRecord, read_with: str) -> None:
    """Note on a record the agent made which instructions and lessons it was read with."""
    record.conversion_events = [*record.conversion_events, {"rule": _READ_WITH, "value": read_with}]


def _read_with(row: dict[str, Any]) -> str | None:
    values = [e.get("value") for e in row.get("conversion_events") or [] if e.get("rule") == _READ_WITH]
    return values[-1] if values else None


def _as_record(row: dict[str, Any]) -> f.SdsRecord:
    """A saved row as a record, without the run's and the review screen's own keys."""
    known = {field.name for field in fields(f.SdsRecord)}
    data = {key: deepcopy(val) for key, val in row.items() if key in known}
    for name in ("title", "jurisdiction", "revision_date", "version_number"):
        if name in data:
            data[name] = _value_only(data[name])
    for name in ("manufacturers", "suppliers", "languages", "sds_identifiers"):
        if name in data:
            data[name] = [_value_only(item) for item in data[name]]
    if "numbers" in data:
        data["numbers"] = [{**n, "value": _value_only(n["value"])} for n in data["numbers"]]
        data["numbers"] = [{k: n.get(k) for k in ("type", "value", "label")} for n in data["numbers"]]
    return f.SdsRecord.from_dict(data)


@dataclass
class EarlierRecords:
    """The rows of the earlier file with the same bytes, as a person left them where one worked on them."""

    name: str
    rows: list[dict[str, Any]]
    reviewed: list[str | None]  # for each row the person's state on the review screen; None: no person's version
    reused: list[f.SdsRecord] | None = None  # set when the agent takes them
    run_id: str = ""  # the earlier run they come from; empty for an earlier file of this run

    def exact_repeat(self, file_name: str, read_with: str) -> list[f.SdsRecord] | None:
        """The rows of this file taken without the model, or None when the agent must look.

        Every earlier row must have been read with the instructions and lessons that apply now.
        """
        if any(_read_with(row) != read_with for row in self.rows):
            return None
        where = f" in run {self.run_id}" if self.run_id else ""
        hold = {
            "reason": f"Same file as {self.name}{where}: its rows were taken without reading it again",
            "check": f.REPEAT_REVIEW_CHECK, "field": "Document", "page": None, "mandatory": True,
        }
        return [
            self._row(row, state, file_name, case_type="Repeat", hold=hold, keep_judgement=True)
            for row, state in zip(self.rows, self.reviewed, strict=True)
        ]

    def facts(self) -> str:
        """The rows, numbered, for the agent to read. They hold text from a file."""
        lines = []
        for number, (row, state) in enumerate(zip(self.rows, self.reviewed, strict=True), 1):
            shown = {key: _plain(row.get(key)) for key in _SHOWN if row.get(key) not in (None, "", [])}
            person = f" (on the review screen: {state})" if state else ""
            edited = [name for name in _EDITABLE_LABELS if _edited(row.get(name))]
            if edited:
                person += f" (a person changed: {', '.join(edited)})"
            lines.append(f"Earlier record {number}{person}: {json.dumps(shown, ensure_ascii=False, default=str)}")
        return "\n".join(lines)

    def problem(self, action: dict[str, Any]) -> str | None:
        """Why the agent's choice is not well formed, or None."""
        given = action.get("records")
        wanted = list(range(1, len(self.rows) + 1))
        if not isinstance(given, list) or not all(isinstance(item, dict) for item in given):
            return f"give records: one entry for each earlier record ({wanted})"
        if sorted(str(item.get("record")) for item in given) != sorted(str(n) for n in wanted):
            return f"give each earlier record exactly once: {wanted}"
        for item in given:
            if item.get("status") not in ("Ready", "Needs Review"):
                return 'status must be "Ready" or "Needs Review"'
            if item.get("case_type") not in (None, *f.CASE_TYPES):
                return f"case_type must be null or one of {list(f.CASE_TYPES)}"
        return None

    def take(self, action: dict[str, Any], file_name: str) -> list[f.SdsRecord]:
        """The rows of this file: the earlier values, with the agent's case type and status."""
        chosen = {int(item["record"]): item for item in action["records"]}
        self.reused = []
        for number, (row, state) in enumerate(zip(self.rows, self.reviewed, strict=True), 1):
            choice = chosen[number]
            hold = None
            if choice["status"] != "Ready":
                why = str(choice.get("review_reason") or "").strip() or "no reason given"
                hold = {
                    "reason": f"Model asks for review: {why}", "check": "brain_model_review", "field": "Model",
                    "page": None, "mandatory": True,
                }
            self.reused.append(self._row(row, state, file_name, case_type=choice.get("case_type"), hold=hold))
        return self.reused

    def _row(
        self, row: dict[str, Any], state: str | None, file_name: str, *, case_type: str | None,
        hold: dict[str, Any] | None, keep_judgement: bool = False,
    ) -> f.SdsRecord:
        """One earlier row as a row of this file.

        keep_judgement: no agent judges the row again, so the earlier agent's own doubts hold it too.
        """
        record = _as_record(row)
        holds = []
        if state not in _SETTLED:
            changed = {label for name, label in _EDITABLE_LABELS.items() if _edited(row.get(name))}
            holds = [
                o for o in record.review_origins
                if (keep_judgement or o.get("check") not in OWN_JUDGEMENT) and o.get("field") not in changed
                # an earlier copy's note of where it was taken from: this row says its own
                and not (o.get("check") == f.REPEAT_REVIEW_CHECK and str(o.get("reason")).startswith("Same file as "))
            ]
        if hold is not None:
            holds.append(dict(hold))
        record.file_name = file_name
        record.case_type = case_type
        record.doubt_origins = [o for o in record.doubt_origins if o.get("check") == "brain_note"]
        record.doubts, record.review_origins, record.review_reasons = [], [], []
        record.status = "Not an SDS" if record.doc_type != "SDS" else None
        record.conversion_events = [*record.conversion_events, {"rule": "reused_record", "from": self.name}]
        finish(record, holds)
        return record
