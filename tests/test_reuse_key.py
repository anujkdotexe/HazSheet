from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.brain.version import effective_prompt_version
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.state import (
    compute_code_and_reference_hash,
    compute_file_hash,
)
from tests.agent_replies import AgentModel


def _make_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.drawString(72, 720, "SAFETY DATA SHEET")
    c.drawString(72, 700, "Section 1: Identification of the substance or mixture")
    c.drawString(72, 680, "Product Name: Reuse Demo Cleaner")
    c.drawString(72, 660, "Manufacturer: Demo Chem Inc.")
    c.drawString(72, 640, "Revision Date: 01/15/2026")
    c.drawString(72, 620, "Section 15: Regulatory information - United States")
    c.showPage()
    c.save()


def _valid_reply() -> str:
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {"value": "Reuse Demo Cleaner", "page": 1, "quote": "Product Name: Reuse Demo Cleaner", "as_written": "Reuse Demo Cleaner", "basis": "explicit"},
            "manufacturers": [{"value": "Demo Chem Inc.", "page": 1, "quote": "Manufacturer: Demo Chem Inc.", "as_written": "Demo Chem Inc.", "basis": "explicit"}],
            "suppliers": [],
            "languages": [{"value": "English", "page": 1, "quote": "SAFETY DATA SHEET", "as_written": "SAFETY DATA SHEET", "basis": "explicit"}],
            "jurisdiction": {"value": "United States", "page": 1, "quote": "Section 15: Regulatory information - United States", "as_written": "United States", "basis": "explicit"},
            "jurisdiction_source": "section15_or_top",
            "revision_date": {"value": "01/15/2026", "page": 1, "quote": "Revision Date: 01/15/2026", "as_written": "01/15/2026", "basis": "explicit"},
            "version_number": {"value": None, "page": None, "quote": None, "as_written": None, "basis": "explicit"},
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


class ReuseKeyTest(unittest.TestCase):
    def test_unchanged_reuses_and_selection_or_ctx_change_invalidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "doc.pdf"
            _make_pdf(pdf)
            run_dir = root / "run"

            # First run saves result.
            m1 = AgentModel(replies=[_valid_reply()], context_size=8192)
            run_extraction([pdf], m1, run_dir=run_dir, run_id="r1", today=date(2026, 12, 5))
            self.assertEqual(len(m1.calls), 1)
            s1 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s1["reused_count"], 0)
            self.assertEqual(s1["not_reused_count"], 1)
            self.assertEqual(s1["not_reused_reasons"], {"no_saved_result": 1})

            # Second run unchanged -> reuses with 0 model calls.
            m2 = AgentModel(replies=[_valid_reply()], context_size=8192)
            run_extraction([pdf], m2, run_dir=run_dir, run_id="r1", today=date(2026, 12, 5))
            self.assertEqual(len(m2.calls), 0)
            s2 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s2["reused_count"], 1)
            self.assertEqual(s2["not_reused_count"], 0)

            # Changed context_size -> does not reuse.
            m3 = AgentModel(replies=[_valid_reply()], context_size=16384)
            run_extraction([pdf], m3, run_dir=run_dir, run_id="r1", today=date(2026, 12, 5))
            self.assertEqual(len(m3.calls), 1)
            s3 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(s3["reused_count"], 0)
            self.assertEqual(s3["not_reused_reasons"], {"context_size_changed": 1})

    def test_changed_reference_or_code_file_invalidates_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_dir = root / "reference"
            code_dir = root / "sds_core"
            ref_dir.mkdir()
            code_dir.mkdir()
            (ref_dir / "list.json").write_text('{"a": 1}', encoding="utf-8")
            (code_dir / "mod.py").write_text("X = 1\n", encoding="utf-8")

            pdf = root / "doc.pdf"
            _make_pdf(pdf)
            run_dir = root / "run"

            with patch(
                "sds_core.runtime.run.context.compute_code_and_reference_hash",
                side_effect=lambda: compute_code_and_reference_hash(ref_dir, code_dir),
            ):
                m1 = AgentModel(replies=[_valid_reply()], context_size=8192)
                run_extraction([pdf], m1, run_dir=run_dir, run_id="r2", today=date(2026, 12, 5))
                self.assertEqual(len(m1.calls), 1)

                # Modify reference/ file -> must not reuse.
                (ref_dir / "list.json").write_text('{"a": 2}', encoding="utf-8")
                m2 = AgentModel(replies=[_valid_reply()], context_size=8192)
                run_extraction([pdf], m2, run_dir=run_dir, run_id="r2", today=date(2026, 12, 5))
                self.assertEqual(len(m2.calls), 1)
                s2 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
                self.assertEqual(s2["not_reused_reasons"], {"code_or_reference_changed": 1})

                # Modify sds_core/ file -> must not reuse.
                (code_dir / "mod.py").write_text("X = 2\n", encoding="utf-8")
                m3 = AgentModel(replies=[_valid_reply()], context_size=8192)
                run_extraction([pdf], m3, run_dir=run_dir, run_id="r2", today=date(2026, 12, 5))
                self.assertEqual(len(m3.calls), 1)
                s3 = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
                self.assertEqual(s3["not_reused_reasons"], {"code_or_reference_changed": 1})

    def test_legacy_state_db_does_not_crash_and_is_not_reused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "doc.pdf"
            _make_pdf(pdf)
            run_dir = root / "run"
            run_dir.mkdir(parents=True, exist_ok=True)
            db_path = run_dir / "state.sqlite"

            # Create an old-schema SQLite DB lacking context_size, select_pages, code_ref_hash.

            f_hash = compute_file_hash(pdf)
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE extractions (
                    run_id TEXT NOT NULL,
                    file_hash TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    prompt_version TEXT NOT NULL,
                    status TEXT NOT NULL,
                    record_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (run_id, file_hash, model_name, prompt_version)
                )
                """
            )
            conn.execute(
                """
                INSERT INTO extractions (
                    run_id, file_hash, file_name, model_name, prompt_version, status, record_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("legacy-run", f_hash, "doc.pdf", "fake-model", effective_prompt_version(), "Ready", "{}", "2026-01-01T00:00:00Z"),
            )
            conn.commit()
            conn.close()

            model = AgentModel(replies=[_valid_reply()], context_size=8192)
            run_extraction([pdf], model, run_dir=run_dir, run_id="legacy-run", today=date(2026, 12, 5))
            self.assertEqual(len(model.calls), 1)
            summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["reused_count"], 0)
            self.assertEqual(summary["not_reused_count"], 1)
            self.assertEqual(summary["not_reused_reasons"], {"legacy_state_format": 1})
