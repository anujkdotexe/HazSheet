"""A file in which the agent found several SDS: rows, repeats and copies. All data is made up."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from reportlab.pdfgen import canvas

from sds_core.io.excel_io import _multiple_sds_columns
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import JudgingModel, with_others


def _pdf(path: Path, names: list[str]) -> Path:
    doc = canvas.Canvas(str(path))
    for name in names:
        lines = [
            "SAFETY DATA SHEET", "Section 1: Identification", f"Product name: {name}",
            "Supplier: Example Chem Ltd", "Revision date: 15 January 2026",
            "Section 15: Regulatory information", "OSHA 29 CFR 1910.1200 (United States)",
            *(f"Handling note {i}: keep the made-up container closed and upright." for i in range(20)),
        ]
        for number, line in enumerate(lines):
            doc.drawString(72, 750 - 20 * number, line)
        doc.showPage()
    doc.save()
    return path


def _reply(name: str) -> str:
    def value(found: str, quote: str) -> dict:
        return {"value": found, "quote": quote, "page": 1}

    return json.dumps({
        "doc_type": "SDS",
        "title": value(name, f"Product name: {name}"),
        "suppliers": [value("Example Chem Ltd", "Supplier: Example Chem Ltd")],
        "languages": [{"value": "English"}],
        "jurisdiction": value("United States", "OSHA 29 CFR 1910.1200 (United States)"),
        "revision_date": {**value("2026-01-15", "Revision date: 15 January 2026"), "as_written": "15 January 2026"},
    })


def _run(tmp_path: Path, files: list[Path], replies: list[str]) -> tuple[list[dict], JudgingModel]:
    model = JudgingModel(replies=replies)
    return run_extraction(files, model, run_dir=tmp_path / "run", run_id="several"), model


class SeveralSdsRunTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_each_sds_in_a_file_is_a_row_and_a_second_listing_takes_them(self) -> None:
        first = _pdf(self.folder / "a.pdf", ["Alpha Multi", "Beta Multi"])
        second = self.folder / "b.pdf"
        shutil.copy(first, second)
        replies = [with_others(_reply("Alpha Multi"), (1, 1), (2, 2)), _reply("Beta Multi")]  # none for the copy
        rows, model = _run(self.folder, [first, second], replies)

        self.assertEqual(
            [(r["file_name"], r["title"]["value"]) for r in rows],
            [("a.pdf", "Alpha Multi"), ("a.pdf", "Beta Multi"), ("b.pdf", "Alpha Multi"), ("b.pdf", "Beta Multi")],
        )
        self.assertEqual([_multiple_sds_columns(r)[0] for r in rows], ["Yes"] * 4)
        self.assertEqual(model.replies, [])

    def test_the_same_sds_printed_twice_in_a_file_is_judged_by_the_agent(self) -> None:
        path = _pdf(self.folder / "c.pdf", ["Gamma", "Gamma"])
        rows, model = _run(self.folder, [path], [with_others(_reply("Gamma"), (1, 1), (2, 2)), _reply("Gamma")])

        self.assertEqual([(r["page_from"], r["page_to"]) for r in rows], [(1, 1), (2, 2)])
        self.assertIn("identical to that of pages 1-1", "\n".join(m["content"] for m in model.calls[1]))
        self.assertEqual((rows[1]["status"], rows[1]["case_type"]), ("Needs Review", "Repeat"))
        self.assertIsNone(rows[0]["case_type"])



if __name__ == "__main__":
    unittest.main()
