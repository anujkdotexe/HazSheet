import ctypes
import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import date as _dt
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from sds_core.brain.entry import extract_sds
from sds_core.read.pdf_reader import (
    THRESHOLDS,
    classify_page,
    read_pdf,
    render_page_png,
    render_pdf_page_png_base64,
)


def _make_scan_image_reader(width: int = 400, height: int = 500) -> ImageReader:
    img = Image.new("RGB", (width, height), color=(245, 245, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle([30, 30, width - 30, height - 30], outline=(80, 80, 80), width=3)
    draw.line([50, 100, width - 50, 100], fill=(40, 40, 40), width=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf)


def _create_digital_text_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, "SAFETY DATA SHEET - MADE UP PRODUCT A")
    c.drawString(72, 700, "Section 1: Identification of the substance or mixture")
    c.drawString(72, 680, "Manufacturer: Example Chemical Co., 100 Test Road")
    c.showPage()
    c.save()


def _create_image_only_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    page_w, page_h = letter
    c.drawImage(_make_scan_image_reader(), 0, 0, width=page_w, height=page_h)
    c.showPage()
    c.save()


def _create_mixed_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    page_w, page_h = letter

    # Page 1: digital text
    c.drawString(72, 720, "SAFETY DATA SHEET - MIXED DOCUMENT")
    c.drawString(72, 700, "Section 1: Product identifier and company details for test.")
    c.showPage()

    # Page 2: image-only scan
    c.drawImage(_make_scan_image_reader(), 0, 0, width=page_w, height=page_h)
    c.showPage()

    # Page 3: very little text -> doubtful
    c.drawString(72, 720, "Page 3")
    c.showPage()

    c.save()


def _create_two_column_row_by_row_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(60, 720, "LEFT_COL_LINE_1: Product Name")
    c.drawString(320, 720, "RIGHT_COL_LINE_1: Revision Date")
    c.drawString(60, 700, "LEFT_COL_LINE_2: Made-Up Solvent")
    c.drawString(320, 700, "RIGHT_COL_LINE_2: 01/15/2026")
    c.drawString(60, 680, "LEFT_COL_LINE_3: Hazard Warning")
    c.drawString(320, 680, "RIGHT_COL_LINE_3: Keep tightly closed")
    c.showPage()
    c.save()


def _create_two_column_column_by_column_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(60, 720, "LEFT_COL_LINE_1: Product Name")
    c.drawString(60, 700, "LEFT_COL_LINE_2: Made-Up Solvent")
    c.drawString(60, 680, "LEFT_COL_LINE_3: Hazard Warning")
    c.drawString(320, 720, "RIGHT_COL_LINE_1: Revision Date")
    c.drawString(320, 700, "RIGHT_COL_LINE_2: 01/15/2026")
    c.drawString(320, 680, "RIGHT_COL_LINE_3: Keep tightly closed")
    c.showPage()
    c.save()


def _create_background_image_with_text_pdf(
    path: Path,
    invisible: bool,
    lines: list[str] | None = None,
) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    page_w, page_h = letter
    c.drawImage(_make_scan_image_reader(), 0, 0, width=page_w, height=page_h)

    text_obj = c.beginText(72, 720)
    text_obj.setTextRenderMode(3 if invisible else 0)
    default_lines = [
        "SAFETY DATA SHEET - MADE UP CHEMICAL SUBSTANCE ALPHA",
        "Section 1: Identification of the substance or mixture and of the supplier",
        "Product identifier: Test Solvent 100 | Revision Date: 01/15/2026 | Version 2.0",
        "Supplier: Example Chemical Manufacturing Ltd., 100 Industrial Way, Test City",
    ]
    for line in lines or default_lines:
        text_obj.textLine(line)
    c.drawText(text_obj)
    c.showPage()
    c.save()


def _create_encrypted_pdf(path: Path) -> None:
    enc = StandardEncryption("secret-user", "secret-owner", canPrint=0)
    c = canvas.Canvas(str(path), pagesize=letter, encrypt=enc)
    c.drawString(72, 720, "Confidential test text that should require password.")
    c.showPage()
    c.save()


class PdfReaderTest(unittest.TestCase):
    def test_digital_text_pdf_and_no_default_image_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "digital.pdf"
            _create_digital_text_pdf(pdf_path)

            result = read_pdf(pdf_path)
            self.assertTrue(result["ok"])
            self.assertEqual(result["file_name"], "digital.pdf")
            self.assertEqual(result["page_count"], 1)
            self.assertEqual(result["thresholds"], THRESHOLDS)
            page = result["pages"][0]
            self.assertEqual(page["page"], 1)
            self.assertEqual(page["type"], "text")
            self.assertIn("SAFETY DATA SHEET", page["text"])
            self.assertNotIn("image_base64", page)
            self.assertNotIn("image_path", page)





    def test_visible_text_over_background_image_stays_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "bg_image_visible.pdf"
            _create_background_image_with_text_pdf(pdf_path, invisible=False)

            result = read_pdf(pdf_path)
            self.assertTrue(result["ok"])
            self.assertEqual(result["pages"][0]["type"], "text")
            self.assertIn("SAFETY DATA SHEET", result["pages"][0]["text"])

    def test_two_column_drawn_row_by_row_reads_row_by_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "two_col_rows.pdf"
            _create_two_column_row_by_row_pdf(pdf_path)

            result = read_pdf(pdf_path)
            self.assertTrue(result["ok"])
            text = result["pages"][0]["text"]
            self.assertEqual(result["pages"][0]["type"], "text")
            pos_l1 = text.find("LEFT_COL_LINE_1")
            pos_r1 = text.find("RIGHT_COL_LINE_1")
            pos_l2 = text.find("LEFT_COL_LINE_2")
            self.assertLess(pos_l1, pos_r1)
            self.assertLess(pos_r1, pos_l2)

    def test_two_column_drawn_column_by_column_reads_column_by_column(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "two_col_cols.pdf"
            _create_two_column_column_by_column_pdf(pdf_path)

            result = read_pdf(pdf_path)
            self.assertTrue(result["ok"])
            text = result["pages"][0]["text"]
            self.assertEqual(result["pages"][0]["type"], "text")
            pos_l3 = text.find("LEFT_COL_LINE_3")
            pos_r1 = text.find("RIGHT_COL_LINE_1")
            pos_r3 = text.find("RIGHT_COL_LINE_3")
            self.assertGreaterEqual(pos_l3, 0)
            self.assertLess(pos_l3, pos_r1)
            self.assertLess(pos_r1, pos_r3)

    def test_render_page_png_on_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "digital.pdf"
            _create_digital_text_pdf(pdf_path)

            png_bytes = render_page_png(pdf_path, 1)
            self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))

            img_dir = tmp_dir / "images"
            result = read_pdf(pdf_path, render_pages=[1], image_dir=img_dir)
            self.assertTrue(result["ok"])
            saved = Path(result["pages"][0]["image_path"])
            self.assertTrue(saved.is_file())
            self.assertTrue(saved.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_unusable_image_dir_keeps_text_and_reports_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "digital.pdf"
            _create_digital_text_pdf(pdf_path)

            not_a_dir = tmp_dir / "existing_file.txt"
            not_a_dir.write_text("occupied", encoding="utf-8")

            result = read_pdf(pdf_path, render_pages=[1], image_dir=not_a_dir)
            self.assertTrue(result["ok"])
            self.assertEqual(result["page_count"], 1)
            self.assertIn("SAFETY DATA SHEET", result["pages"][0]["text"])
            self.assertIn("image_dir_error", result)

            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "sds_core.read.pdf_reader",
                    str(pdf_path),
                    "--render-pages",
                    "1",
                    "--image-dir",
                    str(not_a_dir),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 1)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertIn("image_dir_error", payload)

    def test_out_of_range_render_pages_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "digital.pdf"
            _create_digital_text_pdf(pdf_path)

            result = read_pdf(pdf_path, render_pages=[0, 1, 99])
            self.assertTrue(result["ok"])
            self.assertEqual(result["invalid_render_pages"], [0, 99])
            self.assertIn("image_base64", result["pages"][0])


    def test_damaged_encrypted_and_non_pdf_return_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            damaged = tmp_dir / "damaged.pdf"
            damaged.write_bytes(b"%PDF-1.4\n1 0 obj\n<< /broken")
            res_damaged = read_pdf(damaged)
            self.assertFalse(res_damaged["ok"])
            self.assertEqual(res_damaged["page_count"], 0)
            self.assertEqual(res_damaged["error_type"], "damaged_or_invalid_pdf")

            encrypted = tmp_dir / "encrypted.pdf"
            _create_encrypted_pdf(encrypted)
            res_enc = read_pdf(encrypted)
            self.assertFalse(res_enc["ok"])
            self.assertEqual(res_enc["page_count"], 0)
            self.assertEqual(res_enc["error_type"], "encrypted")

            non_pdf = tmp_dir / "notes.txt"
            non_pdf.write_text("plain text file, not a PDF", encoding="utf-8")
            res_non = read_pdf(non_pdf)
            self.assertFalse(res_non["ok"])
            self.assertEqual(res_non["error_type"], "damaged_or_invalid_pdf")

    def test_garbled_and_empty_pages_are_doubtful(self) -> None:
        self.assertEqual(classify_page("", 0, 0.0), "doubtful")
        garbled = "\ufffd" * 30 + "abc"
        self.assertEqual(classify_page(garbled, 0, 0.0), "doubtful")

    def test_cli_outputs_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "cli_sample.pdf"
            _create_digital_text_pdf(pdf_path)

            proc = subprocess.run(
                [sys.executable, "-m", "sds_core.read.pdf_reader", str(pdf_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["page_count"], 1)
            self.assertEqual(payload["pages"][0]["type"], "text")


    def test_boxes_notes_overlaps_and_flags(self) -> None:



        def _set_str(annot: object, key: bytes, val: str) -> None:
            encoded = val.encode("utf-16-le") + b"\x00\x00"
            buf = ctypes.create_string_buffer(encoded)
            pdfium_c.FPDFAnnot_SetStringValue(
                annot, key, ctypes.cast(buf, ctypes.POINTER(pdfium_c.FPDF_WCHAR))
            )

        def _add_annot(page: pdfium.PdfPage, subtype: int, rect_vals: tuple[float, float, float, float], *, contents: str = "", flags: int = 4, interior_rgba: tuple[int, int, int, int] | None = None) -> None:
            ann = pdfium_c.FPDFPage_CreateAnnot(page.raw, subtype)
            rect = pdfium_c.FS_RECTF(*rect_vals)
            pdfium_c.FPDFAnnot_SetRect(ann, ctypes.byref(rect))
            pdfium_c.FPDFAnnot_SetFlags(ann, flags)
            if contents:
                _set_str(ann, b"Contents\0", contents)
            if interior_rgba is not None:
                pdfium_c.FPDFAnnot_SetColor(ann, 1, *interior_rgba)
            pdfium_c.FPDFPage_CloseAnnot(ann)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. PDF with filled form box covering "OLD COMPANY" and FreeText note covering "OLD DATE"
            # plus hidden note, link, highlight, and empty box over blank space
            p1 = root / "covered.pdf"
            c = canvas.Canvas(str(p1), pagesize=letter)
            c.drawString(72, 740, "SAFETY DATA SHEET")
            c.drawString(72, 720, "Demo Cleaner")
            c.drawString(72, 700, "OLD COMPANY")
            c.drawString(72, 680, "OLD DATE")
            c.drawString(72, 660, "United States 29 CFR 1910.1200")
            c.drawString(72, 640, "Language: English")
            c.acroForm.textfield(
                name="mfr_box",
                x=68,
                y=694,
                width=220,
                height=20,
                value="NEW ACME LABS",
            )
            c.acroForm.textfield(
                name="empty_blank_box",
                x=68,
                y=500,
                width=120,
                height=20,
                value="",
            )
            c.showPage()
            c.save()

            doc = pdfium.PdfDocument(str(p1))
            pg = doc[0]
            _add_annot(pg, pdfium_c.FPDF_ANNOT_FREETEXT, (68, 674, 260, 694), contents="Revision Date: 03/15/2025")
            _add_annot(pg, pdfium_c.FPDF_ANNOT_FREETEXT, (68, 550, 260, 570), contents="HIDDEN TEXT", flags=pdfium_c.FPDF_ANNOT_FLAG_HIDDEN)
            _add_annot(pg, pdfium_c.FPDF_ANNOT_LINK, (68, 714, 200, 734), contents="https://example.invalid")
            _add_annot(pg, pdfium_c.FPDF_ANNOT_HIGHLIGHT, (68, 734, 220, 754))
            pg.close()
            p1_ann = root / "covered_ann.pdf"
            doc.save(str(p1_ann))
            doc.close()

            res1 = read_pdf(p1_ann, render_pages=[1])
            self.assertTrue(res1["ok"])
            pg1 = res1["pages"][0]
            self.assertIn("NEW ACME LABS", pg1["text"])
            self.assertNotIn("OLD COMPANY", pg1["text"])
            self.assertIn("Revision Date: 03/15/2025", pg1["text"])
            self.assertNotIn("OLD DATE", pg1["text"])
            self.assertNotIn("HIDDEN TEXT", pg1["text"])
            self.assertIn("Demo Cleaner", pg1["text"])
            self.assertIn("SAFETY DATA SHEET", pg1["text"])
            self.assertTrue(pg1["box_text_used"])
            self.assertFalse(pg1["box_unresolved"])
            self.assertIn("image_base64", pg1)

            # End-to-end: FakeModel quoting covered "OLD COMPANY" must end Needs Review
            fake_reply = json.dumps(
                {
                    "doc_type": "SDS",
                    "title": {"value": "Demo Cleaner", "as_written": "Demo Cleaner", "page": 1, "quote": "Demo Cleaner", "basis": "explicit"},
                    "manufacturers": [{"value": "OLD COMPANY", "as_written": "OLD COMPANY", "page": 1, "quote": "OLD COMPANY", "basis": "explicit"}],
                    "suppliers": [{"value": "OLD COMPANY", "as_written": "OLD COMPANY", "page": 1, "quote": "OLD COMPANY", "basis": "explicit"}],
                    "languages": [{"value": "English", "as_written": "English", "page": 1, "quote": "SAFETY DATA SHEET", "basis": "explicit"}],
                    "jurisdiction": {"value": "United States", "as_written": "United States", "page": 1, "quote": "United States 29 CFR 1910.1200", "basis": "explicit"},
                    "jurisdiction_source": "stated",
                    "revision_date": {"value": "03/15/2025", "as_written": "03/15/2025", "page": 1, "quote": "Revision Date: 03/15/2025", "basis": "explicit"},
                    "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
                    "numbers": [],
                    "sds_identifiers": [],
                    "container": "Single",
                    "has_exposure_scenario": False,
                    "starting_page": None,
                    "format_type": "older",
                    "sections_found": None,
                    "incomplete": False,
                    "doubts": [],
                }
            )

            class _FakeModel:
                model_name = "fake"

                def generate(self, messages, response_schema=None):
                    return type("Resp", (), {"text": fake_reply, "model_name": "fake", "input_tokens": 10, "output_tokens": 10, "elapsed_seconds": 0.0, "prompt_eval_seconds": None, "eval_seconds": None, "truncated": False, "thinking_tokens": 0, "cached_tokens": 0, "total_tokens": 20})()

            rec_e2e, _ = extract_sds(res1, _FakeModel(), today=_dt(2026, 12, 5))
            self.assertEqual(rec_e2e.status, "Needs Review")

            # 2. Partial overlap & opaque/empty box over text -> box_unresolved=True and Needs Review
            p2 = root / "partial.pdf"
            c2 = canvas.Canvas(str(p2), pagesize=letter)
            c2.drawString(72, 700, "UNRESOLVED_WORD")
            c2.showPage()
            c2.save()
            doc2 = pdfium.PdfDocument(str(p2))
            pg2 = doc2[0]
            _add_annot(pg2, pdfium_c.FPDF_ANNOT_FREETEXT, (72, 694, 110, 714), contents="PART")
            pg2.close()
            p2_ann = root / "partial_ann.pdf"
            doc2.save(str(p2_ann))
            doc2.close()
            res2 = read_pdf(p2_ann)
            self.assertTrue(res2["pages"][0]["box_unresolved"])

            p3 = root / "opaque.pdf"
            c3 = canvas.Canvas(str(p3), pagesize=letter)
            c3.drawString(72, 700, "HIDDEN_BY_OPAQUE")
            c3.showPage()
            c3.save()
            doc3 = pdfium.PdfDocument(str(p3))
            pg3 = doc3[0]
            _add_annot(pg3, pdfium_c.FPDF_ANNOT_SQUARE, (68, 694, 260, 714), contents="", interior_rgba=(255, 255, 255, 255))
            pg3.close()
            p3_ann = root / "opaque_ann.pdf"
            doc3.save(str(p3_ann))
            doc3.close()
            res3 = read_pdf(p3_ann)
            self.assertTrue(res3["pages"][0]["box_unresolved"])


    def test_two_column_page_with_box_preserves_reading_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p_plain = root / "twocol_plain.pdf"
            p_boxed = root / "twocol_boxed.pdf"

            def _draw_two_col(path: Path, with_box: bool) -> None:
                c = canvas.Canvas(str(path), pagesize=letter)
                # Left column drawn first top-to-bottom
                c.drawString(72, 740, "SAFETY DATA SHEET")
                c.drawString(72, 710, "Left Row One")
                c.drawString(72, 680, "Left Row Two")
                # Right column drawn second top-to-bottom (higher y than Left Row Two!)
                c.drawString(320, 725, "Right Row One")
                c.drawString(320, 695, "OLD RIGHT TWO")
                if with_box:
                    c.acroForm.textfield(name="rbox", x=315, y=689, width=160, height=20, value="NEW RIGHT TWO")
                c.showPage()
                c.save()

            _draw_two_col(p_plain, False)
            _draw_two_col(p_boxed, True)

            plain_lines = [ln.strip() for ln in read_pdf(p_plain)["pages"][0]["text"].splitlines() if ln.strip()]
            boxed_lines = [ln.strip() for ln in read_pdf(p_boxed)["pages"][0]["text"].splitlines() if ln.strip()]

            expected = [ln if ln != "OLD RIGHT TWO" else "NEW RIGHT TWO" for ln in plain_lines]
            self.assertEqual(boxed_lines, expected)





if __name__ == "__main__":
    unittest.main()
