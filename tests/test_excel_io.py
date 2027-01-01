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

from sds_core.io.excel_io import (
    RESULTS_HEADERS,
    _multiple_sds_columns,
    read_input_list,
    sanitize_cell,
    write_output_workbook,
)
from sds_core.runtime import excel_cli
from sds_core.runtime.excel_cli import run_excel_pipeline
from tests.agent_replies import AgentModel, submit_reply
from tests.test_extractor_runner import (
    _create_all_scan_pdf,
    _create_sds_pdf,
    _good_reply_json,
)


def _create_formula_sds_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    lines = [
        "SAFETY DATA SHEET",
        "Section 1: Identification of the substance or mixture",
        "Section 2: Hazards identification",
        "Section 3: Composition",
        "Product Name: =SUM(1+1) Solvent",
        "Manufacturer: Example Chemical Co.",
        "Revision Date: 01/15/2026",
        "Section 15: Regulatory information - United States",
    ]
    y = 720
    for line in lines:
        c.drawString(72, y, line)
        y -= 18
    c.showPage()
    c.save()


class ExcelIoTest(unittest.TestCase):
    def test_input_reader_skips_blanks_and_header_converts_nontext_and_reports_repeats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xlsx_path = Path(tmp) / "input.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["PDF File Name"])
            ws.append([None])
            ws.append(["alpha.pdf"])
            ws.append([12345])
            ws.append(["ALPHA.PDF"])
            wb.save(str(xlsx_path))
            wb.close()

            mtime_before = xlsx_path.stat().st_mtime_ns
            data = read_input_list(xlsx_path)
            mtime_after = xlsx_path.stat().st_mtime_ns

            self.assertEqual(mtime_before, mtime_after)
            self.assertEqual(data["names"], ["alpha.pdf", "12345", "ALPHA.PDF"])
            self.assertEqual(data["repeated_names"], ["alpha.pdf"])

    def test_sanitize_cell_strips_control_chars_without_prefix(self) -> None:
        self.assertEqual(sanitize_cell("=HYPERLINK(\"x\")"), "=HYPERLINK(\"x\")")
        self.assertEqual(sanitize_cell("abc\x00\x07def"), "abcdef")

    def test_existing_output_path_rejected_before_processing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_path = root / "existing.xlsx"
            out_path.write_bytes(b"keep-me")
            # Input workbook does not even exist; pipeline must fail on out_path first.
            with self.assertRaises(FileExistsError):
                run_excel_pipeline(root / "missing_input.xlsx", root, out_path)
            self.assertEqual(out_path.read_bytes(), b"keep-me")

    def test_run_summary_counts_only_current_run_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_dir = root / "pdfs"
            pdf_dir.mkdir()
            _create_sds_pdf(pdf_dir / "one.pdf")

            in_xlsx = root / "in.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["File Name"])
            ws.append(["one.pdf"])
            wb.save(str(in_xlsx))
            wb.close()

            trace_path = root / "trace.jsonl"
            trace_path.write_text(
                json.dumps({"run_id": "earlier-run", "input_tokens": 9000, "output_tokens": 1000}) + "\n",
                encoding="utf-8",
            )
            out_xlsx = root / "out.xlsx"
            run_excel_pipeline(
                in_xlsx,
                pdf_dir,
                out_xlsx,
                trace_path=trace_path,
                run_dir=root / "run",
                run_id="this-run",
                replies=[submit_reply(_good_reply_json())],
            )
            wb_out = openpyxl.load_workbook(str(out_xlsx), data_only=False)
            try:
                summary = {r[0]: r[1] for r in wb_out["Run summary"].iter_rows(values_only=True) if r[0] != "Metric"}
                self.assertEqual(summary["Input tokens"], 100)
                self.assertEqual(summary["Output tokens"], 50)
                self.assertEqual(summary["Total tokens"], 150)
            finally:
                wb_out.close()

    def test_cli_without_run_id_uses_fresh_run_and_resume_reports_zero_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf_dir = root / "pdfs"
            pdf_dir.mkdir()
            _create_sds_pdf(pdf_dir / "one.pdf")

            in_xlsx = root / "in.xlsx"
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["File Name"])
            ws.append(["one.pdf"])
            wb.save(str(in_xlsx))
            wb.close()

            # CLI refuses missing --model and refuses --model fake
            with patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as missing_ctx:
                    excel_cli.main([str(in_xlsx), str(pdf_dir), str(root / "out_none.xlsx")])
                self.assertEqual(missing_ctx.exception.code, 2)
                with self.assertRaises(SystemExit) as fake_ctx:
                    excel_cli.main([str(in_xlsx), str(pdf_dir), str(root / "out_fake.xlsx"), "--model", "fake"])
                self.assertEqual(fake_ctx.exception.code, 2)

            # Run 1 without --run-id -> prints a fresh Run ID (injected model, no fake CLI option)
            stdout_1 = io.StringIO()
            stderr_1 = io.StringIO()
            with (
                patch("sds_core.runtime.excel_cli.OllamaLocalModel.from_env", return_value=AgentModel(replies=[_good_reply_json()])),
                contextlib.redirect_stdout(stdout_1),
                contextlib.redirect_stderr(stderr_1),
            ):
                rc1 = excel_cli.main(
                    [
                        str(in_xlsx),
                        str(pdf_dir),
                        str(root / "out1.xlsx"),
                        "--run-dir",
                        str(root / "r1"),
                        "--model",
                        "local",
                    ]
                )
            self.assertEqual(rc1, 0, msg=stderr_1.getvalue())
            self.assertIn("Run ID:", stderr_1.getvalue())

            # Run 2 resuming explicit run-id with shared db -> Reused=1, Total tokens=0
            shared_db = root / "shared.sqlite"
            run_excel_pipeline(
                in_xlsx,
                pdf_dir,
                root / "out_a.xlsx",
                db_path=shared_db,
                run_dir=root / "ra",
                run_id="explicit-id",
                replies=[submit_reply(_good_reply_json())],
            )
            run_excel_pipeline(
                in_xlsx,
                pdf_dir,
                root / "out_b.xlsx",
                db_path=shared_db,
                run_dir=root / "rb",
                run_id="explicit-id",
                replies=[],
            )
            wb_b = openpyxl.load_workbook(str(root / "out_b.xlsx"), data_only=False)
            try:
                summary_b = {r[0]: r[1] for r in wb_b["Run summary"].iter_rows(values_only=True) if r[0] != "Metric"}
                self.assertEqual(summary_b["Reused"], 1)
                self.assertEqual(summary_b["Total tokens"], 0)
            finally:
                wb_b.close()

    def test_empty_optional_entries_do_not_appear_in_excel_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "empty_opt.xlsx"
            finder = {"results": [{"name": "a.pdf", "status": "found", "path": "a.pdf", "matches": ["a.pdf"]}]}
            rec = {
                "file_name": "a.pdf",
                "page_from": 1,
                "page_to": 1,
                "doc_type": "SDS",
                "title": {"value": "Demo"},
                "manufacturers": [{"value": "   "}, {"value": "Acme"}],
                "suppliers": [{"value": "Acme"}],
                "languages": [{"value": "English"}],
                "jurisdiction": {"value": "United States"},
                "jurisdiction_source": "stated",
                "revision_date": {"value": "01/15/2026", "as_written": "01/15/2026"},
                "version_number": {"value": "   "},
                "numbers": [{"type": "Mfr Part Number", "value": {"value": None}}],
                "sds_identifiers": [{"value": ""}],
                "container": "Single",
                "has_exposure_scenario": False,
                "starting_page": None,
                "format_type": "16-section",
                "sections_found": 16,
                "incomplete": False,
                "status": "Ready",
                "review_reasons": [],
            }
            write_output_workbook(out_path, finder, {"a.pdf": rec})
            wb = openpyxl.load_workbook(str(out_path), data_only=False)
            try:
                rows = list(wb["Results"].iter_rows(values_only=True))
                mfr_idx = RESULTS_HEADERS.index("Manufacturer")
                part_idx = RESULTS_HEADERS.index("Mfr Part Number")
                id_idx = RESULTS_HEADERS.index("Document Number")
                self.assertEqual(rows[1][mfr_idx], "Acme")
                self.assertIn(rows[1][part_idx], (None, ""))
                self.assertIn(rows[1][id_idx], (None, ""))
                comp_rows = list(wb["Companies"].iter_rows(values_only=True))
                self.assertEqual(len(comp_rows), 3)
            finally:
                wb.close()


    def test_multiple_sds_not_checked_when_nothing_checked(self) -> None:
        # Excel must not say "No" without a real check.

        unchecked = {"status": "Ready", "review_reasons": []}
        val, details = _multiple_sds_columns(unchecked)
        self.assertEqual(val, "Not checked")
        self.assertIn("not", details.lower())

        checked = {"status": "Ready", "review_reasons": [], "multiple_sds_checked": True}
        val2, details2 = _multiple_sds_columns(checked)
        self.assertEqual(val2, "No")
        self.assertIn("agent", details2.lower())


if __name__ == "__main__":
    unittest.main()
