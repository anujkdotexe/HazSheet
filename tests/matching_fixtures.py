"""Made-up SDS files and model replies for the matching API tests."""

from __future__ import annotations

import json
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from tests.agent_replies import AgentModel

_COMPARING = "# Comparing a record with the archive"


def company_entry(name: str, company_id: str = "", level: str = "proposed", **changes: object) -> dict:
    """The agent's finding for one printed company name."""
    candidates = [{"company_id": company_id, "level": level, "summary": "Compared.", "signals": [
        {"label": "Company name", "result": "agrees", "archive_value": name},
    ]}] if company_id else []
    return {
        "name": name, "also_printed": [], "outcome": level if company_id else "new", "summary": "Compared.",
        "candidates": candidates, "printed_lines": [], "printed_domains": [], "printed_phones": [], **changes,
    }


def candidate_entry(document_id: str, product: str = "same", **changes: object) -> dict:
    """The agent's finding for one archive document."""
    return {
        "document_id": document_id, "product": product, "summary": "Compared.",
        "may_file_under": product != "different", "may_share_product": product != "different",
        "evidence": [{"label": "Product name", "result": "agrees", "record_value": "A", "archive_value": "A"}],
        **changes,
    }


def proposal(outcome: str, *, document_id: str | None = None, candidates: list | None = None,
             companies: list | None = None, **changes: object) -> dict:
    """A whole proposal of the agent."""
    return {
        "outcome": outcome, "reasons": ["Compared with the archive."], "document_id": document_id,
        "product_id": None, "candidates": candidates or [], "companies": companies or [],
        **changes,
    }


def action(tool: str, **arguments: object) -> str:
    """One step of the agent while it compares."""
    empty = {"query": None, "skip": None, "pages": None, "proposal": None}
    return json.dumps({"tool": tool, "reason": "compare", "notes": None, **empty, **arguments})


class FilingModel(AgentModel):
    """Reads files with its record replies; when asked to compare with the archive, submits its proposal."""

    proposed: dict | None = None
    comparisons = 0

    def generate(self, messages: list, *args: object, **kwargs: object) -> object:
        if self.proposed is not None and _COMPARING in str(messages[0].get("content")):
            type(self).comparisons += 1
            self.replies = [action("submit", proposal=self.proposed)]
        return super().generate(messages, *args, **kwargs)


def sds_lines(title: str, article: str, sds_number: str, company: str, address: list[str], date: str) -> list[str]:
    """Section 1 of a made-up SDS."""
    return [
        "SAFETY DATA SHEET", f"Revision date: {date}", "1. Identification of the substance",
        f"Product name: {title}", f"Product code: {article}", f"SDS number: {sds_number}",
        company, *address, "2. Hazards identification", "Signal word: Warning",
    ]


def write_pdf(path: Path, lines: list[str]) -> None:
    """One page with one printed line per item."""
    page = canvas.Canvas(str(path), pagesize=letter)
    for number, line in enumerate(lines):
        page.drawString(72, 720 - 18 * number, line)
    page.showPage()
    page.save()


def reply(title: str, article: str, sds_number: str, company: str, date: str) -> str:
    """The model reply that reads those values from the page."""

    def value(text: str, quote: str) -> dict[str, object]:
        return {"value": text, "as_written": text, "page": 1, "quote": quote, "basis": "explicit"}

    return json.dumps({
        "doc_type": "SDS",
        "title": value(title, f"Product name: {title}"),
        "manufacturers": [value(company, company)],
        "suppliers": [value(company, company)],
        "languages": [value("English", "SAFETY DATA SHEET")],
        "jurisdiction": value("United Kingdom", "United Kingdom"),
        "jurisdiction_source": "stated",
        "revision_date": value(date, f"Revision date: {date}"),
        "revision_date_kind": "revision",
        "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
        "numbers": [{"type": "Mfr Part Number", "label": "Product code",
                     "value": value(article, f"Product code: {article}")}],
        "sds_identifiers": [value(sds_number, f"SDS number: {sds_number}")],
        "container": "Single",
        "has_exposure_scenario": False,
        "starting_page": None,
        "format_type": "16-section",
        "incomplete": False,
        "sections_found": 2,
    })
