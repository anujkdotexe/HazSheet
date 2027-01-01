"""A fake model for runs: a test gives the record it wants and the agent submits it in one step. All data is made up."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import replace
from typing import Any

from sds_core.runtime.model import FakeModel

_EMPTY = {"value": None, "as_written": None, "page": None, "quote": None, "reason": None, "confidence": "high"}


def _value(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict) or item.get("value") is None:
        return dict(_EMPTY)
    return {
        "value": item["value"], "as_written": item.get("as_written") or item["value"], "page": item.get("page"),
        "quote": item.get("quote"), "reason": "labelled on the page", "confidence": "high",
    }


def _language(item: Any) -> dict[str, Any]:
    found = _value(item)
    value, quote = str(found["value"] or "").casefold(), str(found["quote"] or "").casefold()
    if value and (quote == value or value not in quote):
        found.update(quote=None, page=None, as_written=found["value"])  # a language needs no printed line
    return found


def _date(item: Any) -> dict[str, Any]:
    found = _value(item)
    text = str(found["value"] or "")
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    us = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    month = day = year = None
    if iso:
        year, month, day = (int(p) for p in iso.groups())
    elif us:
        month, day, year = (int(p) for p in us.groups())
        if month > 12:  # printed day first
            month, day = day, month
    return {**found, "day": day, "month": month, "year": year}


def submit_reply(reply: str) -> str:
    """Turn a short record reply into the agent's submit action; any other reply is returned as it is."""
    try:
        data = json.loads(reply)
    except ValueError:
        return reply
    if not isinstance(data, dict) or "doc_type" not in data or "tool" in data:
        return reply
    jurisdiction, revision = _value(data.get("jurisdiction")), _date(data.get("revision_date"))
    doubts = list(data.get("doubts") or [])
    record = {
        "doc_type": data["doc_type"],
        "title": _value(data.get("title")),
        "manufacturers": [_value(v) for v in data.get("manufacturers") or []],
        "suppliers": [_value(v) for v in data.get("suppliers") or []],
        "company_from_logo": False,
        "languages": [_language(v) for v in data.get("languages") or []],
        "jurisdiction": jurisdiction,
        "jurisdiction_source": (data.get("jurisdiction_source") or "stated") if jurisdiction["value"] else None,
        "revision_date": revision,
        "revision_date_kind": (data.get("revision_date_kind") or "revision") if revision["value"] else None,
        "version_number": _value(data.get("version_number")),
        "numbers": [
            {"type": n["type"], "value": _value(n.get("value")), "label": n.get("label")}
            for n in data.get("numbers") or []
        ],
        "sds_identifiers": [_value(v) for v in data.get("sds_identifiers") or []],
        "container": data.get("container") or "Single",
        "has_exposure_scenario": bool(data.get("has_exposure_scenario")),
        "starting_page": data.get("starting_page"),
        "format_type": data.get("format_type") or "16-section",
        "sections_found": data.get("sections_found") or 16,
        "incomplete": bool(data.get("incomplete")),
        "several_sds": bool(data.get("other_sds")),
        "this_sds": data.get("this_sds"),
        "other_sds": data.get("other_sds") or [],
        "doubts": doubts,
        "status": "Needs Review" if doubts else "Ready",
        "review_reason": "; ".join(doubts) or None,
    }
    # What the agent is instructed to do: one named company fills both fields, a non-SDS keeps only its type.
    record["manufacturers"] = record["manufacturers"] or deepcopy(record["suppliers"])
    record["suppliers"] = record["suppliers"] or deepcopy(record["manufacturers"])
    if record["doc_type"] != "SDS":
        record.update({k: dict(_EMPTY) for k in ("title", "jurisdiction", "version_number")})
        record.update({k: [] for k in ("manufacturers", "suppliers", "languages", "numbers", "sds_identifiers")})
        record["revision_date"] = _date(None)
        record.update(dict.fromkeys((
            "jurisdiction_source", "revision_date_kind", "container", "has_exposure_scenario", "starting_page",
            "format_type", "sections_found", "incomplete",
        )))
    return json.dumps({"tool": "submit", "reason": "the pages settle it", "notes": None, "record": record})


def _converted(reply: Any) -> Any:
    if isinstance(reply, dict) and isinstance(reply.get("text"), str):
        return {**reply, "text": submit_reply(reply["text"])}
    return submit_reply(reply) if isinstance(reply, str) else reply


def is_gap_warning(messages: list) -> bool:
    """True when submit has just returned a record to say what is empty or cut."""
    return "nothing was submitted yet" in str(messages[-1].get("content"))


class AgentModel(FakeModel):
    """FakeModel whose record replies are submitted by the agent."""

    def __init__(self, replies: Any = None, **kwargs: Any) -> None:
        if isinstance(replies, str):
            replies = submit_reply(replies)
        elif isinstance(replies, list):
            replies = [_converted(r) for r in replies]
        super().__init__(replies, **kwargs)
        self._last: Any = None

    def generate(self, messages: list, response_schema: dict[str, Any] | None = None) -> Any:
        """Told of a gap the made-up record intends, submit the same again without using up a reply."""
        if self._last is None or not is_gap_warning(messages):
            self._last = super().generate(messages, response_schema)
        return self._last


def with_others(reply: str, own: tuple[int, int], *others: tuple[int, int]) -> str:
    """The same short reply from an agent that found further SDS in the file: its own pages, then theirs."""
    data = json.loads(reply)
    data["this_sds"] = {"page_from": own[0], "page_to": own[1]}
    data["other_sds"] = [{"page_from": a, "page_to": b} for a, b in others]
    return json.dumps(data)


_MATCH_RE = re.compile(
    r"(?:same as (?:those|that) of|similar to that of|identical to that of) (.+?)(?:, listed| \(similarity| of the same file)"
)


class JudgingModel(AgentModel):
    """An agent that calls a file a repeat when the task says it matches something read before.

    With no reply left for such a file it submits its last record again, as an agent reading the same text would.
    """

    last: str | None = None

    def generate(self, messages: list[dict[str, str]], *args: Any, **kwargs: Any) -> Any:
        text = "\n".join(str(m.get("content")) for m in messages)
        found = _MATCH_RE.search(text) if "This matches what was read before" in text else None
        if found and not self.replies and self.last:
            self.replies = [self.last]
        response = super().generate(messages, *args, **kwargs)
        self.last = response.text
        if found is None:
            return response
        try:
            action = json.loads(response.text)
            record = action["record"]
        except (ValueError, KeyError, TypeError):
            return response
        reason = f"Repeats {found.group(1)}"
        record["case_type"] = "Possible repeat" if "is similar to" in text else "Repeat"
        if record["doc_type"] != "SDS":  # its status only says whether the type is sure
            return replace(response, text=json.dumps(action))
        record["status"] = "Needs Review"
        record["review_reason"] = "; ".join(p for p in (reason, record.get("review_reason")) if p)
        return replace(response, text=json.dumps(action))
