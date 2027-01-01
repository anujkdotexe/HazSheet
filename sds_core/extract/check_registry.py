"""Registry of review-reason check names and their plain-language descriptions."""

from __future__ import annotations

from typing import Any

from . import fields as f

CHECK_DESCRIPTIONS: dict[str, str] = {
    "boundary_excluded_pages_check": "Non-SDS pages excluded from file",
    "boundary_several_check": "Multiple SDS documents in one file",
    "boundary_unclear_check": "SDS boundaries in file are unclear",
    "brain_date_not_printed": "The date read is not the printed date",
    "brain_hidden_text": "Value is in text that cannot be seen",
    "brain_logo_read": "Company name read from a logo",
    "brain_low_confidence": "The agent is not highly confident of a value",
    "brain_model_doubt": "The agent flagged a doubt",
    "brain_model_review": "The agent asked for a person to check this record",
    "brain_no_evidence": "A value has no page, quote and printed text",
    "brain_not_in_quote": "Printed value is not in its quote",
    "brain_quote_not_found": "Quote not found on the page",
    "brain_scanned_page": "Scanned page read from its image",
    "brain_value_differs": "Value differs from the printed text",
    "budget_stop_check": "The work was not finished because of the spending limit",
    "extraction_stopped_check": "Extraction stopped or failed before a full record was read",
    "kit_component_check": "Kit component relationship needs review",
    "kit_possible_check": "Document may be a multi-part kit",
    "kit_record_check": "Derived kit summary record requires review",
    "kit_revision_date_check": "Kit revision date could not be resolved",
    "kit_title_check": "Kit title could not be confirmed",
    f.NEAR_DUPLICATE_CHECK: "File is a near-duplicate of another file in the run",
    "page_limit_exceeded": "File exceeds the maximum page limit",
    "pages_not_extracted_check": "Some pages were not extracted",
    f.POSSIBLE_REPEAT_CHECK: "File may repeat an earlier file",
    f.REPEAT_IN_FILE_CHECK: "The file prints the same SDS again",
    f.REPEAT_REVIEW_CHECK: "File repeats an earlier file",
}


def list_check_metadata() -> list[dict[str, Any]]:
    """Return sorted check metadata; every reason is mandatory (approving needs a note)."""
    return [{"check": name, "label": label, "mandatory": True} for name, label in sorted(CHECK_DESCRIPTIONS.items())]


def has_mandatory_reasons(record_dict: dict[str, Any]) -> bool:
    """Return True when the record holds any review reason."""
    return bool(record_dict.get("review_origins") or record_dict.get("review_reasons"))
