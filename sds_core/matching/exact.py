"""The exact archive match, the one comparison settled without the model.

It only ever proposes `existing_document`, when exactly one archive document fits: the same file is on record, or
the article and SDS numbers, the companies, the jurisdiction, the language, the revision date and the version all
match. A missing value, another revision, a conflicting number, a kit or a second fitting document goes to the
agent. Nothing is guessed, and a person still confirms before anything is written.
"""

from __future__ import annotations

from .models import Document, Incoming, Revision, Snapshot, latest_revision
from .normalise import title_key
from .proposal import (
    EXISTING,
    OUTCOME_LABELS,
    CompanyMatch,
    DocumentCandidate,
    Proposal,
    ReferenceResult,
)

_NOTE = "Exact match found without the model."


def _name_key(name: str) -> str:
    """A company name ignoring case and spacing, and nothing else."""
    return "".join(name.split()).casefold()


def _text_key(text: str) -> str:
    return text.strip().casefold()


def _numbers(values: list[str]) -> set[str]:
    return {v.strip() for v in values if v.strip()}


def _company_ids(record: Incoming, snapshot: Snapshot) -> dict[str, str] | None:
    """Each printed company name with the one archive company of that name; None when a name has none or several."""
    found = {}
    for name in record.company_names:
        same = [c.company_id for c in snapshot.companies.values() if _name_key(c.name) == _name_key(name)]
        if len(same) != 1:
            return None
        found[name] = same[0]
    return found


def _conflicting_number(record: Incoming, document: Document, snapshot: Snapshot) -> bool:
    on_record = (snapshot.products[document.product_id].article_numbers, document.sds_numbers)
    return any(
        _numbers(mine) and _numbers(theirs) and _numbers(mine) != _numbers(theirs)
        for mine, theirs in zip((record.article_numbers, record.sds_numbers), on_record, strict=True)
    )


def _values_match(record: Incoming, document: Document, snapshot: Snapshot) -> Revision | None:
    """The newest revision on record when every compared value is present and the same, else None."""
    latest = latest_revision(document)
    companies = _company_ids(record, snapshot)
    product = snapshot.products[document.product_id]
    required = (record.jurisdiction, record.language, record.revision_date, record.version)
    if latest is None or not companies or not all(v.strip() for v in required):
        return None
    numbers = (_numbers(record.article_numbers), _numbers(record.sds_numbers))
    if not any(numbers) or numbers != (_numbers(product.article_numbers), _numbers(document.sds_numbers)):
        return None
    if set(companies.values()) != set(latest.company_ids or product.company_ids):
        return None
    same = (
        (record.jurisdiction, document.jurisdiction), (record.language, document.language),
        (record.revision_date, latest.revision_date), (record.version, latest.version),
    )
    return latest if all(_text_key(a) == _text_key(b) for a, b in same) else None


def _row(label: str, mine: str, theirs: str, agrees: bool | None = None) -> dict[str, str]:
    if agrees is None:
        agrees = _text_key(mine) == _text_key(theirs)
    result = "not found" if not (mine and theirs) else "agrees" if agrees else "differs"
    return {"label": label, "result": result, "record_value": mine, "archive_value": theirs}


def _evidence(
    record: Incoming, document: Document, revision: Revision, snapshot: Snapshot, same_file: bool
) -> list[dict[str, str]]:
    product = snapshot.products[document.product_id]
    company_ids = revision.company_ids or product.company_ids
    names = [snapshot.companies[i].name for i in company_ids if i in snapshot.companies]
    rows = [
        _row("Product name", record.title, product.name, title_key(record.title) == title_key(product.name)),
        _row("Article number", ", ".join(record.article_numbers), ", ".join(product.article_numbers),
             _numbers(record.article_numbers) == _numbers(product.article_numbers)),
        _row("SDS number", ", ".join(record.sds_numbers), ", ".join(document.sds_numbers),
             _numbers(record.sds_numbers) == _numbers(document.sds_numbers)),
        _row("Company", ", ".join(record.company_names), ", ".join(names),
             {_name_key(n) for n in record.company_names} == {_name_key(n) for n in names}),
        _row("Jurisdiction", record.jurisdiction, document.jurisdiction),
        _row("Language", record.language, document.language),
        _row("Revision date", record.revision_date, revision.revision_date),
        _row("Version", record.version, revision.version),
    ]
    if same_file:
        rows.append(_row("File content", "This file", revision.file_name, True))
    return rows


def _company(name: str, company_id: str | None, snapshot: Snapshot) -> CompanyMatch:
    """The company card of one printed name. Only the name was compared, so a person checks it."""
    if company_id is None:
        outcome, summary, candidates = "new", f"{_NOTE} No single company on record has this name.", []
    else:
        stored = snapshot.companies[company_id].name
        outcome, summary = "check", f"{_NOTE} Only the name was compared, not the address or contact details."
        candidates = [{
            "company_id": company_id, "name": stored, "level": "check", "summary": "Same name.",
            "signals": [{"label": "Company name", "result": "agrees", "archive_value": stored}],
        }]
    return CompanyMatch(
        name=name, also_printed=[], outcome=outcome, summary=summary, candidates=candidates,
        printed_lines=[], printed_domains=[], printed_phones=[],
    )


def exact_match(record: Incoming, snapshot: Snapshot, *, in_kit: bool = False) -> Proposal | None:
    """The proposal for an exact match, or None when the agent must compare."""
    if in_kit or record.is_kit:
        return None
    fits: dict[str, tuple[Revision, bool]] = {}
    for document in snapshot.documents.values():
        on_file = [r for r in document.revisions if record.content_key and r.content_key == record.content_key]
        if on_file:
            fits[document.document_id] = (on_file[0], True)
        elif (revision := _values_match(record, document, snapshot)) is not None:
            fits[document.document_id] = (revision, False)
    if len(fits) != 1:
        return None
    [(document_id, (revision, same_file))] = fits.items()
    document = snapshot.documents[document_id]
    product = snapshot.products[document.product_id]
    if product.is_kit or any(r.component_ids for r in document.revisions):
        return None
    if _conflicting_number(record, document, snapshot):
        return None
    why = (
        "This very file is on record." if same_file else
        "The article and SDS numbers, company, jurisdiction, language, revision date and version are those on record."
    )
    latest = latest_revision(document)
    candidate = DocumentCandidate(
        document_id=document_id, product_id=product.product_id, product_name=product.name, product="same",
        summary=f"{_NOTE} {why}",
        latest_revision_date=latest.revision_date if latest else "",
        evidence=_evidence(record, document, revision, snapshot, same_file),
    )
    ids = _company_ids(record, snapshot) or {}
    return Proposal(
        reference=ReferenceResult(
            outcome=EXISTING, label=OUTCOME_LABELS[EXISTING],
            reasons=[_NOTE, why, "Check it before you confirm."],
            document_id=document_id, candidates=[candidate], product_id=None,
        ),
        companies=[_company(name, ids.get(name), snapshot) for name in dict.fromkeys(record.company_names)],
        allowed_documents=[document_id], allowed_products=[product.product_id],
    )
