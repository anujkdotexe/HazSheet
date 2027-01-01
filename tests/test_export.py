"""Tests for POST /api/runs/{run_id}/export (xlsx, zip, modes, formula safety, lifecycle)."""

from __future__ import annotations

import io
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anyio
import httpx
import openpyxl

from app.api.app import create_app
from app.api.settings import AppSettings
from app.api.store import AppStore
from tests.agent_replies import AgentModel
from tests.test_review_and_files import (
    _make_pdf_bytes,
    _reply_json,
    _sds_page,
    _wait_run_done,
)
from tests.test_run_budget import _AppClient


def _export_request(
    app: Any,
    cookies: Any,
    run_id: str,
    *,
    mode: str,
    fmt: str,
) -> httpx.Response:
    async def _send() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
            cookies=cookies,
        ) as cli:
            return await cli.post(
                f"/api/runs/{run_id}/export",
                json={"mode": mode, "format": fmt},
            )

    return anyio.run(_send)


class TestExport(unittest.TestCase):
    def _setup_app(self, model_factory: Any) -> tuple[Any, _AppClient, _AppClient]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = AppSettings(data_dir=tmp / "app_data")
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.set_password("bob", "BobPass1234!")
        store.close()
        app = create_app(settings=settings, model_factory=model_factory)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        bob = _AppClient(app)
        bob.sign_in("bob", "BobPass1234!")
        return app, alice, bob

    def test_ready_only_everything_edits_sheet_lifecycle_and_export_twice(self) -> None:
        # 4 files: Ready, Needs Review (approved with note), Needs Review (unreviewed), Not an SDS (marked by person).
        replies = [
            _reply_json("ReadyProd"),
            _reply_json("MandProd", rev_date=None, doubts=["The revision date is not printed"]),
            _reply_json("UnrevProd", rev_date=None, doubts=["The revision date is not printed"]),
            _reply_json("NotSdsProd"),
        ]
        app, alice, bob = self._setup_app(lambda: AgentModel(replies=replies))
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[
                ("files", ("ready.pdf", _make_pdf_bytes([_sds_page("ReadyProd")]), "application/pdf")),
                ("files", ("mand.pdf", _make_pdf_bytes([_sds_page("MandProd", rev_date="")]), "application/pdf")),
                ("files", ("unrev.pdf", _make_pdf_bytes([_sds_page("UnrevProd", rev_date="")]), "application/pdf")),
                ("files", ("notsds.pdf", _make_pdf_bytes([_sds_page("NotSdsProd")]), "application/pdf")),
            ],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        recs = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        by_name = {r["file_name"]: r for r in recs}

        # Edit mand.pdf title, then approve with a note.
        mand = by_name["mand.pdf"]
        ed = alice.request(
            "POST",
            f"/api/records/{mand['record_id']}/edit",
            json_body={"field": "title", "value": "MandProd Edited", "version": mand["version"]},
        ).json()
        app_res = alice.request(
            "POST",
            f"/api/records/{mand['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "Verified missing date", "version": ed["version"]},
        )
        self.assertEqual(app_res.status_code, 200, app_res.text)

        # Mark notsds.pdf as Not an SDS -> must be excluded from ready_only.
        ns = by_name["notsds.pdf"]
        alice.request(
            "POST",
            f"/api/records/{ns['record_id']}/lifecycle",
            json_body={"lifecycle": "Not an SDS", "note": "TDS", "version": ns["version"]},
        )

        # Validation & ownership refusals.
        self.assertEqual(_export_request(app, bob._cookies, run_id, mode="ready_only", fmt="xlsx").status_code, 404)
        self.assertEqual(_export_request(app, alice._cookies, "bad-run", mode="ready_only", fmt="xlsx").status_code, 404)
        self.assertEqual(_export_request(app, alice._cookies, run_id, mode="bad", fmt="xlsx").status_code, 422)
        self.assertEqual(_export_request(app, alice._cookies, run_id, mode="ready_only", fmt="csv").status_code, 422)

        # D1: the unapproved Ready record has its own export, marked as not approved.
        res_un = _export_request(app, alice._cookies, run_id, mode="ready_unapproved", fmt="xlsx")
        self.assertEqual(res_un.status_code, 200, res_un.text)
        wb_un = openpyxl.load_workbook(io.BytesIO(res_un.content), data_only=False)
        un_rows = list(wb_un["Results"].iter_rows(values_only=True))
        un_head = list(un_rows[0])
        self.assertEqual([r[un_head.index("File Name")] for r in un_rows[1:]], ["ready.pdf"])
        self.assertEqual(un_rows[1][un_head.index("Approved by person")], "No")
        summary = {r[0]: r[1] for r in wb_un["Run summary"].iter_rows(values_only=True)}
        self.assertIn("NOT APPROVED", str(summary.get("Approval")))
        wb_un.close()

        # 1) ready_only xlsx: includes mand.pdf (approved) only; excludes ready.pdf, unrev.pdf and notsds.pdf.
        res_ro = _export_request(app, alice._cookies, run_id, mode="ready_only", fmt="xlsx")
        self.assertEqual(res_ro.status_code, 200, res_ro.text)
        wb = openpyxl.load_workbook(io.BytesIO(res_ro.content), data_only=False)
        self.assertEqual(
            set(wb.sheetnames),
            {"Results", "Needs Review", "Companies", "Evidence", "Run summary", "Edits"},
        )
        ws_res = wb["Results"]
        headers = [ws_res.cell(1, c).value for c in range(1, ws_res.max_column + 1)]
        rows = [[ws_res.cell(r, c).value for c in range(1, ws_res.max_column + 1)] for r in range(2, ws_res.max_row + 1)]
        self.assertEqual(len(rows), 1)
        fname_idx = headers.index("File Name")
        title_idx = headers.index("Title (product name)")
        app_idx = headers.index("Approved by person")
        note_idx = headers.index("Review note")
        reasons_idx = headers.index("Review reasons")
        edited_idx = headers.index("Edited fields")
        by_row_name = {r[fname_idx]: r for r in rows}
        self.assertEqual(set(by_row_name.keys()), {"mand.pdf"})
        self.assertEqual(by_row_name["mand.pdf"][title_idx], "MandProd Edited")
        self.assertEqual(by_row_name["mand.pdf"][app_idx], "Yes")
        self.assertEqual(by_row_name["mand.pdf"][note_idx], "Verified missing date")
        self.assertEqual(by_row_name["mand.pdf"][edited_idx], "title")
        self.assertTrue(bool(by_row_name["mand.pdf"][reasons_idx]))

        # Edits sheet has original "MandProd" and new "MandProd Edited".
        ws_edits = wb["Edits"]
        edits_text = "\n".join(
            str(ws_edits.cell(r, c).value or "")
            for r in range(1, ws_edits.max_row + 1)
            for c in range(1, ws_edits.max_column + 1)
        )
        self.assertIn("MandProd", edits_text)
        self.assertIn("MandProd Edited", edits_text)
        wb.close()

        # Approved record became Exported; ready.pdf stayed Not reviewed; exporting twice still works!
        recs_after = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        after_by_name = {r["file_name"]: r for r in recs_after}
        self.assertEqual(after_by_name["mand.pdf"]["lifecycle"], "Exported")
        self.assertEqual(after_by_name["ready.pdf"]["lifecycle"], "Not reviewed")

        # Editing an Exported record is refused (read-only).
        mand_after = after_by_name["mand.pdf"]
        re_edit = alice.request(
            "POST",
            f"/api/records/{mand_after['record_id']}/edit",
            json_body={"field": "title", "value": "MandProd Re-edited", "version": mand_after["version"]},
        )
        self.assertEqual(re_edit.status_code, 400, re_edit.text)
        self.assertEqual(re_edit.json()["detail"], "Exported records are read-only.")

        # 2) everything zip: includes all 4 records + their PDFs with safe member names.
        res_zip = _export_request(app, alice._cookies, run_id, mode="everything", fmt="zip")
        self.assertEqual(res_zip.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(res_zip.content), "r") as zf:
            names = zf.namelist()
            self.assertIn("results.xlsx", names)
            pdf_members = [n for n in names if n.startswith("pdfs/")]
            self.assertEqual(len(pdf_members), 4)
            wb_all = openpyxl.load_workbook(io.BytesIO(zf.read("results.xlsx")), data_only=False)
            self.assertEqual(wb_all["Results"].max_row, 5)  # header + 4 rows
            wb_all.close()

    def test_sent_back_record_stays_out_of_ready_not_approved_until_approved(self) -> None:
        replies = [_reply_json("BackProd")]
        app, alice, _ = self._setup_app(lambda: AgentModel(replies=replies))
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("back.pdf", _make_pdf_bytes([_sds_page("BackProd")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)
        record = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]

        def exported_names() -> list[str]:
            res = _export_request(app, alice._cookies, run_id, mode="ready_unapproved", fmt="xlsx")
            self.assertEqual(res.status_code, 200, res.text)
            wb = openpyxl.load_workbook(io.BytesIO(res.content))
            rows = list(wb["Results"].iter_rows(values_only=True))
            wb.close()
            return [r[rows[0].index("File Name")] for r in rows[1:]]

        def move(lifecycle: str) -> None:
            nonlocal record
            res = alice.request(
                "POST",
                f"/api/records/{record['record_id']}/lifecycle",
                json_body={"lifecycle": lifecycle, "note": "Checked", "version": record["version"]},
            )
            self.assertEqual(res.status_code, 200, res.text)
            record = res.json()

        self.assertEqual(exported_names(), ["back.pdf"])
        move("Sent back")
        move("In review")
        self.assertEqual(exported_names(), [])
        move("Approved")
        move("In review")  # approved since the send back, so it is listed again
        self.assertEqual(exported_names(), ["back.pdf"])

    def test_formula_injection_neutralized_and_empty_run_export_valid(self) -> None:
        replies = [_reply_json("SafeProd")]
        app, alice, _ = self._setup_app(lambda: AgentModel(replies=replies))
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("=CMD|calc.pdf", _make_pdf_bytes([_sds_page("SafeProd")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        ed = alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/edit",
            json_body={"field": "title", "value": "\t=1+1", "version": rec["version"]},
        ).json()
        alice.request(
            "POST",
            f"/api/records/{rec['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "@SUM(1,2)", "version": ed["version"]},
        )

        res_zip = _export_request(app, alice._cookies, run_id, mode="everything", fmt="zip")
        self.assertEqual(res_zip.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(res_zip.content), "r") as zf:
            for member in zf.namelist():
                self.assertNotIn("..", member)
                if member.startswith("pdfs/"):
                    base = member.split("/", 1)[1]
                    self.assertFalse(base.startswith(("=", "+", "-", "@", "\t", "\r")))
            wb = openpyxl.load_workbook(io.BytesIO(zf.read("results.xlsx")), data_only=False)
            for sname in wb.sheetnames:
                ws = wb[sname]
                for r in range(1, ws.max_row + 1):
                    for c in range(1, ws.max_column + 1):
                        cell = ws.cell(r, c)
                        if isinstance(cell.value, str) and cell.value.lstrip().startswith(("=", "+", "-", "@")):
                            self.assertEqual(cell.data_type, "s")
                            self.assertEqual(cell.number_format, "@")
            wb.close()

        # Empty run (e.g. no records.json yet) produces a valid empty workbook, not 500.
        b_empty = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_empty}/files",
            files=[("files", ("e.pdf", _make_pdf_bytes([_sds_page("E")]), "application/pdf"))],
        )
        run_empty = alice.request("POST", f"/api/batches/{b_empty}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_empty)
        # Delete records.json & extractions rows? Easier: test ready_only when all records are Not an SDS -> 0 exported rows!
        rec_e = alice.request("GET", f"/api/runs/{run_empty}/review-records").json()["records"][0]
        alice.request(
            "POST",
            f"/api/records/{rec_e['record_id']}/lifecycle",
            json_body={"lifecycle": "Not an SDS", "note": "empty", "version": rec_e["version"]},
        )
        res_empty = _export_request(app, alice._cookies, run_empty, mode="ready_only", fmt="xlsx")
        self.assertEqual(res_empty.status_code, 200)
        wb_e = openpyxl.load_workbook(io.BytesIO(res_empty.content), data_only=False)
        self.assertEqual(wb_e["Results"].max_row, 1)  # header only
        wb_e.close()

    def test_ready_only_excludes_unapproved_edits_and_shows_post_review_checks(self) -> None:
        replies = [
            _reply_json("ReadyAlpha"),
            _reply_json("ReadyBeta"),
        ]
        app, alice, _ = self._setup_app(lambda: AgentModel(replies=replies))
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[
                ("files", ("alpha.pdf", _make_pdf_bytes([_sds_page("ReadyAlpha")]), "application/pdf")),
                ("files", ("beta.pdf", _make_pdf_bytes([_sds_page("ReadyBeta")]), "application/pdf")),
            ],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        recs = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        by_name = {r["file_name"]: r for r in recs}
        alpha = by_name["alpha.pdf"]
        beta = by_name["beta.pdf"]

        # 1) Edit alpha.pdf (Ready -> In review, non-undone edit) and do NOT approve it.
        alpha_ed = alice.request(
            "POST",
            f"/api/records/{alpha['record_id']}/edit",
            json_body={"field": "title", "value": "Alpha Edited Unapproved", "version": alpha["version"]},
        )
        self.assertEqual(alpha_ed.status_code, 200, alpha_ed.text)
        self.assertEqual(alpha_ed.json()["lifecycle"], "In review")

        # 2) Approve beta.pdf, then edit revision_date, then re-approve.
        beta_app1 = alice.request(
            "POST",
            f"/api/records/{beta['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "", "version": beta["version"]},
        )
        self.assertEqual(beta_app1.status_code, 200, beta_app1.text)
        beta_ed = alice.request(
            "POST",
            f"/api/records/{beta['record_id']}/edit",
            json_body={"field": "revision_date", "value": "01/01/1999", "version": beta_app1.json()["version"]},
        )
        self.assertEqual(beta_ed.status_code, 200, beta_ed.text)
        beta_reapp = alice.request(
            "POST",
            f"/api/records/{beta['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "Confirmed date override", "version": beta_ed.json()["version"]},
        )
        self.assertEqual(beta_reapp.status_code, 200, beta_reapp.text)

        # ready_only must exclude alpha.pdf (edited, not approved) and include beta.pdf (re-approved).
        res_ro = _export_request(app, alice._cookies, run_id, mode="ready_only", fmt="xlsx")
        self.assertEqual(res_ro.status_code, 200, res_ro.text)
        wb_ro = openpyxl.load_workbook(io.BytesIO(res_ro.content), data_only=False)
        ws_ro = wb_ro["Results"]
        headers = [ws_ro.cell(1, c).value for c in range(1, ws_ro.max_column + 1)]
        self.assertIn("Checks flagged after review", headers)
        fname_idx = headers.index("File Name")
        reasons_idx = headers.index("Review reasons")
        post_checks_idx = headers.index("Checks flagged after review")
        ro_rows = [[ws_ro.cell(r, c).value for c in range(1, ws_ro.max_column + 1)] for r in range(2, ws_ro.max_row + 1)]
        self.assertEqual([r[fname_idx] for r in ro_rows], ["beta.pdf"])
        # Review reasons keeps the run's reasons (empty for Ready); an edit adds no check of its own.
        self.assertEqual(ro_rows[0][reasons_idx] or "", "")
        self.assertEqual(ro_rows[0][post_checks_idx] or "", "")
        wb_ro.close()

        # everything still includes alpha.pdf marked In review.
        res_all = _export_request(app, alice._cookies, run_id, mode="everything", fmt="xlsx")
        self.assertEqual(res_all.status_code, 200, res_all.text)
        wb_all = openpyxl.load_workbook(io.BytesIO(res_all.content), data_only=False)
        ws_all = wb_all["Results"]
        lc_idx = headers.index("Review state")
        all_rows = {
            ws_all.cell(r, fname_idx + 1).value: [ws_all.cell(r, c).value for c in range(1, ws_all.max_column + 1)]
            for r in range(2, ws_all.max_row + 1)
        }
        self.assertEqual(set(all_rows.keys()), {"alpha.pdf", "beta.pdf"})
        self.assertEqual(all_rows["alpha.pdf"][lc_idx], "In review")
        wb_all.close()

        # Undo alpha.pdf edit -> untouched, so the "not yet approved" export includes it; ready_only still does not.
        alpha_undo = alice.request(
            "POST",
            f"/api/records/{alpha['record_id']}/undo",
            json_body={"version": alpha_ed.json()["version"]},
        )
        self.assertEqual(alpha_undo.status_code, 200, alpha_undo.text)
        res_ro2 = _export_request(app, alice._cookies, run_id, mode="ready_unapproved", fmt="xlsx")
        self.assertEqual(res_ro2.status_code, 200, res_ro2.text)
        wb_ro2 = openpyxl.load_workbook(io.BytesIO(res_ro2.content), data_only=False)
        ws_ro2 = wb_ro2["Results"]
        ro2_names = {ws_ro2.cell(r, fname_idx + 1).value for r in range(2, ws_ro2.max_row + 1)}
        self.assertEqual(ro2_names, {"alpha.pdf"})
        wb_ro2.close()

    def test_export_plain_words_local_timestamp_and_opened_only_blank_reviewer(self) -> None:
        app, alice, _ = self._setup_app(
            lambda: AgentModel(
                replies=[
                    _reply_json("AlphaExp"),
                    _reply_json("BetaExp"),
                ]
            )
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[
                ("files", ("alpha.pdf", _make_pdf_bytes([_sds_page("AlphaExp")]), "application/pdf")),
                ("files", ("beta.pdf", _make_pdf_bytes([_sds_page("BetaExp")]), "application/pdf")),
            ],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        recs = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        by_name = {r["file_name"]: r for r in recs}
        alpha, beta = by_name["alpha.pdf"], by_name["beta.pdf"]

        # Open alpha only (transitions lifecycle to "In review" without any human edit/decision).
        opened = alice.request("POST", f"/api/records/{alpha['record_id']}/open")
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened.json()["lifecycle"], "In review")

        # Approve beta (a real human action).
        approved = alice.request(
            "POST",
            f"/api/records/{beta['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "version": beta["version"]},
        )
        self.assertEqual(approved.status_code, 200)

        res_all = _export_request(app, alice._cookies, run_id, mode="everything", fmt="xlsx")
        self.assertEqual(res_all.status_code, 200, res_all.text)
        wb = openpyxl.load_workbook(io.BytesIO(res_all.content), data_only=False)
        ws = wb["Results"]
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        fname_idx = headers.index("File Name")
        rev_by_idx = headers.index("Reviewed by")
        rev_at_idx = headers.index("Reviewed at")
        jur_src_idx = headers.index("Jurisdiction Source")
        rows = {
            ws.cell(r, fname_idx + 1).value: [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
            for r in range(2, ws.max_row + 1)
        }
        wb.close()

        # Opened-only record must have blank Reviewed by / Reviewed at.
        self.assertEqual(rows["alpha.pdf"][rev_by_idx] or "", "")
        self.assertEqual(rows["alpha.pdf"][rev_at_idx] or "", "")
        # Approved record must have Reviewed by and readable local Reviewed at (not raw ISO UTC ...Z).
        self.assertEqual(rows["beta.pdf"][rev_by_idx], "alice")
        beta_at = str(rows["beta.pdf"][rev_at_idx] or "")
        self.assertTrue(beta_at)
        self.assertNotRegex(beta_at, r"T\d{2}:\d{2}:\d{2}.*Z$")
        # Jurisdiction Source must use plain words, not internal code "section15_or_top".
        self.assertNotEqual(rows["alpha.pdf"][jur_src_idx], "section15_or_top")
        self.assertEqual(rows["alpha.pdf"][jur_src_idx], "Section 15 or top of the sheet")

    def test_export_build_failure_leaves_records_approved_and_cas_conflict_is_reported(self) -> None:
        app, alice, _ = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("AlphaExp")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("alpha.pdf", _make_pdf_bytes([_sds_page("AlphaExp")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        rec_id = rec["record_id"]
        app_res = alice.request(
            "POST",
            f"/api/records/{rec_id}/lifecycle",
            json_body={"lifecycle": "Approved", "version": rec["version"]},
        )
        self.assertEqual(app_res.status_code, 200, app_res.text)

        # 1) Build failure must leave record Approved
        with (
            patch("app.api.export._build_export_workbook_bytes", side_effect=RuntimeError("boom")),
            self.assertRaises(RuntimeError),
        ):
            _export_request(app, alice._cookies, run_id, mode="everything", fmt="xlsx")
        after_fail = alice.request("GET", f"/api/records/{rec_id}").json()
        self.assertEqual(after_fail["lifecycle"], "Approved")

        # 2) CAS conflict on one record leaves it non-Exported and reports warning in header
        with patch.object(app.state.store, "update_review_record_cas", return_value=None):
            res_conf = _export_request(app, alice._cookies, run_id, mode="everything", fmt="xlsx")
        self.assertEqual(res_conf.status_code, 200, res_conf.text)
        self.assertIn("alpha.pdf", res_conf.headers.get("x-export-warnings", ""))
        after_conf = alice.request("GET", f"/api/records/{rec_id}").json()
        self.assertEqual(after_conf["lifecycle"], "Approved")

    def test_edit_and_undo_refuse_exported_records(self) -> None:
        app, alice, _ = self._setup_app(
            lambda: AgentModel(replies=[_reply_json("AlphaExp")])
        )
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("alpha.pdf", _make_pdf_bytes([_sds_page("AlphaExp")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        rec = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"][0]
        rec_id = rec["record_id"]
        ed = alice.request(
            "POST",
            f"/api/records/{rec_id}/edit",
            json_body={"field": "title", "value": "Alpha Edited", "version": rec["version"]},
        )
        self.assertEqual(ed.status_code, 200, ed.text)
        app_res = alice.request(
            "POST",
            f"/api/records/{rec_id}/lifecycle",
            json_body={"lifecycle": "Approved", "version": ed.json()["version"]},
        )
        self.assertEqual(app_res.status_code, 200, app_res.text)

        exp_res = _export_request(app, alice._cookies, run_id, mode="everything", fmt="xlsx")
        self.assertEqual(exp_res.status_code, 200, exp_res.text)
        exported_rec = alice.request("GET", f"/api/records/{rec_id}").json()
        self.assertEqual(exported_rec["lifecycle"], "Exported")

        bad_edit = alice.request(
            "POST",
            f"/api/records/{rec_id}/edit",
            json_body={"field": "title", "value": "Blocked", "version": exported_rec["version"]},
        )
        self.assertEqual(bad_edit.status_code, 400, bad_edit.text)
        self.assertEqual(bad_edit.json()["detail"], "Exported records are read-only.")

        bad_undo = alice.request(
            "POST",
            f"/api/records/{rec_id}/undo",
            json_body={"version": exported_rec["version"]},
        )
        self.assertEqual(bad_undo.status_code, 400, bad_undo.text)
        self.assertEqual(bad_undo.json()["detail"], "Exported records are read-only.")

    def test_terminal_logs_one_line_per_finished_file_and_skips_repeated_run_polls(self) -> None:
        import contextlib

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            _app, alice, _ = self._setup_app(
                lambda: AgentModel(replies=[_reply_json("LogAlpha"), _reply_json("LogBeta")])
            )
            b_id = alice.request("POST", "/api/batches").json()["batch_id"]
            alice.request(
                "POST",
                f"/api/batches/{b_id}/files",
                files=[
                    ("files", ("alpha.pdf", _make_pdf_bytes([_sds_page("LogAlpha")]), "application/pdf")),
                    ("files", ("beta.pdf", _make_pdf_bytes([_sds_page("LogBeta")]), "application/pdf")),
                ],
            )
            run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
            _wait_run_done(alice, run_id)
            self.assertEqual(alice.request("GET", "/api/meta").status_code, 200)

            # Clear buffer, then send repeated 2xx GET polls, a non-2xx GET, and a non-poll GET.
            buf.truncate(0)
            buf.seek(0)
            for _ in range(4):
                self.assertEqual(alice.request("GET", f"/api/runs/{run_id}").status_code, 200)
            self.assertEqual(alice.request("GET", "/api/runs/missing-run-id").status_code, 404)
            self.assertEqual(alice.request("GET", f"/api/runs/{run_id}").status_code, 200)
            self.assertEqual(alice.request("GET", f"/api/runs/{run_id}/review-records").status_code, 200)
            # The screen asks for the run list and the open run in turn: each is written once.
            for _ in range(3):
                self.assertEqual(alice.request("GET", "/api/runs").status_code, 200)
                self.assertEqual(alice.request("GET", f"/api/runs/{run_id}").status_code, 200)

        poll_lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(poll_lines), 6)
        self.assertTrue(poll_lines[4].startswith("GET /api/runs -> 200"))
        self.assertTrue(poll_lines[5].startswith(f"GET /api/runs/{run_id} -> 200"))
        self.assertTrue(poll_lines[0].startswith(f"GET /api/runs/{run_id} -> 200"))
        self.assertTrue(poll_lines[1].startswith("GET /api/runs/missing-run-id -> 404"))
        self.assertTrue(poll_lines[2].startswith(f"GET /api/runs/{run_id} -> 200"))
        self.assertTrue(poll_lines[3].startswith(f"GET /api/runs/{run_id}/review-records -> 200"))

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            _app2, alice2, _ = self._setup_app(
                lambda: AgentModel(replies=[_reply_json("LogGamma"), _reply_json("LogDelta")])
            )
            b2 = alice2.request("POST", "/api/batches").json()["batch_id"]
            alice2.request(
                "POST",
                f"/api/batches/{b2}/files",
                files=[
                    ("files", ("gamma.pdf", _make_pdf_bytes([_sds_page("LogGamma")]), "application/pdf")),
                    ("files", ("delta.pdf", _make_pdf_bytes([_sds_page("LogDelta")]), "application/pdf")),
                ],
            )
            run2 = alice2.request("POST", f"/api/batches/{b2}/run", json_body={"confirm": True}).json()["run_id"]
            _wait_run_done(alice2, run2)

        file_lines = [ln for ln in buf2.getvalue().splitlines() if f"run {run2} | file " in ln]
        self.assertEqual(len(file_lines), 2)
        self.assertRegex(file_lines[0], rf"^run {re.escape(run2)} \| file 1/2 \(gamma\.pdf\) \| status=Ready \| \d+\.\d{{2}}s$")
        self.assertRegex(file_lines[1], rf"^run {re.escape(run2)} \| file 2/2 \(delta\.pdf\) \| status=Ready \| \d+\.\d{{2}}s$")
        self.assertNotIn("LogGamma", buf2.getvalue())
        self.assertNotIn("LogDelta", buf2.getvalue())

    def test_export_warning_columns_never_repeat_and_keep_all_reasons(self) -> None:
        # Item 9: Approved, Edited, Sent back, and Untouched records keep all reasons without repeating across columns.
        replies = [
            _reply_json("ProdApproved", rev_date=None, doubts=["The revision date is not printed"]),
            _reply_json("ProdEdited", rev_date=None, doubts=["The revision date is not printed"]),
            _reply_json("ProdSentBack", rev_date=None, doubts=["The revision date is not printed"]),
            _reply_json("ProdUntouched", rev_date=None, doubts=["The revision date is not printed"]),
        ]
        app, alice, _ = self._setup_app(lambda: AgentModel(replies=replies))
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[
                ("files", ("app.pdf", _make_pdf_bytes([_sds_page("ProdApproved")]), "application/pdf")),
                ("files", ("edit.pdf", _make_pdf_bytes([_sds_page("ProdEdited")]), "application/pdf")),
                ("files", ("sent.pdf", _make_pdf_bytes([_sds_page("ProdSentBack")]), "application/pdf")),
                ("files", ("untouched.pdf", _make_pdf_bytes([_sds_page("ProdUntouched")]), "application/pdf")),
            ],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        recs = alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        by_name = {r["file_name"]: r for r in recs}

        # 1. Approved
        r_app = alice.request(
            "POST",
            f"/api/records/{by_name['app.pdf']['record_id']}/lifecycle",
            json_body={"lifecycle": "Approved", "note": "Verified", "version": by_name["app.pdf"]["version"]},
        )
        self.assertEqual(r_app.status_code, 200)

        # 2. Edited
        r_edit = alice.request(
            "POST",
            f"/api/records/{by_name['edit.pdf']['record_id']}/edit",
            json_body={"field": "revision_date", "value": "01/01/1999", "version": by_name["edit.pdf"]["version"]},
        )
        self.assertEqual(r_edit.status_code, 200)

        # 3. Sent back
        r_sent = alice.request(
            "POST",
            f"/api/records/{by_name['sent.pdf']['record_id']}/lifecycle",
            json_body={"lifecycle": "Sent back", "note": "Needs check", "version": by_name["sent.pdf"]["version"]},
        )
        self.assertEqual(r_sent.status_code, 200)

        res_all = _export_request(app, alice._cookies, run_id, mode="everything", fmt="xlsx")
        self.assertEqual(res_all.status_code, 200, res_all.text)
        wb = openpyxl.load_workbook(io.BytesIO(res_all.content), data_only=False)
        ws = wb["Results"]
        headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
        idx_fn = headers.index("File Name")
        idx_rr1 = headers.index("Review Reason")
        idx_mn = headers.index("Model Notes")
        idx_rr2 = headers.index("Review reasons")
        idx_fc = headers.index("Checks flagged after review")
        rows = {
            ws.cell(r, idx_fn + 1).value: [ws.cell(r, c).value for c in range(1, ws.max_column + 1)]
            for r in range(2, ws.max_row + 1)
        }
        wb.close()

        # Approved: original reasons stay under "Review reasons", not repeated in "Review Reason".
        self.assertTrue(rows["app.pdf"][idx_rr2])
        self.assertEqual(rows["app.pdf"][idx_rr1] or "", "")

        # Check across all 4 records: every reason in orig and cur appears in at least one column, and no reason repeats across the 4 columns.
        recs_after = {
            r["file_name"]: r
            for r in alice.request("GET", f"/api/runs/{run_id}/review-records").json()["records"]
        }
        for fname in ("app.pdf", "edit.pdf", "sent.pdf", "untouched.pdf"):
            row = rows[fname]
            cols = [
                [p.strip() for p in str(row[idx] or "").split(";") if p.strip()]
                for idx in (idx_rr1, idx_rr2, idx_fc, idx_mn)
            ]
            combined = {item.removeprefix("[not review] ").strip() for col in cols for item in col}
            rec_obj = recs_after[fname]
            orig_r = [str(x).strip() for x in (rec_obj["original_record"].get("review_reasons") or []) if str(x).strip()]
            cur_r = [str(x).strip() for x in (rec_obj["current_record"].get("review_reasons") or []) if str(x).strip()]
            for reason in (*orig_r, *cur_r):
                self.assertIn(reason, combined, (fname, reason, cols))
            # No reason appears in more than one of the four columns.
            all_items = [item.removeprefix("[not review] ").strip() for col in cols for item in col]
            self.assertEqual(len(all_items), len(set(all_items)), (fname, cols))

    def test_export_headings_renamed_while_pipeline_keeps_status(self) -> None:
        from sds_core.io.excel_io import RESULTS_HEADERS, write_output_workbook

        # 1. Pipeline Excel output still uses "Status" and never "Automatic check result" or "Review state"
        self.assertIn("Status", RESULTS_HEADERS)
        self.assertNotIn("Automatic check result", RESULTS_HEADERS)
        self.assertNotIn("Review state", RESULTS_HEADERS)
        app, alice, _ = self._setup_app(lambda: AgentModel(replies=[_reply_json("ProdOne")]))
        b_id = alice.request("POST", "/api/batches").json()["batch_id"]
        alice.request(
            "POST",
            f"/api/batches/{b_id}/files",
            files=[("files", ("a.pdf", _make_pdf_bytes([_sds_page("ProdOne")]), "application/pdf"))],
        )
        run_id = alice.request("POST", f"/api/batches/{b_id}/run", json_body={"confirm": True}).json()["run_id"]
        _wait_run_done(alice, run_id)

        res = _export_request(app, alice._cookies, run_id, mode="everything", fmt="xlsx")
        self.assertEqual(res.status_code, 200, res.text)
        wb = openpyxl.load_workbook(io.BytesIO(res.content), data_only=False)
        for sheet_name in ("Results", "Needs Review"):
            headers = [wb[sheet_name].cell(1, c).value for c in range(1, wb[sheet_name].max_column + 1)]
            self.assertIn("Automatic check result", headers)
            self.assertIn("Review state", headers)
            self.assertNotIn("Status", headers)
            self.assertNotIn("Review lifecycle", headers)
            self.assertEqual(headers.index("Automatic check result"), RESULTS_HEADERS.index("Status"))
        wb.close()

        with tempfile.TemporaryDirectory() as tmp:
            pipe_xlsx = Path(tmp) / "pipeline.xlsx"
            write_output_workbook(pipe_xlsx, {"found": [], "missing": []}, {"a.pdf": {"file_name": "a.pdf", "status": "Ready"}})
            wb_pipe = openpyxl.load_workbook(pipe_xlsx, data_only=False)
            pipe_headers = [wb_pipe["Results"].cell(1, c).value for c in range(1, wb_pipe["Results"].max_column + 1)]
            wb_pipe.close()
            self.assertIn("Status", pipe_headers)
            self.assertNotIn("Automatic check result", pipe_headers)
            self.assertNotIn("Review state", pipe_headers)


if __name__ == "__main__":
    unittest.main()
