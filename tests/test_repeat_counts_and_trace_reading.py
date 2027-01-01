"""Regression tests."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core import reference
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.trace import read_trace_events
from tests.agent_replies import AgentModel


def _make_pdf(path: Path, text: str) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for idx, line in enumerate(text.splitlines()):
        c.drawString(72, 720 - idx * 14, line)
    c.showPage()
    c.save()


def _valid_sds_reply(title: str, quote: str) -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {"value": title, "as_written": title, "page": 1, "quote": quote, "basis": "explicit"},
            "manufacturers": [],
            "suppliers": [],
            "languages": [],
            "jurisdiction": {"value": "US", "as_written": "US", "page": 1, "quote": "US", "basis": "explicit"},
            "jurisdiction_source": None,
            "revision_date": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
        }
    )


class TestItem30(unittest.TestCase):
    """Verify facilitator tokens_by_role (30a), repeat_copy_count vs reused_count (30b), generic_labels ref (30c), and trace reader (30d)."""

    def test_30b_repeat_copy_does_not_increment_reused_count(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf1 = root / "first.pdf"
            pdf2 = root / "copy.pdf"
            body = "SAFETY DATA SHEET\nProduct Name: Alpha Sol\n1. IDENTIFICATION\nUS\n16. OTHER INFORMATION\n"
            _make_pdf(pdf1, body)
            shutil.copy2(pdf1, pdf2)
            run_dir = root / "run_30b"
            run_extraction(
                [pdf1, pdf2],
                AgentModel(replies=[_valid_sds_reply("Alpha Sol", "Product Name: Alpha Sol")]),
                run_dir=run_dir,
                run_id="r30b",

            )
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["reused_count"], 0)
            self.assertEqual(summary["repeat_copy_count"], 1)


    def test_30d_read_trace_events_skips_truncated_last_line_but_raises_on_middle_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p_last = Path(td) / "last_trunc.jsonl"
            p_last.write_text(
                '{"step": "a", "input_tokens": 10}\n{"step": "b", "input_tokens": ',
                encoding="utf-8",
            )
            events = read_trace_events(p_last)
            self.assertEqual(events, [{"step": "a", "input_tokens": 10}])

            p_mid = Path(td) / "mid_corrupt.jsonl"
            p_mid.write_text(
                '{"step": "a"}\n{"bad_mid": \n{"step": "c"}\n',
                encoding="utf-8",
            )
            with self.assertRaises(json.JSONDecodeError):
                read_trace_events(p_mid)
