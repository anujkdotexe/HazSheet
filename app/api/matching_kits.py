"""The component documents of a kit record.

Each component is matched and filed as its own document first. The kit document then holds those component
documents, so it cannot be filed until every component record is approved and filed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from sds_core.matching.archive import Archive
from sds_core.matching.models import incoming_from_record

from .store import AppStore

FILEABLE_LIFECYCLES = ("Approved", "Exported")

_NOT_APPROVED = "Not approved yet"
_NOT_FILED = "Not filed yet"
_CHECK_FAILED = "Filed, but its check failed"
_FILED = "Filed"

_NO_PARTS = "The parts of this kit were not identified. A person has to file it."
_PARTS_FIRST = "Approve and file every part of this kit first."
_SHARED_DOCUMENT = "Two parts of this kit are filed under the same document. A person has to check them."


@dataclass(frozen=True)
class KitPart:
    """One component record of a kit and the document it is filed under, if any."""

    record_id: str
    name: str
    state: str
    document_id: str = ""
    revision_date: str = ""


@dataclass
class KitLink:
    """What a kit record takes from its components, and why it cannot be filed yet."""

    parts: list[KitPart] = field(default_factory=list)
    problem: str | None = None

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.parts]

    @property
    def document_ids(self) -> list[str]:
        return [p.document_id for p in self.parts if p.document_id]


def _components(
    store: AppStore, row: dict[str, Any], record: dict[str, Any], user_id: str
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """The component rows, with their records, of the kit that `record` belongs to."""
    for other in store.list_review_records(row["run_id"], user_id):
        part = json.loads(other["current_record_json"])
        if part.get("kit_role") == "Component" and part.get("kit_id") == record.get("kit_id"):
            yield other, part


def sibling_documents(
    store: AppStore, archive: Archive, *, row: dict[str, Any], record: dict[str, Any], user_id: str, owner: str
) -> list[str]:
    """The documents the other parts of this component's kit are filed under."""
    filings = archive.filings(owner)
    return [
        filings[other["record_id"]].document_id
        for other, _ in _components(store, row, record, user_id)
        if other["record_id"] != row["record_id"] and other["record_id"] in filings
    ]


def kit_link(
    store: AppStore, archive: Archive, *, row: dict[str, Any], record: dict[str, Any], user_id: str, owner: str
) -> KitLink:
    """The components of the kit record in `row`, with the documents they are filed under."""
    filings = archive.filings(owner)
    snapshot = archive.snapshot(owner)
    parts: list[KitPart] = []
    for other, part in _components(store, row, record, user_id):
        incoming = incoming_from_record(part)
        filing = filings.get(other["record_id"])
        document = snapshot.documents.get(filing.document_id) if filing else None
        if other["lifecycle"] not in FILEABLE_LIFECYCLES or other["rerun_conflict"] or other["rerun_removed"]:
            state = _NOT_APPROVED
        elif document is None:
            state = _NOT_FILED
        else:
            state = _FILED if filing.verified else _CHECK_FAILED
        product = snapshot.products.get(document.product_id) if document else None
        name = incoming.title or (product.name if product else "Part without a name")
        parts.append(KitPart(
            record_id=other["record_id"], name=name, state=state,
            document_id=document.document_id if document else "", revision_date=incoming.revision_date,
        ))
    link = KitLink(parts)
    if not parts:
        link.problem = _NO_PARTS
    elif any(p.state != _FILED for p in parts):
        link.problem = _PARTS_FIRST
    elif len(set(link.document_ids)) != len(parts):
        link.problem = _SHARED_DOCUMENT
    return link
