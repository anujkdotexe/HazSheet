"""A value read across columns is flagged. All text is made up."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.extract import fields as f
from sds_core.read.pdf_reader import read_pdf

SECTION_NAMES = [
    "IDENTIFICATION", "HAZARDS IDENTIFICATION", "COMPOSITION", "FIRST-AID MEASURES", "FIRE-FIGHTING MEASURES",
    "ACCIDENTAL RELEASE MEASURES", "HANDLING AND STORAGE", "EXPOSURE CONTROLS", "PHYSICAL PROPERTIES", "STABILITY",
    "TOXICOLOGICAL INFORMATION", "ECOLOGICAL INFORMATION", "DISPOSAL", "TRANSPORT", "REGULATORY", "OTHER INFORMATION",
]
Draw = list[tuple[float, float, str]]


def _write_pdf(pages: list[Any], path: Path) -> None:
    """Write a PDF: a page is a text block (top-down lines) or a list of (x, y, text) items."""
    doc = canvas.Canvas(str(path), pagesize=letter)
    for page in pages:
        doc.setFont("Helvetica", 10)
        items = page if isinstance(page, list) else [(54, 750 - 13 * i, ln) for i, ln in enumerate(page.splitlines())]
        for x, y, text in items:
            doc.drawString(x, y, text)
        doc.showPage()
    doc.save()


def _read(pages: list[Any]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "made_up.pdf"
        _write_pdf(pages, path)
        return read_pdf(path)


class ColumnPairingTests(unittest.TestCase):
    """Symptom 2: column_pairing_check on clean pages."""

    @staticmethod
    def _conflicts(draw: Draw) -> list[str]:
        return _read([draw])["pages"][0].get("column_conflicts") or []

    def test_a_plain_label_value_table_is_not_flagged(self) -> None:
        draw = [(54, 740 - 14 * i, label) for i, label in enumerate(["Product name:", "Product code:", "Manufacturer:"])]
        draw += [(250, 740 - 14 * i, v) for i, v in enumerate(["Demo Cleaner A", "DC-100", "Alpha Chemical Co"])]
        self.assertEqual(self._conflicts(draw), [])

    def test_labels_side_by_side_over_their_values_are_not_flagged(self) -> None:
        draw = [(54, 740, "Product name:"), (250, 740, "Manufacturer:"), (54, 728, "Demo Cleaner A"), (250, 728, "Alpha Co")]
        self.assertEqual(self._conflicts(draw), [])

    def test_a_value_row_followed_by_a_numbered_heading_is_not_flagged(self) -> None:
        """Changed (was PIN: flagged); '1.2 ...' is a heading, not a shifted value."""
        draw = [(54, 740, "Product name:"), (200, 740, "Demo Cleaner A"), (54, 726, "1.2 Relevant identified uses")]
        self.assertEqual(self._conflicts(draw), [])

    def test_a_footer_number_followed_by_the_page_counter_is_not_flagged(self) -> None:
        """Changed (was PIN: flagged); 'Page 10 of 10' is a page counter, not a shifted value."""
        draw = [(54, 60, "SDS No:"), (200, 60, "ABC-123"), (54, 47, "Page 10 of 10")]
        self.assertEqual(self._conflicts(draw), [])

    def test_a_value_like_short_line_under_the_label_is_flagged(self) -> None:
        draw = [(54, 740, "Manufacturer:"), (250, 740, "Alpha Co"), (54, 726, "Zeta Trading Ltd.")]
        self.assertEqual(self._conflicts(draw), ["Alpha Co"])

    def test_the_other_columns_value_on_the_labels_row_is_flagged(self) -> None:
        draw = [(300, 714, "Importer:"), (300, 700, "Zeta Trading Ltd."), (72, 700, "Manufacturer:"), (72, 686, "Boreal Reagents Corp.")]
        self.assertIn("Zeta Trading Ltd.", self._conflicts(draw))


def _evidence(kind: str, value: str, as_written: str, quote: str) -> f.JurisdictionEvidence:
    return f.JurisdictionEvidence(kind=kind, value=f.Value(value=value, as_written=as_written, page=1, quote=quote, basis="explicit"))






if __name__ == "__main__":
    unittest.main()
