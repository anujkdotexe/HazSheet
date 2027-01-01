"""Prepare a record from a person's choices, write it to the archive, and verify what was written.

Nothing here decides: every company and the document need the person's choice, among what the agent proposed. Code
checks that the entries exist, that no file is written twice, and writes what was confirmed.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any

from .archive import COMPANY, DOCUMENT, PRODUCT, Archive, Filing
from .models import Address, Company, Document, Incoming, Product, Revision, Snapshot
from .proposal import UNSURE, CompanyMatch, Proposal
from .settings import MatchingSettings

LINK_EXISTING = "link_existing"
ADD_REVISION = "add_revision"
NEW_DOCUMENT = "new_document"
ACTION_LABELS = {
    LINK_EXISTING: "Link to a document on record",
    ADD_REVISION: "Add as a revision of a document on record",
    NEW_DOCUMENT: "Add as a new document",
}
NEW_COMPANY = "new"


class FilingRefusedError(Exception):
    """A choice is missing or cannot be written."""


@dataclass
class CompanyChoice:
    """A person's answer for one printed company name."""

    name: str
    company_id: str  # an archive company ID, or "new"
    website: str = ""
    street: str = ""
    city: str = ""
    postcode: str = ""
    country: str = ""


@dataclass
class Choices:
    """Everything a person chose for one record."""

    action: str
    document_id: str = ""
    product_id: str = ""  # for a new document of a product on record
    companies: list[CompanyChoice] = field(default_factory=list)


@dataclass
class Plan:
    """What will be written, shown to the person before they approve it."""

    action: str
    summary: list[str]
    items: list[Company | Product | Document]
    filing: Filing
    change: int
    token: str = ""
    warning: str = ""
    component_ids: list[str] = field(default_factory=list)  # the documents a kit holds

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "summary": self.summary,
            "warning": self.warning,
            "document_id": self.filing.document_id,
            "token": self.token,
        }


def _chosen_address(choice: CompanyChoice) -> Address:
    return Address(choice.street.strip(), choice.city.strip(), choice.postcode.strip(), choice.country.strip())


