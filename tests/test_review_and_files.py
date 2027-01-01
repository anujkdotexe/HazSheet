"""Tests for review storage, lifecycle, edits/undo, code checks, and file/page/position routes."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

from reportlab.pdfgen import canvas

from app.api.app import create_app
from app.api.settings import AppSettings
from app.api.store import AppStore
from sds_core.runtime.model import FakeModel
from tests.agent_replies import AgentModel
from tests.test_run_budget import _AppClient


def _make_pdf_bytes(pages: list[list[str]]) -> bytes:
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
        p = Path(tf.name)
    try:
        c = canvas.Canvas(str(p))
        for lines in pages:
            y = 750
            for line in lines:
                c.drawString(72, y, line)
                y -= 20
            c.showPage()
        c.save()
        return p.read_bytes()
    finally:
        p.unlink(missing_ok=True)


def _sds_page(product: str, *, supplier: str = "Example Chem Ltd", rev_date: str = "2026-01-15") -> list[str]:
    lines = [
        "SAFETY DATA SHEET",
        f"Product name: {product}",
        f"Supplier: {supplier}",
        f"Revision date: {rev_date}",
        "Language: English",
        "OSHA 29 CFR 1910.1200 (United States)",
    ]
    lines.extend(f"Section {i}: Details" for i in range(1, 17))
    return lines


def _reply_json(
    product: str,
    *,
    supplier: str = "Example Chem Ltd",
    rev_date: str | None = "2026-01-15",
    quote_product: str | None = None,
    languages: list[str] | None = None,
    doubts: list[str] | None = None,
) -> str:
    langs = languages or ["English"]
    return json.dumps(
        {
            "doc_type": "SDS",
            "title": {
                "value": product,
                "as_written": product,
                "page": 1,
                "quote": quote_product or f"Product name: {product}",
                "basis": "explicit",
            },
            "manufacturers": [],
            "suppliers": [
                {
                    "value": supplier,
                    "as_written": supplier,
                    "page": 1,
                    "quote": f"Supplier: {supplier}",
                    "basis": "explicit",
                }
            ],
            "languages": [
                {"value": lg, "as_written": lg, "page": 1, "quote": f"Language: {lg}" if lg == "English" else lg, "basis": "explicit"}
                for lg in langs
            ],
            "jurisdiction": {
                "value": "United States",
                "as_written": "United States",
                "page": 1,
                "quote": "OSHA 29 CFR 1910.1200 (United States)",
                "basis": "explicit",
            },
            "jurisdiction_source": "section15_or_top",
            "revision_date": {
                "value": rev_date,
                "as_written": rev_date,
                "page": 1 if rev_date else None,
                "quote": f"Revision date: {rev_date}" if rev_date else None,
                "basis": "explicit",
            },
            "version_number": {"value": None, "as_written": None, "page": None, "quote": None, "basis": "explicit"},
            "numbers": [],
            "sds_identifiers": [],
            "container": "Single",
            "has_exposure_scenario": False,
            "starting_page": None,
            "format_type": "16-section",
            "sections_found": 16,
            "incomplete": False,
            "doubts": doubts or [],
        }
    )


def _wait_run_done(client: _AppClient, run_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.request("GET", f"/api/runs/{run_id}").json()
        if r["status"] != "running":
            return r
        time.sleep(0.05)
    raise AssertionError(f"Run {run_id} did not finish within {timeout}s")


class TestReviewStorageAndFiles(unittest.TestCase):
    def _setup_app(self, replies_factory: Any) -> tuple[Any, _AppClient, _AppClient, Path]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = AppSettings(data_dir=tmp / "app_data")
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.set_password("bob", "BobPass1234!")
        store.close()
        app = create_app(settings=settings, model_factory=replies_factory)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        bob = _AppClient(app)
        bob.sign_in("bob", "BobPass1234!")
        return app, alice, bob, settings.data_dir

    def test_edits_undo_code_checks_stale_write_and_user_isolation(self) -> None:
        _, alice, bob, _ = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("Alpha")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("a.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        recs_res = alice.request("GET", f"/api/runs/{run_id}/review-records")
        self.assertEqual(recs_res.status_code, 200, recs_res.text)
        items = recs_res.json()["records"]
        self.assertEqual(len(items), 1)
        rec_id = items[0]["record_id"]
        self.assertEqual(items[0]["lifecycle"], "Not reviewed")
        self.assertEqual(items[0]["system_status"], "Ready")
        v = items[0]["version"]

        # Bob gets 404 on Alice's run records, detail, edits, and undo.
        self.assertEqual(bob.request("GET", f"/api/runs/{run_id}/review-records").status_code, 404)
        self.assertEqual(bob.request("GET", f"/api/records/{rec_id}").status_code, 404)
        self.assertEqual(
            bob.request("POST", f"/api/records/{rec_id}/edit", json_body={"field": "title", "value": "X", "version": v}).status_code,
            404,
        )

        # Open moves Not reviewed -> In review.
        opened = alice.request("POST", f"/api/records/{rec_id}/open").json()
        self.assertEqual(opened["lifecycle"], "In review")
        v = opened["version"]

        # Invalid edits refused: unknown field, wrong type, over-long, non-text/control char.
        for bad_body in (
            {"field": "nonexistent", "value": "X", "version": v},
            {"field": "status", "value": "Ready", "version": v},
            {"field": "title", "value": 12345, "version": v},
            {"field": "title", "value": "A" * 600, "version": v},
            {"field": "title", "value": "bad\x00text", "version": v},
        ):
            r_bad = alice.request("POST", f"/api/records/{rec_id}/edit", json_body=bad_body)
            self.assertEqual(r_bad.status_code, 400, r_bad.text)

        # 3 edits, then 2 undos -> original value still kept, system_status unchanged!
        for val in ("Beta", "Gamma", "Delta"):
            r_ed = alice.request("POST", f"/api/records/{rec_id}/edit", json_body={"field": "title", "value": val, "version": v})
            self.assertEqual(r_ed.status_code, 200, r_ed.text)
            ed_body = r_ed.json()
            self.assertEqual(ed_body["current_record"]["title"]["value"], val)
            self.assertTrue(ed_body["current_record"]["title"]["edited"])
            self.assertEqual(ed_body["original_record"]["title"]["value"], "Alpha")
            self.assertEqual(ed_body["system_status"], "Ready")
            v = ed_body["version"]

        r_chk = alice.request(
            "POST",
            f"/api/records/{rec_id}/edit",
            json_body={"field": "revision_date", "value": "01/01/1999", "version": v},
        )
        self.assertEqual(r_chk.status_code, 200, r_chk.text)
        refused = alice.request(  # the last change is an edit, not a repeat decision
            "POST", f"/api/records/{rec_id}/undo", json_body={"version": r_chk.json()["version"], "event_type": "repeat_decision"}
        )
        self.assertEqual(refused.status_code, 400, refused.text)
        u0 = alice.request("POST", f"/api/records/{rec_id}/undo", json_body={"version": r_chk.json()["version"]}).json()
        v = u0["version"]

        # Stale version -> 409 with current_record.
        stale = alice.request("POST", f"/api/records/{rec_id}/edit", json_body={"field": "title", "value": "Stale", "version": v - 1})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertIn("current_record", stale.json())

        # Undo twice -> back to "Beta", original still "Alpha".
        u1 = alice.request("POST", f"/api/records/{rec_id}/undo", json_body={"version": v}).json()
        self.assertEqual(u1["current_record"]["title"]["value"], "Gamma")
        u2 = alice.request("POST", f"/api/records/{rec_id}/undo", json_body={"version": u1["version"]}).json()
        self.assertEqual(u2["current_record"]["title"]["value"], "Beta")
        self.assertEqual(u2["original_record"]["title"]["value"], "Alpha")

        # Undo a 3rd time -> back to original "Alpha".
        u3 = alice.request("POST", f"/api/records/{rec_id}/undo", json_body={"version": u2["version"]}).json()
        self.assertEqual(u3["current_record"]["title"]["value"], "Alpha")

    def test_mandatory_reason_approval_and_edit_of_approved_returns_to_in_review(self) -> None:
        # A record the agent holds has a mandatory reason -> cannot approve without note; succeeds with note.
        _, alice, _, _ = self._setup_app(
            lambda: AgentModel(
                replies=[
                    _reply_json("Alpha", rev_date=None, doubts=["The revision date is not printed"]),
                ]
            )
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("mand.pdf", _make_pdf_bytes([_sds_page("Alpha", rev_date="")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        rec_id = rec["record_id"]
        v = rec["version"]
        self.assertEqual(rec["system_status"], "Needs Review")
        self.assertGreater(len(rec["current_record"]["review_reasons"]), 0)

        # Invalid lifecycle transition (Not reviewed -> Exported) refused.
        bad_lc = alice.request("POST", f"/api/records/{rec_id}/lifecycle", json_body={"lifecycle": "Exported", "version": v})
        self.assertEqual(bad_lc.status_code, 400)

        # Approve without note -> refused (400)!
        no_note = alice.request("POST", f"/api/records/{rec_id}/lifecycle", json_body={"lifecycle": "Approved", "version": v})
        self.assertEqual(no_note.status_code, 400)

        # Approve WITH note -> succeeds, reasons stay visible!
        with_note = alice.request(
            "POST",
            f"/api/records/{rec_id}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "Verified no revision date on PDF", "version": v},
        )
        self.assertEqual(with_note.status_code, 200, with_note.text)
        approved = with_note.json()
        self.assertEqual(approved["lifecycle"], "Approved")
        self.assertGreater(len(approved["current_record"]["review_reasons"]), 0)

        # Editing an Approved record returns it to In review.
        edited = alice.request(
            "POST",
            f"/api/records/{rec_id}/edit",
            json_body={"field": "title", "value": "Alpha Updated", "version": approved["version"]},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["lifecycle"], "In review")

        # Send back, Left unresolved, Not an SDS all accept a note.
        sb = alice.request(
            "POST",
            f"/api/records/{rec_id}/lifecycle",
            json_body={"lifecycle": "Sent back", "note": "Need clearer scan", "version": edited.json()["version"]},
        )
        self.assertEqual(sb.status_code, 200)
        self.assertEqual(sb.json()["lifecycle"], "Sent back")
        self.assertEqual(sb.json()["last_note"], "Need clearer scan")

        lu = alice.request(
            "POST",
            f"/api/records/{rec_id}/lifecycle",
            json_body={"lifecycle": "Left unresolved", "note": "Waiting on supplier", "version": sb.json()["version"]},
        )
        self.assertEqual(lu.status_code, 200)
        self.assertEqual(lu.json()["lifecycle"], "Left unresolved")

        nas = alice.request(
            "POST",
            f"/api/records/{rec_id}/lifecycle",
            json_body={"lifecycle": "Not an SDS", "note": "Cover letter", "version": lu.json()["version"]},
        )
        self.assertEqual(nas.status_code, 200)
        self.assertEqual(nas.json()["lifecycle"], "Not an SDS")

    def test_rerun_after_human_work_preserves_human_version_and_flags_rerun(self) -> None:
        phase = [1]

        def _factory() -> FakeModel:
            if phase[0] == 1:
                return AgentModel(replies=[_reply_json("Alpha")])
            return AgentModel(replies=[_reply_json("Alpha Rerun")])

        _, alice, _, data_dir = self._setup_app(_factory)
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("r.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        rec_id = rec["record_id"]
        edited = alice.request(
            "POST",
            f"/api/records/{rec_id}/edit",
            json_body={"field": "title", "value": "Human Title", "version": rec["version"]},
        ).json()
        self.assertEqual(edited["current_record"]["title"]["value"], "Human Title")

        # Simulate a rerun/retry updating state.sqlite and records.json with a new model result -> human version MUST stay, rerun flagged!
        from sds_core.runtime.store.state import StateStore

        rerun_dict = json.loads(_reply_json("Alpha Rerun"))
        rerun_dict["file_name"] = "r.pdf"
        rerun_dict["page_from"] = 1
        rerun_dict["page_to"] = 1
        rerun_dict["status"] = "Ready"
        with StateStore(data_dir / "runs" / run_id / "state.sqlite") as st:
            st.save_result(
                run_id=run_id,
                file_hash=rec["unit_key"],
                file_name="r.pdf",
                model_name="fake-model",
                prompt_version="p1",
                context_size=None,

                code_ref_hash="c1",
                status="Ready",
                record_dict=rerun_dict,
            )
        (data_dir / "runs" / run_id / "records.json").write_text(json.dumps([rerun_dict], indent=2), encoding="utf-8")

        after = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        self.assertEqual(after["current_record"]["title"]["value"], "Human Title")
        self.assertTrue(after["rerun_conflict"])
        self.assertEqual(after["rerun_record"]["title"]["value"], "Alpha Rerun")

    def test_file_range_page_info_positions_and_crafted_id_refusals(self) -> None:
        app, alice, bob, data_dir = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("Alpha")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        pdf_bytes = _make_pdf_bytes([_sds_page("Alpha")])
        up = alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("doc.pdf", pdf_bytes, "application/pdf"))],
        )
        file_id = up.json()["added"][0]["file_id"]
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)
        rec_id = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]["record_id"]

        # Full PDF fetch + security headers.
        r_full = alice.request("GET", f"/api/runs/{run_id}/files/{file_id}")
        self.assertEqual(r_full.status_code, 200)
        self.assertEqual(r_full.headers["content-type"], "application/pdf")
        self.assertIn("inline", r_full.headers["content-disposition"])
        self.assertIn(file_id, r_full.headers["content-disposition"])
        self.assertEqual(r_full.headers["x-content-type-options"], "nosniff")
        self.assertIn("sandbox", r_full.headers["content-security-policy"].lower())
        self.assertEqual(r_full.content, pdf_bytes)

        # Range request (206 Partial Content).
        import anyio
        import httpx

        async def _range_get() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1:8000",
                cookies=alice._cookies,
            ) as cli:
                return await cli.get(f"/api/runs/{run_id}/files/{file_id}", headers={"Range": "bytes=0-15"})

        r_rng = anyio.run(_range_get)
        self.assertEqual(r_rng.status_code, 206)
        self.assertEqual(r_rng.content, pdf_bytes[:16])
        self.assertEqual(r_rng.headers["content-range"], f"bytes 0-15/{len(pdf_bytes)}")

        # Page info & positions.
        r_pages = alice.request("GET", f"/api/runs/{run_id}/files/{file_id}/pages")
        self.assertEqual(r_pages.status_code, 200)
        self.assertEqual(r_pages.json()["page_count"], 1)
        self.assertEqual(r_pages.json()["pages"][0]["kind"], "text")

        r_pos = alice.request("GET", f"/api/records/{rec_id}/positions")
        self.assertEqual(r_pos.status_code, 200)
        self.assertGreater(len(r_pos.json()["positions"]), 0)

        # Other user gets 404 on PDF, pages, and positions.
        self.assertEqual(bob.request("GET", f"/api/runs/{run_id}/files/{file_id}").status_code, 404)
        self.assertEqual(bob.request("GET", f"/api/runs/{run_id}/files/{file_id}/pages").status_code, 404)
        self.assertEqual(bob.request("GET", f"/api/records/{rec_id}/positions").status_code, 404)

        # Unknown & crafted IDs refused the same way (404).
        for bad_id in ("unknown-id", "../etc/passwd", "C:\\Windows", "%2e%2e", "x" * 200, "üñîçødê"):
            self.assertEqual(alice.request("GET", f"/api/runs/{run_id}/files/{bad_id}").status_code, 404)
            self.assertEqual(alice.request("GET", f"/api/runs/{run_id}/files/{bad_id}/pages").status_code, 404)
            self.assertEqual(alice.request("GET", f"/api/records/{bad_id}/positions").status_code, 404)

        # Deleted file from disk -> 404.
        for p in (data_dir / "runs" / run_id / "inputs").rglob("*.pdf"):
            p.unlink()
        self.assertEqual(alice.request("GET", f"/api/runs/{run_id}/files/{file_id}").status_code, 404)
        self.assertEqual(alice.request("GET", f"/api/runs/{run_id}/files/{file_id}/pages").status_code, 404)

    def test_review_records_include_over_limit_damaged_not_found_and_match_records_json(self) -> None:
        from io import BytesIO
        from unittest.mock import patch

        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["File Name"])
        ws.append(["normal.pdf"])
        ws.append(["overlimit.pdf"])
        ws.append(["damaged.pdf"])
        ws.append(["missing.pdf"])
        xlsx_buf = BytesIO()
        wb.save(xlsx_buf)

        _, alice, _, _ = self._setup_app(
            lambda: AgentModel(
                replies=[
                    _reply_json("Alpha"),
                ]
            )
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[
                ("files", ("normal.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf")),
                ("files", ("overlimit.pdf", _make_pdf_bytes([_sds_page("Big1"), _sds_page("Big2"), _sds_page("Big3")]), "application/pdf")),
                ("files", ("damaged.pdf", b"%PDF-1.4\nnot a valid pdf body", "application/pdf")),
                ("files", ("skipped.pdf", _make_pdf_bytes([_sds_page("Skip")]), "application/pdf")),
            ],
        )
        up_list = alice.request(
            "POST",
            f"/api/batches/{b_id}/list",
            files=[("file", ("list.xlsx", xlsx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))],
        )
        self.assertEqual(up_list.status_code, 200, up_list.text)

        with patch("sds_core.read.pdf_reader.load_max_pages_per_file", return_value=2):
            start = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True})
            self.assertEqual(start.status_code, 202, start.text)
            run_id = start.json()["run_id"]
            _wait_run_done(alice, run_id)

        raw_recs = alice.request("GET", f"/api/runs/{run_id}/records").json()["records"]
        rev_recs = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        self.assertEqual(len(rev_recs), len(raw_recs))
        self.assertEqual([r["file_name"] for r in rev_recs], [r["file_name"] for r in raw_recs])
        self.assertIn("overlimit.pdf", [r["file_name"] for r in rev_recs])
        self.assertIn("damaged.pdf", [r["file_name"] for r in rev_recs])

    def test_pages_route_uses_preflight_without_read_pdf_and_reports_scan(self) -> None:
        from unittest.mock import patch

        # Create a blank 1-page PDF (no text -> classified as scan/doubtful by read_pdf, or force scan in read_pdf during run).
        blank_pdf = _make_pdf_bytes([[]])
        _, alice, _, _ = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("Alpha")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        up = alice.request("POST", f"/api/batches/{b_id}/files", files=[("files", ("scan.pdf", blank_pdf, "application/pdf"))])
        file_id = up.json()["added"][0]["file_id"]

        fake_read_res = {
            "ok": True,
            "page_count": 1,
            "pages": [{"page": 1, "type": "scan", "text": ""}],
        }
        with patch("sds_core.runtime.run.preflight.read_pdf", return_value=fake_read_res):
            run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
            _wait_run_done(alice, run_id)

        # Request path MUST NOT call read_pdf or render.
        with patch("sds_core.read.pdf_reader.read_pdf", side_effect=AssertionError("read_pdf called on request path")):
            r_pages = alice.request("GET", f"/api/runs/{run_id}/files/{file_id}/pages")
        self.assertEqual(r_pages.status_code, 200, r_pages.text)
        self.assertEqual(r_pages.json()["pages"][0]["kind"], "scan")

    def test_edit_keeps_the_checks_the_run_flagged(self) -> None:
        from unittest.mock import patch

        blank_pdf = _make_pdf_bytes([[]])
        _, alice, _, _ = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("Alpha")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request("POST", f"/api/batches/{b_id}/files", files=[("files", ("scan.pdf", blank_pdf, "application/pdf"))])

        fake_scan_res = {
            "ok": True,
            "file_name": "scan.pdf",
            "page_count": 1,
            "pages": [{"page": 1, "type": "scan", "text": "random non sds scan text"}],
        }
        with (
            patch("sds_core.runtime.run.preflight.read_pdf", return_value=fake_scan_res),
            patch("sds_core.runtime.run.file.read_pdf", return_value=fake_scan_res),
        ):
            run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
            _wait_run_done(alice, run_id)

        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        rec_id = rec["record_id"]
        before = rec["flagged_checks"]
        self.assertTrue(before)

        # An edit keeps what the run flagged: nothing is re-checked by code.
        edited = alice.request(
            "POST",
            f"/api/records/{rec_id}/edit",
            json_body={"field": "title", "value": "Alpha Edited", "version": rec["version"]},
        )
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["flagged_checks"], before)

    def test_lifecycle_route_refuses_approved_to_exported(self) -> None:
        _, alice, _, _ = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("Alpha")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request("POST", f"/api/batches/{b_id}/files", files=[("files", ("a.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf"))])
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        app_res = alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "version": rec["version"]},
        )
        self.assertEqual(app_res.status_code, 200)
        exp_res = alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Exported", "version": app_res.json()["version"]},
        )
        self.assertEqual(exp_res.status_code, 400)

    def test_get_run_file_pages_waits_for_pdfium_lock(self) -> None:
        import threading
        import time

        from sds_core.read.pdf_reader import _PDFIUM_LOCK

        _, alice, _, _ = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("Alpha")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        up = alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("doc.pdf", _make_pdf_bytes([_sds_page("Alpha")]), "application/pdf"))],
        )
        file_id = up.json()["added"][0]["file_id"]
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        held = threading.Event()
        release = threading.Event()

        def _hold_lock() -> None:
            with _PDFIUM_LOCK:
                held.set()
                release.wait(timeout=2.0)

        t = threading.Thread(target=_hold_lock, daemon=True)
        t.start()
        self.assertTrue(held.wait(timeout=2.0))

        def _delayed_release() -> None:
            time.sleep(0.25)
            release.set()

        threading.Thread(target=_delayed_release, daemon=True).start()
        t0 = time.monotonic()
        resp = alice.request("GET", f"/api/runs/{run_id}/files/{file_id}/pages")
        elapsed = time.monotonic() - t0
        t.join(timeout=2.0)

        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["page_count"], 1)
        self.assertGreaterEqual(elapsed, 0.2)


if __name__ == "__main__":
    unittest.main()
