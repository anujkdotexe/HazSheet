"""Unit tests for the decision trace: no document text or values in it."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.runtime.runner import run_extraction
from sds_core.runtime.trace import (
    sanitize_trace_event,
)
from tests.agent_replies import AgentModel, submit_reply


class AgentTraceTest(unittest.TestCase):
    def _sample_record_dict(self, *, title: str = "Demo Solvent", mfr: str = "Demo Co", part_no: str = "DS-100", jur: str = "United States") -> dict:
        return {
            "doc_type": "SDS",
            "title": {"value": title, "as_written": title, "page": 1, "quote": f"Product: {title}", "basis": "explicit"},
            "manufacturers": [{"value": mfr, "as_written": mfr, "page": 1, "quote": f"Manufacturer: {mfr}", "basis": "explicit"}],
            "suppliers": [],
            "languages": [{"value": "English", "as_written": "English", "page": 1, "quote": "Language: English", "basis": "explicit"}],
            "jurisdiction": {
                "value": jur,
                "as_written": "OSHA 29 CFR 1910.1200",
                "page": 1,
                "quote": "Prepared in accordance with OSHA 29 CFR 1910.1200 (United States)",
                "basis": "explicit",
            },
            "jurisdiction_source": "stated",
            "revision_date": {"value": "2025-01-15", "as_written": "2025-01-15", "page": 1, "quote": "Revision Date: 2025-01-15", "basis": "explicit"},
            "revision_date_kind": "revision",
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [
                {"type": "Mfr Part Number", "value": {"value": part_no, "as_written": part_no, "page": 1, "quote": f"Part No: {part_no}", "basis": "explicit"}, "label": "Part No"}
            ],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": [],
        }

    def test_task57_trace_sanitizer_and_no_sentinel_in_offline_pipeline(self) -> None:



        s_page = "SENTINEL_PAGE_TEXT_57"
        s_title = "SENTINEL_TITLE_57"
        s_num = "SENTINEL_NUM_57"
        s_date = "2025-01-15"
        s_doubt = "SENTINEL_DOUBT_57"
        s_quote = "SENTINEL_QUOTE_57"

        # 1. Direct sanitize_trace_event test: drops unknown keys, redacts free-text outside allow-list
        san, red = sanitize_trace_event({
            "step": "checker_decision",
            "tool": "model_doubt",
            "reason": f"Doubt contains {s_doubt}",
            "error": f"Doubt contains {s_doubt}",
            "arguments_summary": json.dumps({"field": "Number", "decision": "keep", "cleared": False, "quote": s_quote}),
            "leaked_extra_key": s_page,
        })
        self.assertNotIn("leaked_extra_key", san)
        self.assertTrue(san["reason"].startswith("<redacted len="))
        self.assertIn("<redacted len=", san["arguments_summary"])
        self.assertEqual(red.get("leaked_extra_key"), 1)
        self.assertEqual(red.get("arguments_summary.quote"), 1)

        # 2. Offline pipeline with sentinels in page text, extracted values, doubt text, and quote
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdfs = []
            for idx in (1, 2):
                p = root / f"san_{idx}.pdf"
                c = canvas.Canvas(str(p), pagesize=letter)
                y = 740
                for line in (
                    "SAFETY DATA SHEET",
                    f"Product: {s_title} {s_page}",
                    "Manufacturer: Demo Co",
                    "Language: English",
                    "Prepared in accordance with OSHA 29 CFR 1910.1200 (United States)",
                    f"Revision Date: {s_date} {s_quote}",
                    f"Part No: {s_num}",
                    f"Internal code {idx}",  # the two files must differ, or the second is a near-identical copy
                ):
                    c.drawString(54, y, line)
                    y -= 14
                c.showPage()
                c.save()
                pdfs.append(p)

            rec1 = self._sample_record_dict(title=s_title, part_no=s_num)
            rec1["revision_date"] = {"value": s_date, "as_written": s_date, "page": 1, "quote": f"Revision Date: {s_date} {s_quote}", "basis": "explicit"}
            rec1["doubts"] = [f"Mfr Part Number: {s_doubt}"]
            rec2 = self._sample_record_dict(title=s_title, part_no=s_num)
            rec2["doubts"] = [f"Title (product name): {s_doubt}"]

            sub1 = submit_reply(json.dumps(rec1))
            sub2 = submit_reply(json.dumps(rec2))
            run_dir = root / "san_run"
            run_extraction(
                pdfs,
                AgentModel([sub1, sub2]),
                run_dir=run_dir,
                run_id="san_r1",
                today=date(2026, 12, 6),
                progress_stream=io.StringIO(),
            )
            trace_lines = (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()
            for line in trace_lines:
                for sentinel in (s_page, s_title, s_num, s_doubt, s_quote):
                    self.assertNotIn(sentinel, line)
            events = [json.loads(l) for l in trace_lines]
            submit_evts = [e for e in events if e.get("event_type") == "submit"]
            self.assertEqual(len(submit_evts), 2)
            self.assertTrue(all(e.get("free_text") is True for e in submit_evts))


if __name__ == "__main__":
    unittest.main()
