"""Offline tests for sds_core/runtime/pdf_to_excel.py hand-testing helper."""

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

from sds_core.runtime import pdf_to_excel
from sds_core.runtime.model import FakeModel, HostedHttpError
from tests.agent_replies import AgentModel
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401


def _write_pdf(path: Path, page_count: int = 1) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for idx in range(1, page_count + 1):
        c.drawString(60, 740, f"SAFETY DATA SHEET Page {idx}")
        c.drawString(60, 720, "1. IDENTIFICATION")
        c.drawString(60, 700, "Product Name: NorthStar Solvent 400")
        c.drawString(60, 680, "Manufacturer: Orion Chemical Works Ltd.")
        c.drawString(60, 660, "OSHA 29 CFR 1910.1200 (United States)")
        c.drawString(60, 640, "Revision Date: 02/14/2025")
        c.showPage()
    c.save()


def _valid_single_reply() -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {"value": "NorthStar Solvent 400", "as_written": "NorthStar Solvent 400", "page": 1, "quote": "Product Name: NorthStar Solvent 400", "basis": "explicit"},
            "manufacturers": [{"value": "Orion Chemical Works Ltd.", "as_written": "Orion Chemical Works Ltd.", "page": 1, "quote": "Manufacturer: Orion Chemical Works Ltd.", "basis": "explicit"}],
            "suppliers": [],
            "languages": [{"value": "English", "as_written": "English", "page": 1, "quote": "SAFETY DATA SHEET Page 1", "basis": "explicit"}],
            "jurisdiction": {"value": "United States", "as_written": "United States", "page": 1, "quote": "OSHA 29 CFR 1910.1200 (United States)", "basis": "explicit"},
            "jurisdiction_source": "stated",
            "revision_date": {"value": "02/14/2025", "as_written": "02/14/2025", "page": 1, "quote": "Revision Date: 02/14/2025", "basis": "explicit"},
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


