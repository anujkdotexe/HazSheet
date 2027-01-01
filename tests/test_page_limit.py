"""Offline tests for the 30-page file limit across read_pdf, extract_sds, runner, CLIs, and replay."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.brain.entry import extract_sds
from sds_core.extract.fields import SdsRecord
from sds_core.read.pdf_reader import read_pdf
from sds_core.reference import load_max_pages_per_file
from sds_core.runtime import excel_cli, runner
from sds_core.runtime.runner import compute_file_hash, run_extraction
from sds_core.runtime.store.state import StateStore
from tests.agent_replies import AgentModel


def _write_multi_page_pdf(path: Path, page_count: int) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for idx in range(1, page_count + 1):
        c.drawString(60, 740, f"SAFETY DATA SHEET Page {idx}")
        c.drawString(60, 720, "Product Name: Test Solvent 30")
        c.drawString(60, 700, "Manufacturer: Boreal Reagents Corp.")
        c.showPage()
    c.save()


def _valid_submit_json() -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {"value": "Test Solvent 30", "as_written": "Test Solvent 30", "page": 1, "quote": "Product Name: Test Solvent 30", "basis": "explicit"},
            "manufacturers": [{"value": "Boreal Reagents Corp.", "as_written": "Boreal Reagents Corp.", "page": 1, "quote": "Manufacturer: Boreal Reagents Corp.", "basis": "explicit"}],
            "suppliers": [],
            "languages": [{"value": "English", "as_written": "English", "page": 1, "quote": "SAFETY DATA SHEET", "basis": "explicit"}],
            "jurisdiction": {"value": "United States", "as_written": "United States", "page": 1, "quote": "SAFETY DATA SHEET", "basis": "explicit"},
            "jurisdiction_source": "stated",
            "revision_date": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": [],
        }
    )


class TestPageLimit(unittest.TestCase):
    def test_reference_limit_is_30(self) -> None:
        self.assertEqual(load_max_pages_per_file(), 30)

    def test_30_pages_allowed_31_pages_blocked_before_the_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_30 = tmp_dir / "thirty.pdf"
            pdf_31 = tmp_dir / "thirty_one.pdf"
            _write_multi_page_pdf(pdf_30, 30)
            _write_multi_page_pdf(pdf_31, 31)

            res_30 = read_pdf(pdf_30)
            self.assertTrue(res_30["ok"])
            self.assertEqual(res_30["page_count"], 30)

            res_31 = read_pdf(pdf_31)
            self.assertFalse(res_31["ok"])
            self.assertEqual(res_31["error_type"], "page_limit_exceeded")
            self.assertEqual(res_31["page_count"], 31)
            self.assertEqual(res_31["pages"], [])
            self.assertIn("31", res_31["error"])
            self.assertIn("30", res_31["error"])

            for mode in ("single", "loop"):
                fake = AgentModel(replies=[_valid_submit_json()])
                rec, _ = extract_sds(res_31, fake)
                self.assertEqual(rec.status, "Needs Review")
                self.assertIsNone(rec.title.value)
                self.assertEqual(rec.manufacturers, [])
                self.assertIn("31", rec.review_reasons[0])
                self.assertIn("30", rec.review_reasons[0])
                self.assertEqual(fake.calls, [])

    def test_runner_preflight_summary_and_no_reuse_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_31 = tmp_dir / "over_limit.pdf"
            _write_multi_page_pdf(pdf_31, 31)
            db_path = tmp_dir / "state.db"
            run_dir = tmp_dir / "run1"

            with StateStore(db_path) as store:
                fhash = compute_file_hash(pdf_31)
                seeded = SdsRecord(file_name=pdf_31.name, page_from=1, page_to=1, status="Ready").to_dict()
                store.save_result(
                    "seed-run",
                    fhash,
                    pdf_31.name,
                    "fake-model",
                    "step2-loop-v5",
                    "Ready",
                    seeded,
                )

            fake = AgentModel(replies=[_valid_submit_json()])
            records = run_extraction(
                [pdf_31],
                fake,
                db_path=db_path,
                run_dir=run_dir,


                raise_if_none_runnable=False,
            )
            self.assertEqual(len(records), 1)
            rec = records[0]
            self.assertEqual(rec["status"], "Needs Review")
            self.assertIsNone((rec.get("title") or {}).get("value"))
            self.assertIn("31", rec["review_reasons"][0])
            self.assertIn("30", rec["review_reasons"][0])
            self.assertEqual(fake.calls, [])

            preflight = json.loads((run_dir / "preflight.json").read_text(encoding="utf-8"))
            self.assertEqual(preflight["counts"]["page_limit_exceeded"], 1)
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["page_limit_exceeded_count"], 1)
            self.assertEqual(summary["files"][0]["stopped_step"], "page_limit_exceeded")

    def test_runner_cli_and_excel_cli_with_single_over_limit_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_31 = tmp_dir / "over_limit.pdf"
            _write_multi_page_pdf(pdf_31, 31)

            cli_run_dir = tmp_dir / "cli_run"
            stdout_buf = io.StringIO()
            with (
                patch("sds_core.runtime.runner.OllamaLocalModel.from_env", return_value=AgentModel(replies=[])),
                contextlib.redirect_stdout(stdout_buf),
            ):
                rc_runner = runner.main(
                    [
                        str(pdf_31),
                        "--model",
                        "local",
                        "--run-dir",
                        str(cli_run_dir),
                        "--db",
                        str(tmp_dir / "runner_state.db"),
                    ]
                )
            self.assertEqual(rc_runner, 0)
            records = json.loads(stdout_buf.getvalue())
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["status"], "Needs Review")
            self.assertIsNone((records[0].get("title") or {}).get("value"))
            self.assertIn("31", records[0]["review_reasons"][0])
            self.assertIn("30", records[0]["review_reasons"][0])

            pdf_folder = tmp_dir / "pdfs"
            pdf_folder.mkdir()
            (pdf_folder / pdf_31.name).write_bytes(pdf_31.read_bytes())

            in_xlsx = tmp_dir / "input.xlsx"
            wb_in = openpyxl.Workbook()
            ws_in = wb_in.active
            ws_in.append(["PDF File Name"])
            ws_in.append([pdf_31.name])
            wb_in.save(in_xlsx)

            out_xlsx = tmp_dir / "output.xlsx"
            excel_run_dir = tmp_dir / "excel_run"
            with patch("sds_core.runtime.excel_cli.OllamaLocalModel.from_env", return_value=AgentModel(replies=[])):
                rc_excel = excel_cli.main(
                    [
                        str(in_xlsx),
                        str(pdf_folder),
                        str(out_xlsx),
                        "--model",
                        "local",
                        "--run-dir",
                        str(excel_run_dir),
                        "--db",
                        str(tmp_dir / "excel_state.db"),
                    ]
                )
            self.assertEqual(rc_excel, 0)
            self.assertTrue(out_xlsx.is_file())
            wb_out = openpyxl.load_workbook(out_xlsx, data_only=True)
            ws_res = wb_out["Results"]
            rows = list(ws_res.iter_rows(values_only=True))
            headers = [str(h) for h in rows[0]]
            data_row = dict(zip(headers, rows[1], strict=False))
            self.assertEqual(data_row["Status"], "Needs Review")
            self.assertIn("31", str(data_row.get("Review Reason") or ""))
            self.assertIn("30", str(data_row.get("Review Reason") or ""))

            missing_pdf = tmp_dir / "does_not_exist.pdf"
            with self.assertRaises(RuntimeError):
                run_extraction(
                    [missing_pdf],
                    AgentModel(replies=[]),
                    run_dir=tmp_dir / "missing_run",
                    db_path=tmp_dir / "missing_state.db",
                    raise_if_none_runnable=True,
                )



if __name__ == "__main__":
    unittest.main()
