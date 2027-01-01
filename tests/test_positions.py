"""Tests for digital-page quote positions (sds_core.read.positions)."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from reportlab.lib.colors import black, white
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.read.pdf_reader import read_pdf, render_page_png
from sds_core.read.positions import (
    _tokenize_printed_text,
    build_page_table_row_tokens,
    build_page_word_tokens,
    locate_quotes,
)


def _make_text_pdf(
    path: Path,
    draw_fn: object,
    *,
    pagesize: tuple[float, float] = letter,
) -> None:
    c = canvas.Canvas(str(path), pagesize=pagesize)
    draw_fn(c)  # type: ignore[operator]
    c.save()


def _ink_bbox_norm(png_bytes: bytes) -> tuple[float, float, float, float]:
    """Return normalized (x0, y0, x1, y1) bounding box of dark pixels in rendered PNG."""
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L")
        w, h = gray.size
        px = gray.load()
        assert px is not None
        xs: list[int] = []
        ys: list[int] = []
        for y in range(h):
            for x in range(w):
                if px[x, y] < 200:
                    xs.append(x)
                    ys.append(y)
        if not xs:
            raise AssertionError("No ink pixels found on rendered page")
        return (min(xs) / w, min(ys) / h, (max(xs) + 1) / w, (max(ys) + 1) / h)


def _region_has_ink(png_bytes: bytes, rect: list[float], *, pad: float = 0.01) -> bool:
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L")
        w, h = gray.size
        px = gray.load()
        x0 = max(0, int((rect[0] - pad) * w))
        y0 = max(0, int((rect[1] - pad) * h))
        x1 = min(w, int((rect[2] + pad) * w) + 1)
        y1 = min(h, int((rect[3] + pad) * h) + 1)
        for y in range(y0, y1):
            for x in range(x0, x1):
                if px[x, y] < 180:
                    return True
    return False


def _build_raw_pdf_bytes(
    *,
    pages_media_box: str,
    text: str,
    x: float,
    y: float,
    pages_crop_box: str | None = None,
    page_crop_box: str | None = None,
    rotate: int | None = None,
) -> bytes:
    """Build a minimal PDF with explicit /Pages and /Page box attributes."""
    stream_str = f"BT /F1 12 Tf {x} {y} Td ({text}) Tj ET\n"
    pages_extra = f" /CropBox {pages_crop_box}" if pages_crop_box else ""
    page_extra = f" /CropBox {page_crop_box}" if page_crop_box else ""
    rot_extra = f" /Rotate {rotate}" if rotate is not None else ""
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox {pages_media_box}{pages_extra} >>".encode("ascii"),
        f"<< /Type /Page /Parent 2 0 R{page_extra}{rot_extra} /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream_str)} >>\nstream\n{stream_str}endstream".encode("ascii"),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for idx, body in enumerate(objs, 1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _filler_lines(c: canvas.Canvas, x: float = 72, y_start: float = 720, n: int = 8) -> None:
    """Draw enough filler text so classify_page classifies the page as 'text'."""
    for idx in range(n):
        c.drawString(x, y_start - idx * 14, f"Section {idx + 1} safety data sheet filler line for testing.")


class TestPositions(unittest.TestCase):
    """Tests for locating quotes and as_written values on digital PDF pages."""

    def test_one_line_and_as_written_variants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "one_line.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "Product Name: Alpha Cleaner 500")
                _filler_lines(c, y_start=700)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(
                pdf,
                [
                    (1, "Product Name: Alpha Cleaner 500", "Alpha Cleaner 500"),
                    (1, "Product Name: Alpha Cleaner 500", None),
                    (1, "Product Name: Alpha Cleaner 500", "Alpha Clean"),
                ],
            )
            self.assertEqual(len(res), 3)
            for item in res:
                self.assertEqual(item["status"], "found")
                self.assertEqual(item["page"], 1)
                self.assertEqual(len(item["places"]), 1)
                self.assertEqual(len(item["places"][0]["quote_rects"]), 1)

            q_rect = res[0]["places"][0]["quote_rects"][0]
            v_rect = res[0]["places"][0]["value_rects"][0]
            self.assertEqual(len(res[0]["places"][0]["value_rects"]), 1)
            self.assertGreater(v_rect[0], q_rect[0])
            self.assertLessEqual(v_rect[2], q_rect[2] + 1e-6)
            self.assertEqual(res[1]["places"][0]["value_rects"], [])
            self.assertEqual(res[2]["places"][0]["value_rects"], [])

    def test_wrapped_two_lines_produces_two_rects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "wrapped.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "Manufacturer: Beta Chemical")
                c.drawString(72, 724, "Industries Limited")
                _filler_lines(c, y_start=680)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(
                pdf,
                [(1, "Manufacturer: Beta Chemical Industries Limited", "Beta Chemical Industries Limited")],
            )
            self.assertEqual(res[0]["status"], "found")
            place = res[0]["places"][0]
            self.assertEqual(len(place["quote_rects"]), 2)
            self.assertEqual(len(place["value_rects"]), 2)
            # First line is above second line (smaller top-left y)
            self.assertLess(place["quote_rects"][0][1], place["quote_rects"][1][1])

    def test_repeated_quote_returns_several_with_all_places(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "repeat.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "Revision Date: 01/15/2025")
                c.drawString(72, 660, "Revision Date: 01/15/2025")
                _filler_lines(c, y_start=600)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(pdf, [(1, "Revision Date: 01/15/2025", "01/15/2025")])
            self.assertEqual(res[0]["status"], "several")
            self.assertEqual(res[0]["page"], 1)
            self.assertEqual(len(res[0]["places"]), 2)
            self.assertLess(
                res[0]["places"][0]["quote_rects"][0][1],
                res[0]["places"][1]["quote_rects"][0][1],
            )

    def test_table_cell_found_through_rebuilt_rows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "table_rows.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 10)
                # Left column drawn first, right column drawn at same y in a separate text block
                c.drawString(72, 740, "Product Code")
                c.drawString(72, 725, "Batch Code")
                c.drawString(260, 740, "AX-900")
                c.drawString(260, 725, "BX-100")
                _filler_lines(c, y_start=680)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(pdf, [(1, "Product Code | AX-900", "AX-900")])
            self.assertEqual(res[0]["status"], "found")
            self.assertEqual(len(res[0]["places"]), 1)
            place = res[0]["places"][0]
            self.assertGreaterEqual(len(place["quote_rects"]), 1)
            self.assertEqual(len(place["value_rects"]), 1)
            # Value AX-900 is to the right of Product Code
            self.assertGreater(place["value_rects"][0][0], 0.35)

    def test_rotations_90_180_270_match_rendered_ink(self) -> None:
        for rot in (90, 180, 270):
            with self.subTest(rotation=rot), tempfile.TemporaryDirectory() as td:
                pdf = Path(td) / f"rot_{rot}.pdf"
                target = "Product Name: Gamma Solvent 99 Safety Data Sheet Section One Identification"

                def _draw(c: canvas.Canvas, _rot: int = rot, _txt: str = target) -> None:
                    c.setPageRotation(_rot)
                    c.setFont("Helvetica", 12)
                    c.drawString(90, 480, _txt)

                _make_text_pdf(pdf, _draw)
                res = locate_quotes(pdf, [(1, target, "Gamma Solvent 99")])
                self.assertEqual(res[0]["status"], "found", f"rot={rot}: {res}")
                q_rect = res[0]["places"][0]["quote_rects"][0]
                png = render_page_png(pdf, 1, scale=2.0)
                ink = _ink_bbox_norm(png)
                # Ink must lie inside returned rect and rect must not be much bigger than ink
                self.assertLessEqual(q_rect[0], ink[0] + 0.015, f"rot={rot} q={q_rect} ink={ink}")
                self.assertLessEqual(q_rect[1], ink[1] + 0.015, f"rot={rot} q={q_rect} ink={ink}")
                self.assertGreaterEqual(q_rect[2], ink[2] - 0.015, f"rot={rot} q={q_rect} ink={ink}")
                self.assertGreaterEqual(q_rect[3], ink[3] - 0.015, f"rot={rot} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[0] - ink[0]), 0.04, f"rot={rot} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[1] - ink[1]), 0.04, f"rot={rot} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[2] - ink[2]), 0.04, f"rot={rot} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[3] - ink[3]), 0.04, f"rot={rot} q={q_rect} ink={ink}")

    def test_crop_box_offset_and_outside_text_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "crop.pdf"
            visible_txt = "Product Name: Delta Visible Oil Safety Data Sheet Section One Identification"
            hidden_txt = "Hidden Outside Crop Text"

            def _draw(c: canvas.Canvas) -> None:
                c.setCropBox((100, 200, 500, 700))
                c.setFont("Helvetica", 10)
                c.drawString(120, 620, visible_txt)
                c.drawString(20, 40, hidden_txt)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(
                pdf,
                [
                    (1, visible_txt, "Delta Visible Oil"),
                    (1, hidden_txt, None),
                ],
            )
            self.assertEqual(res[0]["status"], "found")
            self.assertEqual(res[1], {"status": "not_found", "page": 1, "places": []})

            q_rect = res[0]["places"][0]["quote_rects"][0]
            ink = _ink_bbox_norm(render_page_png(pdf, 1, scale=2.0))
            self.assertLessEqual(q_rect[0], ink[0] + 0.015)
            self.assertLessEqual(q_rect[1], ink[1] + 0.015)
            self.assertGreaterEqual(q_rect[2], ink[2] - 0.015)
            self.assertGreaterEqual(q_rect[3], ink[3] - 0.015)
            self.assertLess(abs(q_rect[0] - ink[0]), 0.04)
            self.assertLess(abs(q_rect[1] - ink[1]), 0.04)
            self.assertLess(abs(q_rect[2] - ink[2]), 0.04)
            self.assertLess(abs(q_rect[3] - ink[3]), 0.04)

    def test_form_field_value_and_covered_printed_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "form_box.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "HiddenUnderBoxToken")
                c.acroForm.textfield(
                    name="prod",
                    value="VisibleBoxValue",
                    x=68,
                    y=732,
                    width=180,
                    height=22,
                    fillColor=white,
                    borderColor=black,
                )
                _filler_lines(c, y_start=690)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(
                pdf,
                [
                    (1, "VisibleBoxValue", "VisibleBoxValue"),
                    (1, "HiddenUnderBoxToken", None),
                ],
            )
            self.assertEqual(res[0]["status"], "found")
            self.assertEqual(len(res[0]["places"]), 1)
            self.assertEqual(len(res[0]["places"][0]["quote_rects"]), 1)
            self.assertEqual(len(res[0]["places"][0]["value_rects"]), 1)
            self.assertEqual(res[1], {"status": "not_found", "page": 1, "places": []})

    def test_absent_one_digit_diff_and_partial_token_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "matching.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "Part No: 123 Batch: 4567")
                _filler_lines(c, y_start=700)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(
                pdf,
                [
                    (1, "Completely Absent Quote", None),
                    (1, "Part No: 124", None),
                    (1, "12", None),
                ],
            )
            self.assertEqual(len(res), 3)
            for item in res:
                self.assertEqual(item, {"status": "not_found", "page": 1, "places": []})

    def test_scan_page_missing_page_and_damaged_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            scan_pdf = Path(td) / "scan.pdf"
            img_path = Path(td) / "blank_scan.png"
            Image.new("RGB", (600, 800), (255, 255, 255)).save(img_path)

            def _draw_scan(c: canvas.Canvas) -> None:
                c.drawImage(str(img_path), 0, 0, width=letter[0], height=letter[1])

            _make_text_pdf(scan_pdf, _draw_scan)
            res_scan = locate_quotes(scan_pdf, [(1, "Anything", None), (99, "Missing", None), (0, "Zero", None)])
            self.assertEqual(
                res_scan,
                [
                    {"status": "not_found", "page": 1, "places": []},
                    {"status": "not_found", "page": 99, "places": []},
                    {"status": "not_found", "page": 0, "places": []},
                ],
            )

            damaged = Path(td) / "damaged.pdf"
            damaged.write_bytes(b"not a pdf at all")
            missing = Path(td) / "does_not_exist.pdf"
            self.assertEqual(
                locate_quotes(damaged, [(1, "Hello", None)]),
                [{"status": "not_found", "page": 1, "places": []}],
            )
            self.assertEqual(
                locate_quotes(missing, [(1, "Hello", None)]),
                [{"status": "not_found", "page": 1, "places": []}],
            )

    def test_word_by_word_tokens_equal_page_text_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Plain page
            plain_pdf = Path(td) / "tokens_plain.pdf"

            def _draw_plain(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "Product Name: Alpha-100 (Pro) 1,kg date:2025-01-15")
                c.drawString(72, 720, "Manufacturer: Beta Corp. Inc.")
                _filler_lines(c, y_start=680)

            _make_text_pdf(plain_pdf, _draw_plain)
            read_plain = read_pdf(plain_pdf)
            self.assertTrue(read_plain["ok"])
            self.assertEqual(
                tuple(tok for tok, _, _ in build_page_word_tokens(plain_pdf, 1)),
                _tokenize_printed_text(read_plain["pages"][0]["text"]),
            )

            # 2. Form-box page
            box_pdf = Path(td) / "tokens_box.pdf"

            def _draw_box(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "HiddenWord")
                c.acroForm.textfield(
                    name="f1",
                    value="BoxAlpha-1",
                    x=68,
                    y=732,
                    width=160,
                    height=22,
                    fillColor=white,
                    borderColor=black,
                )
                c.acroForm.textfield(
                    name="f2",
                    value="BlankBoxBeta",
                    x=72,
                    y=600,
                    width=160,
                    height=22,
                    fillColor=white,
                    borderColor=black,
                )
                _filler_lines(c, y_start=690)

            _make_text_pdf(box_pdf, _draw_box)
            read_box = read_pdf(box_pdf)
            self.assertTrue(read_box["ok"])
            self.assertEqual(
                tuple(tok for tok, _, _ in build_page_word_tokens(box_pdf, 1)),
                _tokenize_printed_text(read_box["pages"][0]["text"]),
            )

            # 3. Table page
            table_pdf = Path(td) / "tokens_table.pdf"

            def _draw_table(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 10)
                c.drawString(72, 740, "Product Code")
                c.drawString(72, 725, "Batch Code")
                c.drawString(260, 740, "AX-900")
                c.drawString(260, 725, "BX-100")
                _filler_lines(c, y_start=680)

            _make_text_pdf(table_pdf, _draw_table)
            read_tbl = read_pdf(table_pdf)
            self.assertTrue(read_tbl["ok"])
            self.assertEqual(
                tuple(tok for tok, _, _ in build_page_word_tokens(table_pdf, 1)),
                _tokenize_printed_text(read_tbl["pages"][0]["text"]),
            )
            self.assertEqual(
                tuple(tok for tok, _, _ in build_page_table_row_tokens(table_pdf, 1)),
                _tokenize_printed_text(read_tbl["pages"][0]["table_rows"]),
            )

    def test_inherited_boxes_and_oversized_crop_box_against_rendered_ink(self) -> None:
        text = "Product Name: Epsilon Inherited Safety Data Sheet Identification"
        cases = [
            (
                "inherited_cropbox",
                _build_raw_pdf_bytes(
                    pages_media_box="[0 0 612 792]",
                    pages_crop_box="[100 200 500 700]",
                    text=text,
                    x=120,
                    y=600,
                ),
            ),
            (
                "inherited_mediabox_offset",
                _build_raw_pdf_bytes(
                    pages_media_box="[100 100 712 892]",
                    text=text,
                    x=150,
                    y=700,
                ),
            ),
            (
                "oversized_cropbox_intersected_with_mediabox",
                _build_raw_pdf_bytes(
                    pages_media_box="[0 0 612 792]",
                    page_crop_box="[-50 -50 700 900]",
                    text=text,
                    x=120,
                    y=620,
                ),
            ),
        ]
        for label, pdf_bytes in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                pdf = Path(td) / f"{label}.pdf"
                pdf.write_bytes(pdf_bytes)
                res = locate_quotes(pdf, [(1, text, "Epsilon Inherited")])
                self.assertEqual(res[0]["status"], "found", f"{label}: {res}")
                q_rect = res[0]["places"][0]["quote_rects"][0]
                ink = _ink_bbox_norm(render_page_png(pdf, 1, scale=2.0))
                self.assertLessEqual(q_rect[0], ink[0] + 0.015, f"{label} q={q_rect} ink={ink}")
                self.assertLessEqual(q_rect[1], ink[1] + 0.015, f"{label} q={q_rect} ink={ink}")
                self.assertGreaterEqual(q_rect[2], ink[2] - 0.015, f"{label} q={q_rect} ink={ink}")
                self.assertGreaterEqual(q_rect[3], ink[3] - 0.015, f"{label} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[0] - ink[0]), 0.04, f"{label} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[1] - ink[1]), 0.04, f"{label} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[2] - ink[2]), 0.04, f"{label} q={q_rect} ink={ink}")
                self.assertLess(abs(q_rect[3] - ink[3]), 0.04, f"{label} q={q_rect} ink={ink}")

    def test_as_written_repeated_inside_quote_returns_all_value_rects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "repeat_val.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "Code AX-10 or AX-10")
                _filler_lines(c, y_start=700)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(pdf, [(1, "Code AX-10 or AX-10", "AX-10")])
            self.assertEqual(res[0]["status"], "found")
            v_rects = res[0]["places"][0]["value_rects"]
            self.assertEqual(len(v_rects), 2)
            self.assertLess(v_rects[0][0], v_rects[1][0])

    def test_overlapping_quote_occurrences_return_several(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "overlap_quote.pdf"

            def _draw(c: canvas.Canvas) -> None:
                c.setFont("Helvetica", 12)
                c.drawString(72, 740, "Token: A A A")
                _filler_lines(c, y_start=700)

            _make_text_pdf(pdf, _draw)
            res = locate_quotes(pdf, [(1, "A A", None)])
            self.assertEqual(res[0]["status"], "several")
            self.assertEqual(len(res[0]["places"]), 2)
            self.assertLess(
                res[0]["places"][0]["quote_rects"][0][0],
                res[0]["places"][1]["quote_rects"][0][0],
            )

    def test_rotations_0_90_180_270_and_short_pages_against_rendered_pixels(self) -> None:
        target_quote = "Product name: Lonely Cleaner Z"
        other_quote = "Other line: Unrelated Footer"
        for rot in (0, 90, 180, 270):
            with self.subTest(rotation=rot), tempfile.TemporaryDirectory() as td:
                pdf = Path(td) / f"rot_{rot}.pdf"
                c = canvas.Canvas(str(pdf), pagesize=letter)
                c.setPageRotation(rot)
                c.setFont("Helvetica", 12)
                c.drawString(72, 480, target_quote)
                c.drawString(72, 180, other_quote)
                c.showPage()
                c.save()

                res = locate_quotes(pdf, [(1, target_quote, "Lonely Cleaner Z"), (1, other_quote, None)])
                self.assertEqual(res[0]["status"], "found", f"rot={rot}: {res[0]}")
                self.assertEqual(res[1]["status"], "found", f"rot={rot}: {res[1]}")
                q_rect = res[0]["places"][0]["quote_rects"][0]
                other_rect = res[1]["places"][0]["quote_rects"][0]

                png = render_page_png(pdf, 1, scale=2.0)
                self.assertTrue(_region_has_ink(png, q_rect, pad=0.015), f"rot={rot} q={q_rect} has no ink")
                self.assertTrue(_region_has_ink(png, other_rect, pad=0.015), f"rot={rot} other={other_rect} has no ink")
                # Target rect must not cover the unrelated line's rect.
                overlap_x = min(q_rect[2], other_rect[2]) - max(q_rect[0], other_rect[0])
                overlap_y = min(q_rect[3], other_rect[3]) - max(q_rect[1], other_rect[1])
                self.assertFalse(overlap_x > 0 and overlap_y > 0, f"rot={rot} rects overlap: {q_rect} vs {other_rect}")

        # Short pages: 1, 2, and 3 lines.
        for line_count in (1, 2, 3):
            with self.subTest(lines=line_count), tempfile.TemporaryDirectory() as td:
                pdf = Path(td) / f"short_{line_count}.pdf"

                def _draw_short(c: canvas.Canvas, n: int = line_count) -> None:
                    c.setFont("Helvetica", 12)
                    c.drawString(72, 700, target_quote)
                    if n >= 2:
                        c.drawString(72, 660, "Other")
                    if n >= 3:
                        c.drawString(72, 620, "Third line")

                _make_text_pdf(pdf, _draw_short)
                res = locate_quotes(pdf, [(1, target_quote, "Lonely Cleaner Z")])
                self.assertEqual(res[0]["status"], "found", f"lines={line_count}: {res}")
                q_rect = res[0]["places"][0]["quote_rects"][0]
                png = render_page_png(pdf, 1, scale=2.0)
                self.assertTrue(_region_has_ink(png, q_rect, pad=0.015))

    def test_rotated_wrapped_quote_table_cell_repeated_pages_cropbox_and_rotated_ocr(self) -> None:
        # 1. Wrapped quote + table cell on rotated 90 page, plus repeated quote across 2 pages.
        with tempfile.TemporaryDirectory() as td:
            pdf = Path(td) / "rot_wrapped_table.pdf"
            c = canvas.Canvas(str(pdf), pagesize=letter)
            c.setPageRotation(90)
            c.setFont("Helvetica", 11)
            c.drawString(72, 500, "Wrapped start alpha")
            c.drawString(72, 516, "wrapped end beta")
            c.drawString(220, 200, "Product Code")
            c.drawString(220, 380, "ZX-991")
            c.drawString(72, 360, "Supplier: Mock Repeated Ltd")
            c.showPage()
            c.setPageRotation(0)
            c.setFont("Helvetica", 11)
            c.drawString(72, 700, "Supplier: Mock Repeated Ltd")
            c.showPage()
            c.save()

            res = locate_quotes(
                pdf,
                [
                    (1, "Wrapped start alpha\nwrapped end beta", None),
                    (1, "Product Code: ZX-991", "ZX-991"),
                    (1, "Supplier: Mock Repeated Ltd", None),
                    (2, "Supplier: Mock Repeated Ltd", None),
                ],
            )
            self.assertEqual(res[0]["status"], "found")
            self.assertEqual(len(res[0]["places"][0]["quote_rects"]), 2)
            self.assertEqual(res[1]["status"], "found")
            self.assertEqual(res[2]["status"], "found")
            self.assertEqual(res[3]["status"], "found")
            self.assertNotEqual(res[2]["places"][0]["quote_rects"], res[3]["places"][0]["quote_rects"])

        # 2. CropBox smaller than MediaBox and rotated 90 / 270 against rendered ink pixels.
        for rot in (90, 270):
            with self.subTest(crop_rot=rot), tempfile.TemporaryDirectory() as td:
                pdf = Path(td) / f"crop_rot_{rot}.pdf"
                pdf.write_bytes(
                    _build_raw_pdf_bytes(
                        pages_media_box="[0 0 612 792]",
                        page_crop_box="[100 150 500 650]",
                        rotate=rot,
                        text="Product Name: Crop Rotated Solvent",
                        x=140,
                        y=520,
                    )
                )
                res = locate_quotes(pdf, [(1, "Product Name: Crop Rotated Solvent", "Crop Rotated Solvent")])
                self.assertEqual(res[0]["status"], "found", f"crop_rot={rot}: {res}")
                q_rect = res[0]["places"][0]["quote_rects"][0]
                ink = _ink_bbox_norm(render_page_png(pdf, 1, scale=2.0))
                self.assertLessEqual(q_rect[0], ink[0] + 0.015, f"crop_rot={rot} q={q_rect} ink={ink}")
                self.assertLessEqual(q_rect[1], ink[1] + 0.015, f"crop_rot={rot} q={q_rect} ink={ink}")
                self.assertGreaterEqual(q_rect[2], ink[2] - 0.015, f"crop_rot={rot} q={q_rect} ink={ink}")
                self.assertGreaterEqual(q_rect[3], ink[3] - 0.015, f"crop_rot={rot} q={q_rect} ink={ink}")


if __name__ == "__main__":
    unittest.main()
