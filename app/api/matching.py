"""Referencing, company matching and record creation for one of the caller's review records.

The archive is reached through `sds_core.matching.archive.Archive`, so another system can be plugged in.
Every function takes the caller's user ID and only reads that user's records, files and archive entries.
The agent compares the record with the archive, except for an exact match, which is proposed without the model.
The proposal is kept until the record or the archive changes.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from fastapi import status

from agent_core.loop import Session
from sds_core.brain.version import BRAIN_PROMPT_VERSION
from sds_core.matching.agent import ComparisonError, propose_filing
from sds_core.matching.archive import Archive, ArchiveChangedError, Filing
from sds_core.matching.creation import (
    ACTION_LABELS,
    ADD_REVISION,
    Choices,
    FilingRefusedError,
    Plan,
    apply_plan,
    build_plan,
)
from sds_core.matching.exact import exact_match
from sds_core.matching.models import (
    Incoming,
    Snapshot,
    incoming_from_record,
    latest_revision,
)
from sds_core.matching.proposal import Proposal
from sds_core.matching.settings import MatchingSettings, load_matching_settings
from sds_core.memory.reflect import protected_model
from sds_core.read.pdf_reader import read_pdf
from sds_core.runtime.spend.budget import BudgetExceededError
from sds_core.runtime.spend.monthly_ledger import MonthlyLedgerError
from sds_core.runtime.trace import TraceWriter

from .files import _resolve_owned_run_pdf
from .matching_kits import (
    FILEABLE_LIFECYCLES,
    KitLink,
    kit_link,
    sibling_documents,
)
from .review import ReviewValidationError, validate_safe_id
from .runs import RunManager, RunValidationError
from .store import AppStore

_logger = logging.getLogger(__name__)

_COMPARING = threading.Lock()  # two requests for one record must not both pay for a comparison
_NO_TEXT_NOTE = "The pages have no readable text, so contact details were not compared."


@dataclass
class _Context:
    row: dict[str, Any]
    record: dict[str, Any]
    incoming: Incoming
    page_texts: list[str]
    kit: KitLink | None = None  # the component documents of a kit record


def _load(store: AppStore, archive: Archive, data_dir: Path, record_id: str, user_id: str) -> _Context:
    row = store.get_review_record(record_id, user_id) if validate_safe_id(record_id) else None
    if row is None:
        raise ReviewValidationError(status.HTTP_404_NOT_FOUND, "Record not found")
    record = json.loads(row["current_record_json"])
    run_file = store.get_run_file(row["run_id"], row["file_id"], user_id)
    content_key = f"{run_file['sha256']}:{row['page_from']}-{row['page_to']}" if run_file else ""
    incoming = incoming_from_record(record, file_name=row["file_name"], content_key=content_key)
    kit = None
    owner = load_matching_settings().archive_owner(user_id)
    if record.get("kit_role") == "Component":
        incoming.sibling_ids = sibling_documents(
            store, archive, row=row, record=record, user_id=user_id, owner=owner
        )
    if record.get("kit_role") == "Kit":
        kit = kit_link(store, archive, row=row, record=record, user_id=user_id, owner=owner)
        incoming.parts, incoming.component_ids = kit.names, kit.document_ids
        incoming.cover_pages = list(record.get("kit_cover_pages") or [])
    return _Context(row, record, incoming, _page_texts(store, data_dir, row, user_id), kit)


def _page_texts(store: AppStore, data_dir: Path, row: dict[str, Any], user_id: str) -> list[str]:
    """The text layer of the record's own pages."""
    try:
        _, pdf_path = _resolve_owned_run_pdf(
            store, data_dir=data_dir, run_id=row["run_id"], file_id=row["file_id"], user_id=user_id
        )
    except ReviewValidationError:
        _logger.warning("No stored file for record %s; contact details are not compared.", row["record_id"])
        return []
    result = read_pdf(pdf_path)
    if not result.get("ok"):
        _logger.warning("Could not read the file of record %s: %s", row["record_id"], result.get("error_type"))
        return []
    pages = result.get("pages") or []
    if row["page_from"] >= 1 and row["page_to"] >= row["page_from"]:  # otherwise the whole file is the record
        pages = pages[row["page_from"] - 1 : row["page_to"]]
    return [str(p.get("text") or "") for p in pages]


def _kit_reason(context: _Context) -> str | None:
    """Why a kit document cannot be written yet: it holds its parts' documents, so they come first."""
    if context.record.get("kit_role") != "Kit":
        return None  # a part is its own document, filed the normal way
    if context.kit is None:
        return "The parts of this kit were not identified. A person has to file it."
    return context.kit.problem


def _not_fileable_reason(context: _Context) -> str | None:
    record, row = context.record, context.row
    if record.get("doc_type") != "SDS":
        return "Only an SDS can be filed."
    kit_reason = _kit_reason(context)
    if kit_reason:
        return kit_reason
    if row["lifecycle"] not in FILEABLE_LIFECYCLES:
        return "Approve the record in review first."
    if row["rerun_conflict"] or row["rerun_removed"]:
        return "A newer result is waiting in review."
    return None


