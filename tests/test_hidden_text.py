"""Unseen text inside form objects is found; seen text there is not. Made-up PDF."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.read.pdf_reader import read_pdf


def _nested_forms(path: Path) -> None:
    """A page with a form inside a form, both moved and scaled, holding seen and unseen words."""
    doc = canvas.Canvas(str(path), pagesize=letter)
    doc.beginForm("inner")
    doc.setFillColorRGB(1, 1, 1)
    doc.drawString(0, 0, "White words in the inner form")
    doc.setFillColorRGB(0, 0, 0)
    doc.drawString(0, 20, "Black words in the inner form")
    doc.endForm()
    doc.beginForm("outer")
    doc.saveState()
    doc.translate(100, 100)
    doc.doForm("inner")
    doc.restoreState()
    doc.endForm()
    for n in range(6):
        doc.drawString(72, 720 - 20 * n, f"Made-up line {n} of an ordinary page of a safety data sheet.")
    doc.saveState()
    doc.translate(50, 300)
    doc.scale(1.5, 1.5)
    doc.doForm("outer")
    doc.restoreState()
    doc.showPage()
    doc.save()


class FormObjectTextTest(unittest.TestCase):
    def test_white_text_in_a_nested_form_is_flagged_and_black_text_is_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "forms.pdf"
            _nested_forms(path)
            page = read_pdf(path)["pages"][0]
        self.assertEqual(page.get("hidden_text"), "White words in the inner form")


if __name__ == "__main__":
    unittest.main()
