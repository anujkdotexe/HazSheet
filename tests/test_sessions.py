"""Unit tests for sessions, stop/resume, stale-reuse invalidation, and timeout retry."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.runtime.runner import main as runner_main
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.state import StateStore
from tests.agent_replies import AgentModel, submit_reply


def _make_pdf(path: Path, pages: list[list[str]]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for lines in pages:
        y = 740
        for line in lines:
            c.drawString(54, y, line)
            y -= 14
        c.showPage()
    c.save()


def _sample_rec(title: str = "Demo Solvent", part_no: str = "DS-100") -> dict:
    return {
        "doc_type": "SDS",
        "title": {"value": title, "as_written": title, "page": 1, "quote": f"Product: {title}", "basis": "explicit"},
        "manufacturers": [{"value": "Demo Co", "as_written": "Demo Co", "page": 1, "quote": "Manufacturer: Demo Co", "basis": "explicit"}],
        "suppliers": [],
        "languages": [{"value": "English", "as_written": "English", "page": 1, "quote": "Language: English", "basis": "explicit"}],
        "jurisdiction": {
            "value": "United States",
            "as_written": "OSHA 29 CFR 1910.1200",
            "page": 1,
            "quote": "Prepared in accordance with OSHA 29 CFR 1910.1200 (United States)",
            "basis": "explicit",
        },
        "jurisdiction_source": "stated",
        "revision_date": {"value": "2025-01-15", "as_written": "2025-01-15", "page": 1, "quote": "Revision Date: 2025-01-15", "basis": "explicit"},
        "revision_date_kind": "revision",
        "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
        "numbers": [{"type": "Mfr Part Number", "value": {"value": part_no, "as_written": part_no, "page": 1, "quote": f"Part No: {part_no}", "basis": "explicit"}, "label": "Part No"}],
        "sds_identifiers": [],
        "container": "Single",
        "has_exposure_scenario": False,
        "starting_page": None,
        "format_type": "16-section",
        "sections_found": 16,
        "incomplete": False,
        "doubts": [],
    }


class SessionsAndResumeTest(unittest.TestCase):

    def test_stale_reuse_invalidated_on_prompt_and_ref_change(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p1 = root / "f1.pdf"
            _make_pdf(p1, [[
                "SAFETY DATA SHEET",
                "Product: Demo Solvent",
                "Manufacturer: Demo Co",
                "Language: English",
                "Prepared in accordance with OSHA 29 CFR 1910.1200 (United States)",
                "Revision Date: 2025-01-15",
                "Part No: DS-100",
            ]])
            sub = submit_reply(json.dumps(_sample_rec()))
            run_dir = root / "inval_run"
            run_extraction(
                [p1],
                AgentModel([sub]),
                run_dir=run_dir,
                run_id="inv_1",
                today=date(2026, 12, 6),



                progress_stream=io.StringIO(),
            )

            # 1. nothing changed: the finished file is reused
            m_same = AgentModel([sub])
            run_extraction(
                [p1], m_same, run_dir=run_dir, run_id="inv_1", today=date(2026, 12, 6),
                progress_stream=io.StringIO(),
            )
            self.assertEqual(len(m_same.calls), 0)

            # 2. reference/code hash changed -> invalidates
            m_ref = AgentModel([sub])
            with patch("sds_core.runtime.run.context.compute_code_and_reference_hash", return_value="changed_ref_hash"):
                run_extraction(
                    [p1],
                    m_ref,
                    run_dir=run_dir,
                    run_id="inv_1",
                    today=date(2026, 12, 6),




                    progress_stream=io.StringIO(),
                )
            self.assertEqual(len(m_ref.calls), 1)

            # 3. prompt version changed -> invalidates
            m_pv = AgentModel([sub])
            with patch("sds_core.runtime.run.context.effective_prompt_version", return_value="step2-loop-v99"):
                run_extraction(
                    [p1],
                    m_pv,
                    run_dir=run_dir,
                    run_id="inv_1",
                    today=date(2026, 12, 6),




                    progress_stream=io.StringIO(),
                )
            self.assertEqual(len(m_pv.calls), 1)

            events = [json.loads(l) for l in (run_dir / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
            inval_reasons = [e.get("reason") for e in events if e.get("event_type") == "step_invalidated"]
            self.assertIn("prompt_version_changed", inval_reasons)
            self.assertIn("code_or_reference_changed", inval_reasons)



if __name__ == "__main__":
    unittest.main()