def _input_key(context: _Context, snapshot: Snapshot) -> str:
    """What a saved comparison depends on: the record's values, the archive and the instructions."""
    payload = [asdict(context.incoming), snapshot.change, sorted(snapshot.documents), BRAIN_PROMPT_VERSION]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _saved(store: AppStore, context: _Context, snapshot: Snapshot, user_id: str) -> Proposal | None:
    text = store.get_matching_proposal(context.row["record_id"], user_id, _input_key(context, snapshot))
    return Proposal.from_dict(json.loads(text)) if text else None


def get_matching(
    store: AppStore, archive: Archive, *, data_dir: Path, record_id: str, user_id: str
) -> dict[str, Any]:
    """Everything the person needs to decide: the saved proposal, if the record was compared, and what blocks."""
    context = _load(store, archive, data_dir, record_id, user_id)
    settings = load_matching_settings()
    filing = archive.filings(settings.archive_owner(user_id)).get(record_id)
    incoming = context.incoming
    result: dict[str, Any] = {
        "record_id": record_id,
        "run_id": context.row["run_id"],
        "file_name": context.row["file_name"],
        "lifecycle": context.row["lifecycle"],
        "values": asdict(incoming),
        "blocked_reason": _not_fileable_reason(context),
        "can_add_address": True,
        "filing": asdict(filing) if filing else None,
        "reference": None,
        "companies": [],
        "text_note": None if any(t.strip() for t in context.page_texts) else _NO_TEXT_NOTE,
    }
    for internal in ("content_key", "component_ids", "cover_pages", "sibling_ids"):
        result["values"].pop(internal)
    if context.kit is not None:
        result["kit"] = {"parts": [asdict(p) for p in context.kit.parts]}
    if filing is not None:
        return result
    proposal = _saved(store, context, archive.snapshot(settings.archive_owner(user_id)), user_id)
    if proposal is None:
        return result
    shown = proposal.to_dict()
    result["reference"] = shown["reference"]
    result["companies"] = shown["companies"]
    result["actions"] = [{"value": k, "label": v} for k, v in ACTION_LABELS.items()]
    result["allowed_documents"] = proposal.allowed_documents
    result["allowed_products"] = proposal.allowed_products
    result["add_revision_action"] = ADD_REVISION
    return result


def compare_record(
    manager: RunManager, archive: Archive, *, record_id: str, user_id: str, no_cap: bool
) -> dict[str, Any]:
    """Compare the record with the archive and keep the proposal. Nothing is written to the archive."""
    with _COMPARING:
        return _compare_record(manager, archive, record_id=record_id, user_id=user_id, no_cap=no_cap)


def _compare_record(
    manager: RunManager, archive: Archive, *, record_id: str, user_id: str, no_cap: bool
) -> dict[str, Any]:
    store, data_dir = manager.store, manager.settings.data_dir
    context = _load(store, archive, data_dir, record_id, user_id)
    settings = load_matching_settings()
    owner = settings.archive_owner(user_id)
    snapshot = archive.snapshot(owner)
    if record_id not in archive.filings(owner) and _saved(store, context, snapshot, user_id) is None:
        if context.record.get("doc_type") != "SDS":
            raise ReviewValidationError(status.HTTP_409_CONFLICT, "Only an SDS can be filed.")
        proposal = exact_match(context.incoming, snapshot, in_kit=bool(context.record.get("kit_role")))
        if proposal is None:
            proposal = _ask_agent(manager, context, snapshot, settings, no_cap=no_cap)
        else:
            _trace_exact_match(manager, context)
        store.save_matching_proposal(
            record_id=record_id, user_id=user_id, run_id=context.row["run_id"],
            input_key=_input_key(context, snapshot), proposal_json=json.dumps(proposal.to_dict()),
        )
    return get_matching(store, archive, data_dir=data_dir, record_id=record_id, user_id=user_id)


def _trace_exact_match(manager: RunManager, context: _Context) -> None:
    run_dir = manager.settings.data_dir / "runs" / context.row["run_id"]
    TraceWriter(run_dir / "matching_trace.jsonl").log_decision(
        run_id=context.row["run_id"], file_id=context.row["record_id"], agent="code", step=0, tool="exact_match",
        result_summary="existing_document proposed without a model call",
        reason="one archive document fits exactly", event_type="verdict",
    )


