"""What code checks on a submitted record. The agent decides everything else.

Code holds a record only when its evidence does not exist in the file as the agent says, or when the agent itself asks
for review, doubts, or is not sure. Notes are shown to the agent in check_draft and never hold anything.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..extract import fields as f
from .dates import parts_are_printed, two_digit_year, unsettled_order
from .pages import Pages
from .record import build_record, formatted_date, given, read_date, submitted_values
from .text import cut_off, holds, squash
from .words import Words, load_words

_JUDGED_VALUE_FIELDS = ("Jurisdiction", "Language", "Revision date")  # the standard form is the agent's judgement
OWN_JUDGEMENT = ("brain_model_doubt", "brain_model_review", "brain_low_confidence")
# The agent is told of these before its record is taken.
GAPS = ("brain_field_empty", "brain_value_cut", "brain_form_name")
# Fields the form requires that only the agent can fill.
_REQUIRED = {
    "title": "Title", "manufacturers": "Manufacturer", "suppliers": "Supplier", "languages": "Language",
    "jurisdiction": "Jurisdiction", "container": "Container",
}
_NAME_FIELDS = ("Title", "Manufacturer", "Supplier")


@dataclass
class Verdict:
    """A record, what holds it, and notes for the agent to consider."""

    record: f.SdsRecord
    problems: list[dict[str, Any]] = field(default_factory=list)
    notes: list[dict[str, Any]] = field(default_factory=list)


def _item(check: str, field_name: str, reason: str, page: int | None = None) -> dict[str, Any]:
    return {"reason": reason, "check": check, "field": field_name, "page": page, "mandatory": True}


def _logo_reading(
    raw: dict[str, Any], label: str, printed: str, page: int, pages: Pages, viewed: set[int]
) -> bool:
    """A company the agent says it read from a logo, on a page image it was shown, and that no page text holds.

    Such a value is held either way, as nothing in the file's text proves it; this only says why.
    """
    return (
        label in ("Manufacturer", "Supplier") and bool(raw.get("company_from_logo")) and page in viewed
        and all(pages.finds(number, printed) is None for number in pages.texts)
    )


def _evidence(
    raw: dict[str, Any], pages: Pages, looked_at: set[int], events: list[dict[str, Any]], viewed: set[int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every value must be printed where the agent says: in the page text, or on the page image."""
    problems: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    for label, item in submitted_values(raw):
        page, quote = item.get("page"), str(item.get("quote") or "").strip()
        printed = str(item.get("as_written") or "").strip()
        if label == "Language" and not quote:
            continue  # a language needs no printed line
        if page not in pages.texts or not quote or not printed:
            problems.append(_item("brain_no_evidence", label, f"{label} has no page, quote and printed text", page))
            continue
        if not holds(quote, printed) and squash(printed) not in squash(quote):
            problems.append(_item("brain_not_in_quote", label, f"{label} as printed is not in its quote", page))
        value = str(item.get("value"))
        if label not in _JUDGED_VALUE_FIELDS and squash(value) not in squash(printed):
            problems.append(_item("brain_value_differs", label, f"{label} differs from the printed text", page))
        where = pages.finds(page, quote)
        if where == "rows":
            notes.append(_item(
                "brain_rebuilt_row", label,
                f"{label} stands only in a rebuilt table row on page {page}; such rows can pair unrelated cells", page,
            ))
        elif where is None:
            if _logo_reading(raw, label, printed, page, pages, viewed):
                problems.append(_item(
                    "brain_logo_read", label,
                    f"{label} was read from a logo on page {page}; no text of the file names it, so a person checks it",
                    page,
                ))
            elif page in pages.scanned and page in viewed:
                events.append({"rule": "read_from_page_image", "field": label, "page": page, "from": quote})
            else:
                problems.append(_item("brain_quote_not_found", label, f"{label}: quote not found on page {page}", page))
        hidden = getattr(pages.texts[page], "hidden", "")
        if hidden and holds(hidden, printed):
            problems.append(_item("brain_hidden_text", label, f"{label} is in text that cannot be seen", page))
    return problems, notes


def _date(raw: dict[str, Any], pages: Pages, words: Words) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The date submitted must be the printed one; the rest about dates is the agent's judgement."""
    item = raw["revision_date"]
    if not given(item):
        return [], []
    page = item.get("page")
    if read_date(item) is None or not parts_are_printed(item, words):
        return [_item("brain_date_not_printed", "Revision date", "The date read is not the printed date", page)], []
    notes = []
    jurisdiction = str((raw.get("jurisdiction") or {}).get("value") or "")
    order = unsettled_order(item, jurisdiction, [str(t) for t in pages.texts.values()], words)
    if order:
        notes.append(_item("brain_date_order", "Revision date", f"Day and month order: {order}", page))
    if two_digit_year(item):
        notes.append(_item("brain_two_digit_year", "Revision date", "The century is not printed", page))
    return [], notes


