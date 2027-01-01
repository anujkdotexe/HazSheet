"""Table rows are readable as rows; page text and plain pages do not change."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pypdfium2 as pdfium
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.read.pdf_reader import read_pdf

PROSE = [
    "This made-up paragraph describes how the example liquid is stored indoors.",
    "Keep the container closed when it is not being used by anyone at all.",
    "A second sentence follows so that the page has enough ordinary text.",
]


def _pdf(path: Path, draw: list[tuple[float, float, str]]) -> dict:
    """Write one page, drawing strings in the given order, and read it."""
    page = canvas.Canvas(str(path), pagesize=letter)
    for x, y, text in draw:
        page.drawString(x, y, text)
    page.save()
    return read_pdf(path)


def _column_major_table() -> list[tuple[float, float, str]]:
    """A label column drawn in full before the value column."""
    labels = ["Product name", "Revision date", "Supplier"]
    values = ["Examplol Blue", "2020-02-01", "Madeup Works"]
    prose = [(72, 760 - 15 * i, line) for i, line in enumerate(PROSE)]
    left = [(72, 600 - 20 * i, text) for i, text in enumerate(labels)]
    right = [(300, 600 - 20 * i, text) for i, text in enumerate(values)]
    return prose + left + right


class TableRowTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _raw_text(self, path: Path) -> str:
        doc = pdfium.PdfDocument(str(path))
        try:
            return doc[0].get_textpage().get_text_bounded()
        finally:
            doc.close()

    def test_rows_are_rebuilt_and_page_text_is_unchanged(self) -> None:
        path = self.dir / "table.pdf"
        result = _pdf(path, _column_major_table())
        page = result["pages"][0]
        self.assertEqual(page["text"], self._raw_text(path))
        self.assertEqual(
            page["table_rows"].splitlines(),
            ["Product name | Examplol Blue", "Revision date | 2020-02-01", "Supplier | Madeup Works"],
        )






    def test_two_columns_of_long_prose_are_not_rows(self) -> None:
        long_line = "An invented sentence of ordinary running prose that fills a column"
        draw = [(20, 700 - 12 * i, long_line + " left side") for i in range(4)]
        draw += [(420, 700 - 12 * i, long_line + " right side") for i in range(4)]
        path = self.dir / "columns.pdf"
        page = canvas.Canvas(str(path), pagesize=(900, 800))
        page.setFont("Helvetica", 9)
        for x, y, text in draw:
            page.drawString(x, y, text)
        page.save()
        self.assertNotIn("table_rows", read_pdf(path)["pages"][0])


def _two_columns(order: tuple[int, ...]) -> list[tuple[float, float, str]]:
    """A revision date column beside a print date column whose label is level with the left label."""
    cells = [
        (72, 600, "Revision Date:"), (72, 580, "01/02/2018"),
        (300, 620, "Print Date:"), (300, 600, "05/05/2019"),
    ]
    prose = [(72, 760 - 15 * i, line) for i, line in enumerate(PROSE)]
    return prose + [cells[i] for i in order]




if __name__ == "__main__":
    unittest.main()
