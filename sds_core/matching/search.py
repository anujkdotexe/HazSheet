"""Read-only search of the archive: what an entry holds, for the agent to compare. It decides nothing."""

from __future__ import annotations

from typing import Any

from .models import Snapshot
from .normalise import title_key, words

PAGE_SIZE = 8


def _document(snapshot: Snapshot, document_id: str, content_key: str) -> dict[str, Any]:
    document = snapshot.documents[document_id]
    product = snapshot.products[document.product_id]
    revisions = []
    for revision in document.revisions:
        shown = {"revision_date": revision.revision_date, "version": revision.version,
                 "file_name": revision.file_name}
        if content_key and revision.content_key == content_key:
            shown["same_file_on_record"] = True
        if revision.component_ids:
            shown["holds_documents"] = revision.component_ids
        revisions.append(shown)
    return {
        "document_id": document_id, "product_id": product.product_id, "product_name": product.name,
        "article_numbers": product.article_numbers, "sds_numbers": document.sds_numbers,
        "jurisdiction": document.jurisdiction, "language": document.language,
        "is_kit": product.is_kit, "kit_parts": product.parts,
        "company_ids": product.company_ids, "manufacturer_ids": product.manufacturer_ids, "revisions": revisions,
    }


def _matches(wanted: list[str], values: list[str]) -> bool:
    """Any word of the query in any value, or the query run together inside a value run together."""
    held = {w for value in values for w in words(value)}
    joined = "".join(wanted)
    return bool(held & set(wanted)) or any(joined in title_key(value).replace(" ", "") for value in values)


def search_archive(snapshot: Snapshot, query: str, skip: int = 0, content_key: str = "") -> dict[str, Any]:
    """Documents and companies that share a word or number with the query; all of them for an empty query."""
    wanted = words(query)
    documents, companies = [], []
    for document_id, document in sorted(snapshot.documents.items()):
        product = snapshot.products[document.product_id]
        values = [document_id, product.product_id, product.name, *product.article_numbers, *document.sds_numbers,
                  *product.parts, *[r.file_name for r in document.revisions],
                  *[snapshot.companies[i].name for i in product.company_ids if i in snapshot.companies]]
        same = bool(content_key) and any(r.content_key == content_key for r in document.revisions)
        if not wanted or same or _matches(wanted, values):
            documents.append(document_id)
    for company_id, company in sorted(snapshot.companies.items()):
        values = [company_id, company.name, company.website, *company.email_domains, *company.phones,
                  *[v for a in company.addresses for v in (a.street, a.city, a.postcode, a.country)]]
        if not wanted or _matches(wanted, values):
            companies.append(company_id)
    start = max(0, skip)
    shown = documents[start:start + PAGE_SIZE]
    holders = [i for d in shown for i in snapshot.products[snapshot.documents[d].product_id].company_ids]
    found = list(dict.fromkeys([*[i for i in holders if i in snapshot.companies], *companies[start:start + PAGE_SIZE]]))
    return {
        "documents": [_document(snapshot, i, content_key) for i in shown],
        "documents_total": len(documents),
        "companies": [snapshot.companies[i].to_dict() for i in found],
        "companies_matching": len(companies),
    }