def _ask_agent(
    manager: RunManager, context: _Context, snapshot: Snapshot, settings: MatchingSettings, *, no_cap: bool
) -> Proposal:
    """One run of the agent, under the run budget and the monthly limit."""
    budget = manager.run_preferences().get("default_run_budget_usd")
    run_dir = manager.settings.data_dir / "runs" / context.row["run_id"]
    try:
        model = manager.model_for_one_call(budget, no_cap=True if budget is None else no_cap)
        if budget is None and getattr(model, "is_hosted", False) and not no_cap:
            budget = settings.budget_usd  # a hosted comparison never runs without a cap unless asked to
        session = Session(
            model=protected_model(model, run_dir / "matching_spend", budget), run_id=context.row["run_id"],
            file_id=context.row["record_id"], events=[], trace=TraceWriter(run_dir / "matching_trace.jsonl"),
        )
        return propose_filing(session, context.incoming, context.page_texts, snapshot, settings)
    except RunValidationError as exc:
        raise ReviewValidationError(exc.status_code, exc.detail) from exc
    except BudgetExceededError as exc:
        raise ReviewValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc
    except MonthlyLedgerError as exc:
        raise ReviewValidationError(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc)) from exc
    except ComparisonError as exc:
        raise ReviewValidationError(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    except Exception as exc:  # whatever the model client raises
        _logger.exception("Comparing record %s with the archive failed", context.row["record_id"])
        raise ReviewValidationError(
            status.HTTP_502_BAD_GATEWAY, "The record could not be compared. Try again."
        ) from exc


def _plan(
    store: AppStore, archive: Archive, *, data_dir: Path, record_id: str, user_id: str, choices: Choices
) -> Plan:
    context = _load(store, archive, data_dir, record_id, user_id)
    settings = load_matching_settings()
    reason = _not_fileable_reason(context)
    if reason:
        raise ReviewValidationError(status.HTTP_409_CONFLICT, reason)
    owner = settings.archive_owner(user_id)
    if record_id in archive.filings(owner):
        raise ReviewValidationError(status.HTTP_409_CONFLICT, "This record is already filed.")
    snapshot = archive.snapshot(owner)
    proposal = _saved(store, context, snapshot, user_id)
    if proposal is None:
        raise ReviewValidationError(
            status.HTTP_409_CONFLICT, "Compare this record with the archive first: the record or the archive changed."
        )
    try:
        return build_plan(
            archive=archive, snapshot=snapshot, record_id=record_id, record=context.incoming,
            proposal=proposal, choices=choices, settings=settings,
        )
    except FilingRefusedError as exc:
        raise ReviewValidationError(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc


def prepare_filing(
    store: AppStore, archive: Archive, *, data_dir: Path, record_id: str, user_id: str, choices: Choices
) -> dict[str, Any]:
    """Show what would be written for these choices. Writes nothing."""
    return _plan(
        store, archive, data_dir=data_dir, record_id=record_id, user_id=user_id, choices=choices
    ).to_dict()


def create_filing(
    store: AppStore,
    archive: Archive,
    *,
    data_dir: Path,
    record_id: str,
    user_id: str,
    choices: Choices,
    token: str,
) -> Filing:
    """Write exactly what the person approved, then verify it."""
    plan = _plan(store, archive, data_dir=data_dir, record_id=record_id, user_id=user_id, choices=choices)
    changed = "The record or the archive changed. Prepare it again."
    if plan.token != token:
        raise ReviewValidationError(status.HTTP_409_CONFLICT, changed)
    try:
        owner = load_matching_settings().archive_owner(user_id)
        return apply_plan(archive, owner, plan, filed_by=user_id)
    except ArchiveChangedError as exc:
        raise ReviewValidationError(status.HTTP_409_CONFLICT, str(exc)) from exc


def archive_overview(store: AppStore, archive: Archive, *, user_id: str) -> dict[str, Any]:
    """The caller's archive entries and their approved SDS records with whether each is filed."""
    settings = load_matching_settings()
    owner = settings.archive_owner(user_id)
    snapshot = archive.snapshot(owner)
    filings = archive.filings(owner)
    filed_by: dict[str, set[str]] = {}
    for filing in filings.values():
        for item_id in (filing.document_id, *filing.created_ids):
            filed_by.setdefault(item_id, set()).add(filing.filed_by)
    records = []
    for row in store.list_user_review_records_with_runs(user_id):
        record = row["current_record"]
        if row["lifecycle"] not in FILEABLE_LIFECYCLES or record.get("doc_type") != "SDS":
            continue
        filing = filings.get(row["record_id"])
        records.append({
            "record_id": row["record_id"],
            "file_name": row["file_name"],
            "title": str((record.get("title") or {}).get("value") or ""),
            "document_id": filing.document_id if filing else None,
            "verified": filing.verified if filing else None,
        })
    documents = []
    for document in snapshot.documents.values():
        product = snapshot.products[document.product_id]
        documents.append({
            **document.to_dict(),
            "product_name": product.name,
            "article_numbers": product.article_numbers,
            "company_names": [snapshot.companies[i].name for i in product.company_ids if i in snapshot.companies],
            "parts": product.parts,
            "component_ids": (latest_revision(document) or document.revisions[-1]).component_ids,
            "filed_by": ", ".join(sorted(filed_by.get(document.document_id, ()))),
        })
    return {
        "records": records,
        "documents": documents,
        "companies": [
            {**c.to_dict(), "filed_by": ", ".join(sorted(filed_by.get(c.company_id, ())))}
            for c in snapshot.companies.values()
        ],
        "shared": settings.shared_archive,
    }