class _Builder:
    def __init__(self, archive: Archive, snapshot: Snapshot, record: Incoming, proposal: Proposal) -> None:
        self.archive = archive
        self.snapshot = copy.deepcopy(snapshot)
        self.record = record
        self.proposal = proposal
        self.items: list[Company | Product | Document] = []
        self.created: list[str] = []
        self.chosen: dict[str, str] = {}  # printed company name to the archive company chosen for it
        self.summary: list[str] = []

    def add_new(self, kind: str, item: Company | Product | Document, item_id: str) -> None:
        store = {COMPANY: self.snapshot.companies, PRODUCT: self.snapshot.products, DOCUMENT: self.snapshot.documents}
        store[kind][item_id] = item
        self.items.append(item)
        self.created.append(item_id)

    def companies(self, choices: list[CompanyChoice], matches: list[CompanyMatch]) -> list[str]:
        by_name = {c.name: c for c in choices}
        ids: list[str] = []
        for match in matches:
            choice = by_name.get(match.name)
            if choice is None:
                raise FilingRefusedError(f"Choose a company for {match.name}.")
            if choice.company_id == NEW_COMPANY:
                ids.append(self._new_company(choice, match))
            elif choice.company_id in {c["company_id"] for c in match.candidates}:
                ids.append(choice.company_id)
                self._add_address(choice, match)
                self.summary.append(
                    f"{match.name}: use company {choice.company_id} "
                    f"({self.snapshot.companies[choice.company_id].name})."
                )
            else:
                raise FilingRefusedError(f"{choice.company_id} is not a proposed company for {match.name}.")
            self.chosen.update(dict.fromkeys((match.name, *match.also_printed), ids[-1]))
        return list(dict.fromkeys(ids))

    def _add_address(self, choice: CompanyChoice, match: CompanyMatch) -> None:
        """A company a person says has moved gets the new address; the old one is kept."""
        address = _chosen_address(choice)
        company = self.snapshot.companies[choice.company_id]
        if address == Address() or address in company.addresses:
            return
        company.addresses.append(address)
        self.items.append(company)
        self.summary.append(f"{match.name}: add the new address to {company.company_id} and keep the old one.")

    def _new_company(self, choice: CompanyChoice, match: CompanyMatch) -> str:
        company_id = self.archive.new_id(self.snapshot, COMPANY)
        website = choice.website.strip()
        company = Company(
            company_id=company_id,
            name=match.name,
            website=website,
            email_domains=list(match.printed_domains),
            phones=list(match.printed_phones),
            addresses=[_chosen_address(choice)],
        )
        self.add_new(COMPANY, company, company_id)
        self.summary.append(f"{match.name}: create company {company_id}.")
        return company_id

    def manufacturer_ids(self) -> list[str]:
        """The chosen companies that the record names as manufacturer."""
        return list(dict.fromkeys(
            company_id for name, company_id in self.chosen.items() if name in self.record.manufacturer_names
        ))

    def revision(self, company_ids: list[str]) -> Revision:
        return Revision(
            revision_date=self.record.revision_date, version=self.record.version,
            file_name=self.record.file_name, content_key=self.record.content_key,
            company_ids=company_ids,
            component_ids=list(self.record.component_ids), cover_pages=list(self.record.cover_pages),
        )

    def kit_lines(self, document_id: str) -> None:
        """Say which documents a kit document holds and which cover pages stay with it."""
        if self.record.component_ids:
            self.summary.append(f"Document {document_id} holds documents {', '.join(self.record.component_ids)}.")
        if self.record.cover_pages:
            pages = ", ".join(str(p) for p in self.record.cover_pages)
            self.summary.append(f"Cover page {pages} stays with document {document_id}.")

    def link_existing(self, document_id: str) -> str:
        """Link without changing anything."""
        self.summary.append(f"Link this record to document {document_id}. Nothing on record changes.")
        return self.snapshot.documents[document_id].product_id

    def add_revision(self, document_id: str, company_ids: list[str], choices: Choices) -> str:
        document = self.snapshot.documents[document_id]
        if any(r.content_key and r.content_key == self.record.content_key for r in document.revisions):
            raise FilingRefusedError("This file is already on that document. Link it instead.")
        document.revisions.append(self.revision(company_ids))
        self.summary.append(
            f"Add this revision to document {document_id}."
        )
        self.kit_lines(document_id)
        self.items.append(document)
        return document.product_id

    def new_document(self, choices: Choices, company_ids: list[str]) -> tuple[str, str]:
        key = self.record.content_key
        if key and any(r.content_key == key for d in self.snapshot.documents.values() for r in d.revisions):
            raise FilingRefusedError("This file is already on record. Link it instead.")
        product_id = choices.product_id
        if product_id and product_id not in self.proposal.allowed_products:
            raise FilingRefusedError(f"{product_id} is not a proposed product for this record.")
        if not product_id:
            if not self.record.title:
                raise FilingRefusedError("The record has no product name.")
            product_id = self.archive.new_id(self.snapshot, PRODUCT)
            product = Product(
                product_id, self.record.title, list(self.record.article_numbers), company_ids, self.record.is_kit,
                parts=list(self.record.parts) if self.record.is_kit else [],
                manufacturer_ids=self.manufacturer_ids(),
            )
            self.add_new(PRODUCT, product, product_id)
            self.summary.append(f"Create product {product_id} ({self.record.title}).")
        document_id = self.archive.new_id(self.snapshot, DOCUMENT)
        document = Document(
            document_id=document_id, product_id=product_id, sds_numbers=list(self.record.sds_numbers),
            jurisdiction=self.record.jurisdiction, language=self.record.language,
            revisions=[self.revision(company_ids)],
        )
        self.add_new(DOCUMENT, document, document_id)
        self.summary.append(f"Create document {document_id}.")
        self.kit_lines(document_id)
        return document_id, product_id


