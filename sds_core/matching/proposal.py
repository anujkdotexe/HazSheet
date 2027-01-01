"""The agent's proposal for one record, and the guards on it. Nothing here decides."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from agent_core.schema import closed, nullable

from ..brain.text import holds
from .models import Snapshot, latest_revision

EXISTING = "existing_document"
NEW_REVISION = "new_revision"
NO_MATCH = "no_match"
UNSURE = "unsure"
OUTCOME_LABELS = {EXISTING: "Existing document", NEW_REVISION: "New revision", NO_MATCH: "No match", UNSURE: "Unsure"}
DIFFERENT_PRODUCT = "different"


def _enum(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}


def _list(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": item}


_TEXT = {"type": "string"}
_EVIDENCE = closed({
    "label": _TEXT, "result": _enum("agrees", "partly agrees", "differs", "not found"),
    "record_value": _TEXT, "archive_value": _TEXT,
})
_SIGNAL = closed({"label": _TEXT, "result": _enum("agrees", "differs", "not found"), "archive_value": _TEXT})
PROPOSAL_SCHEMA = closed({
    "outcome": _enum(*OUTCOME_LABELS),
    "reasons": _list(_TEXT),
    "document_id": nullable("string"),
    "product_id": nullable("string"),
    "candidates": _list(closed({
        "document_id": _TEXT, "product": _enum("same", DIFFERENT_PRODUCT, "unclear"), "summary": _TEXT,
        "may_file_under": {"type": "boolean"}, "may_share_product": {"type": "boolean"},
        "evidence": _list(_EVIDENCE),
    })),
    "companies": _list(closed({
        "name": _TEXT, "also_printed": _list(_TEXT), "outcome": _enum("proposed", "choose", "check", "weak", "new"),
        "summary": _TEXT,
        "candidates": _list(closed({
            "company_id": _TEXT, "level": _enum("proposed", "check", "weak"), "summary": _TEXT,
            "signals": _list(_SIGNAL),
        })),
        "printed_lines": _list(_TEXT), "printed_domains": _list(_TEXT), "printed_phones": _list(_TEXT),
    })),
})


@dataclass
class DocumentCandidate:
    """An archive document the agent compared with the record."""

    document_id: str
    product_id: str
    product_name: str
    product: str  # same, different or unclear
    summary: str
    latest_revision_date: str
    evidence: list[dict[str, str]] = field(default_factory=list)


@dataclass
class ReferenceResult:
    """The proposed outcome for one record."""

    outcome: str
    label: str
    reasons: list[str]
    document_id: str | None = None
    candidates: list[DocumentCandidate] = field(default_factory=list)
    product_id: str | None = None  # the product on record a new document would belong to


@dataclass
class CompanyMatch:
    """The result for one printed company name."""

    name: str
    also_printed: list[str]
    outcome: str
    summary: str
    candidates: list[dict[str, Any]]
    printed_lines: list[str]
    printed_domains: list[str]
    printed_phones: list[str]


@dataclass
class Proposal:
    """Everything the agent proposes for one record. A person confirms or does not."""

    reference: ReferenceResult
    companies: list[CompanyMatch]
    allowed_documents: list[str]  # the documents the agent says this record may be filed under
    allowed_products: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Proposal:
        reference = dict(data["reference"])
        reference["candidates"] = [DocumentCandidate(**c) for c in reference["candidates"]]
        return cls(**{
            **data, "reference": ReferenceResult(**reference),
            "companies": [CompanyMatch(**c) for c in data["companies"]],
        })


def _guard(raw: dict[str, Any], names: list[str], page_texts: list[str], snapshot: Snapshot) -> None:
    """What the proposal points at exists: archive entries, printed names and quoted contact details."""
    documents = [c["document_id"] for c in raw["candidates"]]
    for document_id in documents:
        if document_id not in snapshot.documents:
            raise ValueError(f"{document_id} is not a document in the archive")
    if len(set(documents)) != len(documents):
        raise ValueError("list each document once")
    if raw["document_id"] and raw["document_id"] not in documents:
        raise ValueError("document_id must be one of your candidates")
    if raw["product_id"] and raw["product_id"] not in snapshot.products:
        raise ValueError(f"{raw['product_id']} is not a product in the archive")
    covered = [n for c in raw["companies"] for n in (c["name"], *c["also_printed"])]
    if sorted(covered) != sorted(names):
        raise ValueError(f"give every printed company name exactly once, as written: {names}")
    text = "\n".join(page_texts)
    for company in raw["companies"]:
        for candidate in company["candidates"]:
            if candidate["company_id"] not in snapshot.companies:
                raise ValueError(f"{candidate['company_id']} is not a company in the archive")
        for key in ("printed_lines", "printed_domains", "printed_phones"):
            for quoted in company[key]:
                if not holds(text, quoted):
                    raise ValueError(f"{key} of {company['name']} is not on the pages as written: {quoted}")


def read_proposal(raw: dict[str, Any], names: list[str], page_texts: list[str], snapshot: Snapshot) -> Proposal:
    """The guarded proposal, with names, dates and marks filled in from the archive itself."""
    _guard(raw, names, page_texts, snapshot)
    candidates = []
    for item in raw["candidates"]:
        document = snapshot.documents[item["document_id"]]
        latest = latest_revision(document)
        candidates.append(DocumentCandidate(
            document_id=document.document_id, product_id=document.product_id,
            product_name=snapshot.products[document.product_id].name, product=item["product"],
            summary=item["summary"],
            latest_revision_date=latest.revision_date if latest else "", evidence=item["evidence"],
        ))
    companies = [
        CompanyMatch(**{
            **entry,
            "candidates": [
                {**c, "name": snapshot.companies[c["company_id"]].name} for c in entry["candidates"]
            ],
        })
        for entry in raw["companies"]
    ]
    reference = ReferenceResult(
        outcome=raw["outcome"], label=OUTCOME_LABELS[raw["outcome"]], reasons=list(raw["reasons"]),
        document_id=raw["document_id"] or None, candidates=candidates, product_id=raw["product_id"] or None,
    )
    return Proposal(
        reference=reference, companies=companies,
        allowed_documents=[c["document_id"] for c in raw["candidates"] if c["may_file_under"]],
        allowed_products=list(dict.fromkeys(
            snapshot.documents[c["document_id"]].product_id for c in raw["candidates"] if c["may_share_product"]
        )),
    )
