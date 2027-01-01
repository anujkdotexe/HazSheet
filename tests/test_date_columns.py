"""A labelled line whose label and value come from different columns needs review."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.extract import fields as f
from sds_core.read.pdf_reader import read_pdf

PROSE = "This made-up paragraph gives the page enough ordinary text to be read."
Draw = list[tuple[float, float, str]]


def _read(draw: Draw, pages_before: int = 0) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "page.pdf"
        doc = canvas.Canvas(str(path), pagesize=letter)
        for _ in range(pages_before):
            doc.drawString(72, 760, PROSE)
            doc.showPage()
        doc.drawString(72, 760, PROSE)
        for x, y, text in draw:
            doc.drawString(x, y, text)
        doc.save()
        return read_pdf(path)


def _record(field: str, quote: str, value: str, page: int = 1) -> f.SdsRecord:
    record = f.SdsRecord(file_name="page.pdf", page_from=1, page_to=1)
    val = f.Value(value=value, as_written=value, page=page, quote=quote, basis="explicit")
    if field == "Manufacturer":
        record.manufacturers = [val]
    elif field == "Version number":
        record.version_number = val
    elif field == "Number":
        record.numbers = [f.Number(type="Mfr Part Number", value=val)]
    else:
        record.revision_date = val
    return record




def _joined(label_x: float, other_x: float, other_label: str, other_value: str, label: str, value: str) -> Draw:
    """The other column is drawn first, so its value lands on the label's line."""
    return [
        (other_x, 714, other_label), (other_x, 700, other_value),
        (label_x, 700, label), (label_x, 686, value),
    ]


CASES = {
    "Manufacturer": ("Manufacturer:", "Boreal Reagents Corp.", "Importer:", "Zeta Trading Ltd.", "column_pairing_check"),
    "Version number": ("Version:", "9", "Copy No.:", "7", "column_pairing_check"),
    "Number": ("Product Number:", "A-1100", "Batch No.:", "B-2231", "column_pairing_check"),
    "Revision date": ("Revision Date:", "01/02/2018", "Print Date:", "05/05/2019", "revision_date_column_check"),
}


class ColumnPairingTests(unittest.TestCase):



    def test_stacked_labels_over_values_are_not_flagged(self) -> None:
        for colon in (":", ""):
            with self.subTest(colon=colon):
                draw = [
                    (72, 620, f"Manufacturer{colon}"), (300, 620, f"Importer{colon}"),
                    (72, 606, "Boreal Reagents Corp."), (300, 606, "Zeta Trading Ltd."),
                    (72, 580, f"Version{colon}"), (300, 580, f"Copy No{colon}"),
                    (72, 566, "9"), (300, 566, "7"),
                ]
                self.assertNotIn("column_conflicts", _read(draw)["pages"][0])



if __name__ == "__main__":
    unittest.main()