def _own_verdict(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """The agent itself must say Ready, raise no doubt and be highly confident of every value."""
    why = None if raw["status"] == "Ready" else str(raw.get("review_reason") or "").strip() or "no reason given"
    # a doubt that is also the reason given for review is said once
    found = [_item("brain_model_doubt", "Model", f"Model doubt: {doubt}") for doubt in raw["doubts"]]
    if why is not None and why not in [str(doubt).strip() for doubt in raw["doubts"]]:
        found.append(_item("brain_model_review", "Model", f"Model asks for review: {why}"))
    found += [
        _item("brain_low_confidence", label, f"Model is not highly confident of {label}", item.get("page"))
        for label, item in submitted_values(raw) if item.get("confidence") != "high"
    ]
    return found


def _lost_values(raw: dict[str, Any], earlier: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A field that had a value in a checked draft and has none now; a reworded or corrected value is not lost."""
    now = {label for label, _ in submitted_values(raw)}
    gone = sorted({label for draft in earlier for label, _ in submitted_values(draft)} - now)
    return [_item("brain_value_dropped", label, f"{label} was in a draft you checked and is gone") for label in gone]


def record_gaps(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Required fields left empty, and values that are only a piece of what their quote prints."""
    found = []
    for key, label in _REQUIRED.items():
        item = raw.get(key)
        values = item if isinstance(item, list) else [item]
        if not (item if key == "container" else any(given(v) for v in values)):
            found.append(_item("brain_field_empty", label, f"{label} is required on the form and is empty"))
    for label, item in submitted_values(raw):
        value, quote = str(item.get("value") or ""), str(item.get("quote") or "")
        if label not in _JUDGED_VALUE_FIELDS and cut_off(value, quote, a_name=label in _NAME_FIELDS):
            found.append(_item(
                "brain_value_cut", label,
                f"{label} {value!r} is only a piece of the quoted text {quote!r}", item.get("page"),
            ))
    return found


def _form_notes(raw: dict[str, Any], run_date: date, words: Words) -> list[dict[str, Any]]:
    """Where what the agent wrote differs from the form's way of writing it. Code changes neither."""
    found = []
    name = str((raw.get("jurisdiction") or {}).get("value") or "").strip()
    usual = words.jurisdiction_names.get(name.casefold())
    if usual and usual != name:
        found.append(_item("brain_form_name", "Jurisdiction", f"The form writes {name!r} as {usual!r}"))
    return found


def _state_notes(raw: dict[str, Any], pages: Pages, looked_at: set[int]) -> list[dict[str, Any]]:
    """What the reader noticed about the pages the values come from."""
    found = []
    for label, item in submitted_values(raw):
        page = item.get("page")
        text = pages.texts.get(page, "")
        if getattr(text, "image_unchecked", False) and page not in looked_at:
            found.append(_item("brain_image_page", label,
                               f"Page {page} is mostly an image and you have not looked at it", page))
        columns = getattr(text, "column_conflicts", ())
        if page not in looked_at and any(holds(c, str(item.get("as_written") or "")) for c in columns):
            found.append(_item("brain_columns", label, f"{label} may belong to another column on page {page}", page))
    return found


def judge(
    raw: dict[str, Any],
    pages: Pages,
    *,
    file_name: str,
    run_date: date,
    looked_at: set[int],
    viewed: set[int] | None = None,
    checked_drafts: list[dict[str, Any]],
) -> Verdict:
    """Build the record for a well-formed submission and say what holds it."""
    words = load_words()
    record = build_record(raw, file_name=file_name, page_count=pages.count)
    if record.doc_type != "SDS":
        # The other fields are cleared, so how sure the agent was of them says nothing.
        problems = [p for p in _own_verdict(raw) if p["check"] != "brain_low_confidence"]
        record.status = "Not an SDS"
        notes = []
        if any(words.sds_title.search(str(t)) for t in pages.texts.values()):
            notes.append(_item("brain_says_sds", "Document", "The file calls itself a Safety Data Sheet"))
    else:
        events: list[dict[str, Any]] = []
        problems, notes = _evidence(raw, pages, looked_at, events, viewed or set())
        date_problems, date_notes = _date(raw, pages, words)
        problems += date_problems + _own_verdict(raw)
        notes += date_notes + record_gaps(raw) + _form_notes(raw, run_date, words)
        notes += _state_notes(raw, pages, looked_at) + _lost_values(raw, checked_drafts)
        record.conversion_events.extend(events)
    if pages.scanned:
        # The model's own reading is the only text of such a page, so a quote proves little.
        listed = ", ".join(str(page) for page in pages.scanned)
        problems.append(_item(
            "brain_scanned_page", "Document",
            f"Scanned page {listed}: read from the image, so a person checks the values against it", pages.scanned[0],
        ))
        if record.status == "Ready":
            record.status = "Needs Review"
    for label, item in submitted_values(raw):
        note = f"{label}: {item.get('confidence')} confidence. {item.get('reason') or ''}".strip()
        record.doubt_origins.append(
            {"reason": note, "check": "brain_note", "field": label, "page": item.get("page"), "causes_review": False}
        )
    finish(record, problems)
    return Verdict(record=record, problems=problems, notes=notes)


def finish(record: f.SdsRecord, holding: list[dict[str, Any]]) -> None:
    """Set the status from what holds the record; a later hold is added the same way."""
    seen = {o["reason"] for o in record.review_origins}
    for origin in holding:
        if origin["reason"] in seen:
            continue
        seen.add(origin["reason"])
        record.review_origins.append(dict(origin))
        record.review_reasons.append(origin["reason"])
        record.doubt_origins.append(dict(origin))
        record.doubts.append(origin["reason"])
    if record.status not in ("Failed", "Not Done"):
        if record.review_reasons:
            record.status = "Needs Review"
        elif record.status != "Not an SDS":
            record.status = "Ready"