def build_plan(
    *,
    archive: Archive,
    snapshot: Snapshot,
    record_id: str,
    record: Incoming,
    proposal: Proposal,
    choices: Choices,
    settings: MatchingSettings,
) -> Plan:
    """Turn a person's choices into the exact entries that would be written."""
    builder = _Builder(archive, snapshot, record, proposal)
    if choices.action in (LINK_EXISTING, ADD_REVISION) and choices.document_id not in proposal.allowed_documents:
        raise FilingRefusedError("Choose one of the documents proposed for this record.")
    company_ids: list[str] = []
    if choices.action == LINK_EXISTING:
        document_id = choices.document_id
        product_id = builder.link_existing(document_id)
    elif choices.action in (ADD_REVISION, NEW_DOCUMENT):
        if not record.company_names:
            raise FilingRefusedError("The record has no company. Add it in review first.")
        company_ids = builder.companies(choices.companies, proposal.companies)
        if choices.action == ADD_REVISION:
            document_id = choices.document_id
            product_id = builder.add_revision(document_id, company_ids, choices)
        else:
            document_id, product_id = builder.new_document(choices, company_ids)
    else:
        raise FilingRefusedError("Choose what to do with the document.")
    filing = Filing(
        record_id=record_id, action=choices.action, document_id=document_id, product_id=product_id,
        company_ids=company_ids, created_ids=builder.created,
    )
    plan = Plan(choices.action, builder.summary, builder.items, filing, snapshot.change)
    plan.component_ids = list(record.component_ids)
    if choices.action == ADD_REVISION and proposal.reference.outcome == UNSURE:
        plan.warning = (
            f"The comparison was unsure. Check that this belongs to document {document_id} before you approve."
        )
    plan.token = _token(plan, record, choices)
    return plan


def _token(plan: Plan, record: Incoming, choices: Choices) -> str:
    """Identifies exactly what the person saw: record values, choices, entries and archive state."""
    payload = {
        "record": asdict(record),
        "choices": asdict(choices),
        "items": [i.to_dict() for i in plan.items],
        "change": plan.change,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def apply_plan(archive: Archive, owner: str, plan: Plan, filed_by: str = "") -> Filing:
    """Write an approved plan, then read it back and compare every entry."""
    plan.filing.filed_by = filed_by or owner
    archive.write(owner, plan.items, plan.filing, plan.change)
    return verify(archive, owner, plan)


def verify(archive: Archive, owner: str, plan: Plan) -> Filing:
    """Check the stored entries and links against the plan and store the result."""
    stored = archive.snapshot(owner)
    checks: list[dict[str, Any]] = []
    for item in plan.items:
        if isinstance(item, Company):
            item_id, found = item.company_id, stored.companies.get(item.company_id)
        elif isinstance(item, Product):
            item_id, found = item.product_id, stored.products.get(item.product_id)
        else:
            item_id, found = item.document_id, stored.documents.get(item.document_id)
        checks.append({"check": f"{item_id} saved as prepared", "ok": found == item})
    document = stored.documents.get(plan.filing.document_id)
    checks.append({
        "check": f"{plan.filing.document_id} belongs to product {plan.filing.product_id}",
        "ok": document is not None and document.product_id == plan.filing.product_id
        and plan.filing.product_id in stored.products,
    })
    checks.extend(
        {"check": f"Company {company_id} exists", "ok": company_id in stored.companies}
        for company_id in plan.filing.company_ids
    )
    checks.extend(
        {"check": f"Part document {part_id} is on record", "ok": part_id in stored.documents}
        for part_id in plan.component_ids
    )
    plan.filing.checks = checks
    plan.filing.verified = all(c["ok"] for c in checks)
    archive.save_checks(owner, plan.filing)
    return plan.filing
