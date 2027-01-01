"""Tests for storing digital-page quote positions beside records in StateStore."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from sds_core.runtime.model import FakeModel
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.store.state import StateStore, compute_file_hash
from tests.agent_replies import AgentModel

TODAY = date(2026, 12, 14)


def _sds_payload(
    *,
    title: str,
    mfr: str,
    part_no: str,
    page: int,
    rev_date: str = "01/15/2025",
) -> dict[str, Any]:
    return {
        "doc_type": "SDS",
        "title": {
            "value": title,
            "as_written": title,
            "page": page,
            "quote": f"Product Name: {title}",
            "basis": "explicit",
        },
        "manufacturers": [
            {
                "value": mfr,
                "as_written": mfr,
                "page": page,
                "quote": f"Manufacturer: {mfr}",
                "basis": "explicit",
            }
        ],
        "suppliers": [],
        "languages": [
            {
                "value": "English",
                "as_written": "English",
                "page": page,
                "quote": "SAFETY DATA SHEET",
                "basis": "explicit",
            }
        ],
        "jurisdiction_evidence": [
            {
                "kind": "stated",
                "value": {
                    "value": "United States",
                    "as_written": "United States",
                    "page": page,
                    "quote": "OSHA (United States)",
                    "basis": "explicit",
                },
            }
        ],
        "revision_date": {
            "value": rev_date,
            "as_written": rev_date,
            "page": page,
            "quote": f"Revision Date: {rev_date}",
            "basis": "explicit",
        },
        "revision_date_kind": "revision",
        "version_number": {
            "value": None,
            "as_written": None,
            "page": None,
            "quote": None,
            "basis": "explicit",
        },
        "numbers": [
            {
                "type": "Mfr Part Number",
                "value": {
                    "value": part_no,
                    "as_written": part_no,
                    "page": page,
                    "quote": f"Part No: {part_no}",
                    "basis": "explicit",
                },
                "label": "Part No",
            }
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


def _draw_sds_page(
    c: canvas.Canvas,
    *,
    title: str,
    mfr: str,
    part_no: str,
    rev_date: str = "01/15/2025",
    extra_heading: str = "",
) -> None:
    c.setFont("Helvetica", 11)
    y = 750
    if extra_heading:
        c.drawString(72, y, extra_heading)
        y -= 18
    lines = [
        "SAFETY DATA SHEET",
        f"Product Name: {title}",
        f"Manufacturer: {mfr}",
        f"Part No: {part_no}",
        f"Revision Date: {rev_date}",
        "OSHA (United States)",
        "1. IDENTIFICATION",
    ]
    for n in range(2, 17):
        lines.append(f"{n}. SECTION {n}")
    for ln in lines:
        c.drawString(72, y, ln)
        y -= 16


def _make_pdf(path: Path, page_specs: list[dict[str, Any]]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    for idx, spec in enumerate(page_specs):
        if idx > 0:
            c.showPage()
        if spec.get("cover"):
            c.setFont("Helvetica", 12)
            for i, ln in enumerate(spec["lines"]):
                c.drawString(72, 740 - i * 18, ln)
        else:
            _draw_sds_page(
                c,
                title=spec["title"],
                mfr=spec["mfr"],
                part_no=spec["part_no"],
                extra_heading=spec.get("extra_heading", ""),
            )
    c.save()


def _make_fake_model(payloads: list[dict[str, Any]]) -> FakeModel:
    return AgentModel(replies=[json.dumps(p) for p in payloads], model_name="fake-pos-model")


class TestPositionsStore(unittest.TestCase):
    """Tests for locating and storing quote positions in StateStore during runs."""

    def test_plain_file_stores_positions_and_records_json_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf = root / "plain.pdf"
            _make_pdf(pdf, [{"title": "Alpha Clean", "mfr": "Acme Labs", "part_no": "AC-100"}])
            run_dir = root / "run1"
            model = _make_fake_model([_sds_payload(title="Alpha Clean", mfr="Acme Labs", part_no="AC-100", page=1)])

            records = run_extraction(
                [pdf],
                model,
                today=TODAY,
                run_dir=run_dir,
                db_path=run_dir / "state.sqlite",
                run_id="run_plain",


            )
            self.assertEqual(len(records), 1)
            self.assertNotIn("positions", records[0])

            fhash = compute_file_hash(pdf)
            with StateStore(run_dir / "state.sqlite") as store:
                stored = store.get_positions("run_plain", fhash)
            assert stored is not None
            by_field = {item["field"]: item for item in stored}
            self.assertIn("title", by_field)
            self.assertIn("manufacturers[0]", by_field)
            self.assertIn("numbers[0]", by_field)
            self.assertEqual(by_field["title"]["page"], 1)
            self.assertEqual(by_field["title"]["status"], "found")
            self.assertEqual(len(by_field["title"]["places"]), 1)
            self.assertEqual(len(by_field["title"]["places"][0]["value_rects"]), 1)

    def test_two_sds_in_one_file_stores_physical_pages(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf = root / "two_sds.pdf"
            _make_pdf(
                pdf,
                [
                    {"title": "First Solvent", "mfr": "First Co", "part_no": "F-1"},
                    {"title": "Second Solvent", "mfr": "Second Co", "part_no": "S-2"},
                ],
            )
            run_dir = root / "run_split"
            model = _make_fake_model(
                [
                    {**_sds_payload(title="First Solvent", mfr="First Co", part_no="F-1", page=1),
                     "this_sds": {"page_from": 1, "page_to": 1}, "other_sds": [{"page_from": 2, "page_to": 2}]},
                    _sds_payload(title="Second Solvent", mfr="Second Co", part_no="S-2", page=1),
                ]
            )
            records = run_extraction(
                [pdf],
                model,
                today=TODAY,
                run_dir=run_dir,
                db_path=run_dir / "state.sqlite",
                run_id="run_two",


            )
            self.assertEqual(len(records), 2)
            fhash = compute_file_hash(pdf)
            with StateStore(run_dir / "state.sqlite") as store:
                pos1 = store.get_positions("run_two", fhash)  # the first sheet is saved under the file itself
                pos2 = store.get_positions("run_two", f"{fhash}:p2-2")
            assert pos1 is not None and pos2 is not None
            by1 = {item["field"]: item for item in pos1}
            by2 = {item["field"]: item for item in pos2}
            self.assertEqual(by1["title"]["page"], 1)
            self.assertEqual(by1["title"]["status"], "found")
            self.assertEqual(by2["title"]["page"], 2)
            self.assertEqual(by2["title"]["status"], "found")

    def test_resume_keeps_positions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf = root / "resume.pdf"
            _make_pdf(pdf, [{"title": "Resume Oil", "mfr": "Res Co", "part_no": "RO-1"}])
            run_dir = root / "run_res"
            model1 = _make_fake_model([_sds_payload(title="Resume Oil", mfr="Res Co", part_no="RO-1", page=1)])
            run_extraction(
                [pdf],
                model1,
                today=TODAY,
                run_dir=run_dir,
                db_path=run_dir / "state.sqlite",
                run_id="run_res",


            )
            fhash = compute_file_hash(pdf)
            with StateStore(run_dir / "state.sqlite") as store:
                first_pos = store.get_positions("run_res", fhash)
            assert first_pos is not None

            # Resume with same run_id: model must not be called, positions remain intact
            model2 = _make_fake_model([])
            run_extraction(
                [pdf],
                model2,
                today=TODAY,
                run_dir=run_dir,
                db_path=run_dir / "state.sqlite",
                run_id="run_res",


            )
            with StateStore(run_dir / "state.sqlite") as store:
                resumed_pos = store.get_positions("run_res", fhash)
            self.assertEqual(resumed_pos, first_pos)

    def test_locator_raising_logs_trace_and_records_identical(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf = root / "err.pdf"
            _make_pdf(pdf, [{"title": "Err Fluid", "mfr": "Err Co", "part_no": "EF-9"}])
            run_dir_ok = root / "run_ok"
            run_dir_err = root / "run_err"

            rec_ok = run_extraction(
                [pdf],
                _make_fake_model([_sds_payload(title="Err Fluid", mfr="Err Co", part_no="EF-9", page=1)]),
                today=TODAY,
                run_dir=run_dir_ok,
                run_id="run_cmp",


            )
            with patch("sds_core.runtime.run.file.locate_record_positions", side_effect=RuntimeError("boom")):
                rec_err = run_extraction(
                    [pdf],
                    _make_fake_model([_sds_payload(title="Err Fluid", mfr="Err Co", part_no="EF-9", page=1)]),
                    today=TODAY,
                    run_dir=run_dir_err,
                    db_path=run_dir_err / "state.sqlite",
                    run_id="run_cmp",


                )
            self.assertEqual(rec_err, rec_ok)
            trace_lines = [
                json.loads(ln)
                for ln in (run_dir_err / "trace.jsonl").read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
            pos_events = [ev for ev in trace_lines if ev.get("step") == "positions"]
            self.assertEqual(len(pos_events), 1)
            self.assertEqual(pos_events[0]["outcome"], "positions_missing")

    def test_existing_state_sqlite_without_positions_table_opens(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy_state.sqlite"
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
            conn.commit()
            conn.close()

            with StateStore(db_path) as store:
                self.assertIsNone(store.get_positions("r1", "h1"))
                store.save_positions("r1", "h1", [{"field": "title", "page": 1, "status": "found", "places": []}])
                self.assertEqual(
                    store.get_positions("r1", "h1"),
                    [{"field": "title", "page": 1, "status": "found", "places": []}],
                )

    def test_stale_positions_deleted_when_rerun_locator_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pdf = root / "stale.pdf"
            _make_pdf(pdf, [{"title": "Stale Solvent", "mfr": "Stale Co", "part_no": "ST-1"}])
            run_dir = root / "run_stale"
            db_path = run_dir / "state.sqlite"
            fhash = compute_file_hash(pdf)

            run_extraction(
                [pdf],
                _make_fake_model([_sds_payload(title="Stale Solvent", mfr="Stale Co", part_no="ST-1", page=1)]),
                today=TODAY,
                run_dir=run_dir,
                db_path=db_path,
                run_id="run_stale",


            )
            with StateStore(db_path) as store:
                self.assertIsNotNone(store.get_positions("run_stale", fhash))

            # Rerun with a different prompt/model or invalidated reuse where locator raises:
            # stale positions for (run_id, state_key) must be removed.
            with patch("sds_core.runtime.run.file.locate_record_positions", side_effect=RuntimeError("boom")):
                run_extraction(
                    [pdf],
                    AgentModel(
                        replies=[json.dumps(_sds_payload(title="Stale Solvent", mfr="Stale Co", part_no="ST-1", page=1))],
                        model_name="fake-pos-model-2",
                    ),
                    today=TODAY,
                    run_dir=run_dir,
                    db_path=db_path,
                    run_id="run_stale",


                )
            with StateStore(db_path) as store:
                self.assertIsNone(store.get_positions("run_stale", fhash))


if __name__ == "__main__":
    unittest.main()
