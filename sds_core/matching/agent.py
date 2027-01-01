"""The agent's comparison of one record with the archive. It proposes; a person confirms."""

from __future__ import annotations

import json
import secrets
from dataclasses import asdict
from functools import partial
from typing import Any

from agent_core import schema
from agent_core.loop import Agent, Observation, Session, run_agent
from agent_core.schema import fence, nullable

from ..agents.limits import get_agent_limits
from ..agents.permissions import AGENT_PERMISSIONS
from ..brain.words import load_instructions
from .models import Incoming, Snapshot
from .proposal import PROPOSAL_SCHEMA, Proposal, read_proposal
from .search import search_archive
from .settings import MatchingSettings

NAME = "brain"  # the same agent that reads the file
_PERMISSION = "brain_filing"  # what it may call while comparing: nothing that writes
_ARGUMENTS = {
    "query": nullable("string"),
    "skip": nullable("integer"),
    "pages": {"type": ["array", "null"], "items": {"type": "integer"}},
    "proposal": {"anyOf": [PROPOSAL_SCHEMA, {"type": "null"}]},
}


class ComparisonError(Exception):
    """The agent ended without a proposal."""


def printed_names(record: Incoming) -> list[str]:
    """Every printed company name, each written form once."""
    return list(dict.fromkeys(record.company_names))


class _Desk:
    def __init__(self, record: Incoming, page_texts: list[str], snapshot: Snapshot, tag: str) -> None:
        self.record = record
        self.page_texts = page_texts
        self.snapshot = snapshot
        self.tag = tag
        self.proposal: Proposal | None = None

    def search_archive(self, action: dict[str, Any]) -> Observation:
        found = search_archive(
            self.snapshot, str(action.get("query") or ""), action.get("skip") or 0, self.record.content_key
        )
        return Observation(
            fence(self.tag, json.dumps(found, ensure_ascii=False)),
            f"{len(found['documents'])} of {found['documents_total']} documents",
        )

    def get_pages(self, action: dict[str, Any]) -> Observation:
        wanted = [p for p in action.get("pages") or [] if isinstance(p, int) and 1 <= p <= len(self.page_texts)]
        if not wanted:
            return Observation(f"Give pages between 1 and {len(self.page_texts)}.", "no page given")
        limit = get_agent_limits(NAME).max_pages_per_request
        blocks = "\n".join(f"--- PAGE {p} ---\n{self.page_texts[p - 1]}" for p in wanted[:limit])
        return Observation(fence(self.tag, blocks), f"pages {wanted[:limit]}")

    def accept(self, action: dict[str, Any]) -> str | None:
        raw = action.get("proposal")
        if not isinstance(raw, dict):
            return "give your proposal"
        try:
            self.proposal = read_proposal(raw, printed_names(self.record), self.page_texts, self.snapshot)
        except (ValueError, KeyError, TypeError) as exc:
            return str(exc)
        return None


def _instructions(tag: str, tools: tuple[str, ...], settings: MatchingSettings) -> str:
    facts = [f"Size codes of {supplier}: {', '.join(codes)}." for supplier, codes in settings.size_code_rules]
    return "\n\n".join([load_instructions("matching"), "\n".join(facts), schema.step_instructions(tag, tools, also_data=", and every image,")])


def _task(record: Incoming, page_texts: list[str], snapshot: Snapshot, tag: str, text_pages: int) -> str:
    values = {k: v for k, v in asdict(record).items() if k not in ("content_key", "cover_pages") and v}
    pages = "\n".join(f"--- PAGE {n} ---\n{t}" for n, t in enumerate(page_texts[:text_pages], 1))
    seen = f"The first pages of its {len(page_texts)}:\n{fence(tag, pages)}" if pages.strip() else "No page text."
    return (
        f"Compare this record with the archive ({len(snapshot.documents)} documents, {len(snapshot.companies)} "
        f"companies).\n{fence(tag, json.dumps(values, ensure_ascii=False))}\n"
        f"Printed company names: {json.dumps(printed_names(record), ensure_ascii=False)}\n{seen}"
    )


def propose_filing(
    session: Session, record: Incoming, page_texts: list[str], snapshot: Snapshot, settings: MatchingSettings
) -> Proposal:
    """Let the agent compare the record with the archive and return its guarded proposal."""
    tag = f"sds_data_{secrets.token_hex(8)}"
    desk = _Desk(record, page_texts, snapshot, tag)
    names = AGENT_PERMISSIONS[_PERMISSION]
    agent = Agent(
        name=NAME, instructions=_instructions(tag, names, settings),
        action_schema=schema.action_schema(names, _ARGUMENTS),
        tools={"search_archive": desk.search_archive, "get_pages": desk.get_pages}, final_tool="submit",
        accept=desk.accept, limits=get_agent_limits(NAME), allowed=names, fence=partial(fence, tag), plain_args=("pages",),
    )
    outcome = run_agent(session, agent, _task(record, page_texts, snapshot, tag, settings.text_pages))
    if outcome.status != "done" or desk.proposal is None:
        raise ComparisonError(f"The agent ended without a proposal ({outcome.reason}).")
    return desk.proposal