class TestPdfToExcelHelper(unittest.TestCase):
    def test_consent_yes_and_y_run_and_write_excel_with_special_chars_in_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "sample & test (1).pdf"
            _write_pdf(pdf_path, 1)

            for answer in ("y", "yes", " YES "):
                fake = AgentModel(replies=[_valid_single_reply()], model_name="fake-gemini")
                prompts_seen: list[str] = []

                def _fake_input(
                    prompt: str,
                    ans: str = answer,
                    sink: list[str] = prompts_seen,
                ) -> str:
                    sink.append(prompt)
                    return ans

                res = pdf_to_excel.run_single_pdf_helper(
                    pdf_path,
                    model=fake,
                    base_dir=tmp_dir / "runs",
                    input_fn=_fake_input,
                    open_output=False,
                )
                self.assertFalse(res["cancelled"])
                self.assertEqual(len(fake.calls), 1)
                self.assertIn("fake-gemini", prompts_seen[0])
                out_xlsx = Path(res["output_path"])
                self.assertTrue(out_xlsx.is_file())
                self.assertTrue((Path(res["run_dir"]) / "trace.jsonl").is_file())

    def test_consent_no_empty_and_eof_stop_with_no_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "sample.pdf"
            _write_pdf(pdf_path, 1)

            for bad_input in ("n", "no", "", "   "):
                fake = AgentModel(replies=[_valid_single_reply()])
                res = pdf_to_excel.run_single_pdf_helper(
                    pdf_path,
                    model=fake,
                    base_dir=tmp_dir / "runs",
                    input_fn=lambda _p, ans=bad_input: ans,
                    open_output=False,
                )
                self.assertTrue(res["cancelled"])
                self.assertEqual(fake.calls, [])

            def _eof(_p: str) -> str:
                raise EOFError

            fake_eof = AgentModel(replies=[_valid_single_reply()])
            res_eof = pdf_to_excel.run_single_pdf_helper(
                pdf_path,
                model=fake_eof,
                base_dir=tmp_dir / "runs",
                input_fn=_eof,
                open_output=False,
            )
            self.assertTrue(res_eof["cancelled"])
            self.assertEqual(fake_eof.calls, [])

    def test_over_limit_pdf_produces_excel_row_without_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_31 = tmp_dir / "too_many_pages.pdf"
            _write_pdf(pdf_31, 31)
            fake = AgentModel(replies=[_valid_single_reply()])
            res = pdf_to_excel.run_single_pdf_helper(
                pdf_31,
                model=fake,
                base_dir=tmp_dir / "runs",
                input_fn=lambda _p: "y",
                open_output=False,
            )
            self.assertFalse(res["cancelled"])
            self.assertEqual(fake.calls, [])
            wb = openpyxl.load_workbook(res["output_path"], data_only=True)
            rows = list(wb["Results"].iter_rows(values_only=True))
            headers = [str(h) for h in rows[0]]
            row = dict(zip(headers, rows[1], strict=False))
            self.assertEqual(row["Status"], "Needs Review")
            self.assertIn("31", str(row.get("Review Reason") or ""))
            self.assertIn("30", str(row.get("Review Reason") or ""))

    def test_bad_inputs_and_missing_key_return_nonzero_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            txt_file = tmp_dir / "not_a_pdf.txt"
            txt_file.write_text("hello", encoding="utf-8")
            pdf_1 = tmp_dir / "one.pdf"
            pdf_2 = tmp_dir / "two.pdf"
            _write_pdf(pdf_1, 1)
            _write_pdf(pdf_2, 1)

            for bad_argv in (
                [str(tmp_dir / "missing.pdf")],
                [str(txt_file)],
                [str(pdf_1), str(pdf_2)],
            ):
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    rc = pdf_to_excel.main(bad_argv)
                self.assertEqual(rc, 1)
                self.assertIn("Error:", err_buf.getvalue())
                self.assertNotIn("Traceback", err_buf.getvalue())

            # Missing key / settings via HostedOpenAIModel.from_env(profile="gemini")
            err_buf = io.StringIO()
            with (
                patch.object(
                    pdf_to_excel.HostedOpenAIModel,
                    "from_env",
                    side_effect=ValueError("Gemini_API_Key is not set"),
                ),
                contextlib.redirect_stderr(err_buf),
            ):
                rc = pdf_to_excel.main([str(pdf_1), "--no-cap"])
            self.assertEqual(rc, 1)
            self.assertIn("Gemini_API_Key is not set", err_buf.getvalue())
            self.assertNotIn("Traceback", err_buf.getvalue())

    def test_uses_gemini_profile_explicitly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_1 = tmp_dir / "one.pdf"
            _write_pdf(pdf_1, 1)
            seen_profiles: list[str | None] = []

            def _fake_from_env(*, profile: str | None = None, **_kwargs: object) -> FakeModel:
                seen_profiles.append(profile)
                return AgentModel(replies=[_valid_single_reply()], model_name="gemini-test")

            with (
                patch.object(pdf_to_excel.HostedOpenAIModel, "from_env", side_effect=_fake_from_env),
                patch("builtins.input", return_value="n"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                rc = pdf_to_excel.main([str(pdf_1), "--no-cap"])
            self.assertEqual(rc, 1)
            self.assertEqual(seen_profiles, ["gemini"])

    def test_failed_model_run_keeps_excel_prints_error_and_exits_nonzero(self) -> None:
        class _Http503Model:
            model_name = "mock-gemini"
            is_hosted = True

            def generate(self, messages, response_schema=None):  # type: ignore[no-untyped-def]
                raise HostedHttpError(
                    "Service Unavailable",
                    status_code=503,
                    response_body="SECRET_503_BODY_DO_NOT_PRINT",
                )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_1 = tmp_dir / "one.pdf"
            _write_pdf(pdf_1, 1)
            runs_dir = tmp_dir / "runs"

            err_buf = io.StringIO()
            out_buf = io.StringIO()
            with (
                patch.object(pdf_to_excel.HostedOpenAIModel, "from_env", return_value=_Http503Model()),
                patch("builtins.input", return_value="y"),
                patch.object(pdf_to_excel, "DEFAULT_HAND_TESTS_DIR", runs_dir),
                patch.object(pdf_to_excel, "_open_excel_file", return_value=False),
                contextlib.redirect_stderr(err_buf),
                contextlib.redirect_stdout(out_buf),
            ):
                rc = pdf_to_excel.main([str(pdf_1), "--no-cap"])

            self.assertEqual(rc, 1)
            err_text = err_buf.getvalue()
            self.assertIn("Extraction failed", err_text)
            self.assertNotIn("SECRET_503_BODY_DO_NOT_PRINT", err_text)
            self.assertNotIn("Traceback", err_text)
            xlsx_files = list(runs_dir.rglob("*_result.xlsx"))
            self.assertEqual(len(xlsx_files), 1)
            self.assertIn(str(xlsx_files[0].resolve()), err_text)

    def test_corrupt_pdf_reports_unreadable_message_and_exits_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            corrupt = tmp_dir / "corrupt.pdf"
            corrupt.write_bytes(b"%PDF-1.4\nnot a real pdf payload")
            err_buf = io.StringIO()
            out_buf = io.StringIO()
            with (
                patch.object(
                    pdf_to_excel.HostedOpenAIModel,
                    "from_env",
                    return_value=AgentModel(replies=[_valid_single_reply()], model_name="mock-gemini"),
                ),
                patch("builtins.input", return_value="y"),
                contextlib.redirect_stderr(err_buf),
                contextlib.redirect_stdout(out_buf),
            ):
                rc = pdf_to_excel.main([str(corrupt), "--no-cap"])
            self.assertEqual(rc, 1)
            err_text = err_buf.getvalue()
            self.assertIn("PDF could not be read", err_text)
            self.assertNotIn("No runnable files after preflight", err_text)
            self.assertNotIn("Traceback", err_text)


if __name__ == "__main__":
    unittest.main()
