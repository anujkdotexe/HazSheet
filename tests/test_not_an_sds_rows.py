"""A Not an SDS row leaves five form defaults empty, and non-SDS Doc Type text maps to a short type.

All names and numbers are made up. FakeModel only, no hosted call.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl

from sds_core import (
    Number,
    SdsRecord,
    Value,
)
from sds_core.io.excel_io import RESULTS_HEADERS, write_output_workbook
from sds_core.runtime.runner import run_extraction
from tests.agent_replies import AgentModel, JudgingModel
from tests.test_extractor_runner import _create_sds_pdf, _good_reply_json

TODAY = date(2026, 12, 12)
SDS_ONLY = ("container", "has_exposure_scenario", "format_type", "incomplete")
SDS_ONLY_COLUMNS = ("Container", "Has Exposure Scenario", "Format Type", "Incomplete")
SHIPPING = [
    "General Commercial Shipping Notice",
    "This commercial shipping document describes standard delivery terms, payment schedules,",
    "and warehouse pickup instructions for general freight shipments.",
]


def v(text: str) -> Value:
    return Value(value=text, as_written=text, page=1)


def good(**changes) -> SdsRecord:
    data = {
        "file_name": "a.pdf",
        "page_from": 1,
        "page_to": 8,
        "title": v("Demo Cleaner"),
        "manufacturers": [v("Acme Labs")],
        "suppliers": [v("Beta Supply")],
        "languages": [v("English")],
        "jurisdiction": v("United States"),
        "jurisdiction_source": "stated",
        "revision_date": v("03/15/2025"),
        "numbers": [Number("Mfr Part Number", v("AB-100"))],
        "format_type": "16-section",
        "sections_found": 16,
    }
    data.update(changes)
    return SdsRecord(**data)




def _workbook_rows(records: list[dict], sheet: str) -> list[dict]:
    """Write the records to a workbook and read the named sheet back as dicts keyed by header."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.xlsx"
        finder = {"results": [{"name": r["file_name"], "status": "found", "path": r["file_name"]} for r in records]}
        write_output_workbook(out, finder, {r["file_name"]: [r] for r in records})
        wb = openpyxl.load_workbook(out, data_only=True)
        try:
            rows = list(wb[sheet].iter_rows(values_only=True))
        finally:
            wb.close()
    return [dict(zip(rows[0], row)) for row in rows[1:]]




class ExcelOutputTest(unittest.TestCase):




    def test_the_header_columns_did_not_move(self) -> None:
        for column in SDS_ONLY_COLUMNS:
            self.assertIn(column, RESULTS_HEADERS)
        self.assertEqual(RESULTS_HEADERS[-1], "Case Type")


class PipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _reply(self, doc_type: str) -> str:
        reply = json.loads(_good_reply_json())
        reply["doc_type"] = doc_type
        reply["container"] = "Kit"
        reply["has_exposure_scenario"] = True
        reply["format_type"] = "older"
        reply["incomplete"] = True
        return json.dumps(reply)

    def test_a_repeat_of_a_not_an_sds_file_has_the_case_type_and_the_sds_fields_empty(self) -> None:
        first = self.root / "memo.pdf"
        _create_sds_pdf(first, lines=SHIPPING)
        copy = self.root / "memo_copy.pdf"
        copy.write_bytes(first.read_bytes())
        model = JudgingModel([self._reply("TDS")])
        recs = run_extraction([first, copy], model, run_dir=self.root / "run", run_id="r1", today=TODAY)
        self.assertEqual(len(model.calls), 1)  # the copy takes the rows without the model
        self.assertEqual([r["status"] for r in recs], ["Not an SDS", "Needs Review"])  # a repeat goes to a person
        self.assertEqual([r.get("case_type") for r in recs], [None, "Repeat"])
        for rec in recs:
            self.assertEqual([rec[name] for name in SDS_ONLY], [None] * len(SDS_ONLY))
            self.assertEqual(rec["doc_type"], "TDS")
        for sheet in ("Results", "Needs Review"):
            rows = _workbook_rows(recs, sheet)
            self.assertEqual([r["Case Type"] for r in rows], [None, "Repeat"])
            for row in rows:
                for column in SDS_ONLY_COLUMNS:
                    self.assertIn(row[column], (None, ""), column)

    def test_an_sds_file_in_the_same_run_keeps_its_defaults(self) -> None:
        sds = self.root / "sds.pdf"
        _create_sds_pdf(sds)
        recs = run_extraction([sds], AgentModel([_good_reply_json()]), today=TODAY)
        self.assertEqual(recs[0]["status"], "Ready")
        self.assertEqual(recs[0]["container"], "Single")
        self.assertIs(recs[0]["incomplete"], False)




if __name__ == "__main__":
    unittest.main()
