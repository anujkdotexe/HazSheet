"""Tests for Compare (repeat) backend routes, ownership, CAS versioning, and undo."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl

from app.api import AppSettings, create_app
from app.api.review import stable_record_id
from app.api.store import AppStore
from sds_core.extract import fields as f
from tests.test_app_api import _AppClient


class TestCompareRepeatApi(unittest.TestCase):
    def _setup(self) -> tuple[Path, _AppClient, _AppClient]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = AppSettings(
            data_dir=tmp / "data",
            web_dist_dir=tmp / "missing_dist",
            dev_origin="",
        )
        setup_store = AppStore(settings.data_dir / "app.sqlite")
        setup_store.set_password("alice", "AlicePass123!")
        setup_store.set_password("bob", "BobPass123!")
        setup_store.close()
        with patch("sds_core.runtime.spend.monthly_ledger.load_monthly_limit_usd", return_value=None):
            app = create_app(settings=settings)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        store = app.state.store
        self._store = store
        alice = _AppClient(app)
        bob = _AppClient(app)
        self.assertEqual(alice.request("POST", "/api/session", json_body={"user_id": "alice", "password": "AlicePass123!"}).status_code, 200)
        self.assertEqual(bob.request("POST", "/api/session", json_body={"user_id": "bob", "password": "BobPass123!"}).status_code, 200)

        # Seed 3 records in run-cmp-1: original, repeat candidate, and non-candidate
        batch = store.create_batch("alice")
        store.try_create_run(
            run_id="run-cmp-1",
            user_id="alice",
            batch_id=batch["batch_id"],
            model_name="fake-model",
            prompt_version="v1",
            context_size=None,
            has_list=False,
            files=[],
        )

        orig_rec = {
            "title": {"value": "Alpha Solvent"},
            "revision_date": {"value": "01/10/2026"},
            "case_type": None,
        }
        rep_rec = {
            "title": {"value": "Alpha Solvent"},
            "revision_date": {"value": "02/10/2026"},
            "case_type": "Possible repeat",
        }
        other_rec = {
            "title": {"value": "Beta Acid"},
            "revision_date": {"value": "03/10/2026"},
            "case_type": None,
        }

        store.upsert_synced_review_record(
            record_id=stable_record_id("run-cmp-1", "file-orig:1-2"),
            run_id="run-cmp-1",
            user_id="alice",
            unit_key="file-orig:1-2",
            seq=0,
            file_id="file-orig",
            file_name="alpha_sds.pdf",
            page_from=1,
            page_to=2,
            record_json=json.dumps(orig_rec),
            system_status="Ready",
            flagged_checks_json="[]",
            now_iso="2026-12-16T00:01:00Z",
        )
        store.upsert_synced_review_record(
            record_id=stable_record_id("run-cmp-1", "file-rep:1-2"),
            run_id="run-cmp-1",
            user_id="alice",
            unit_key="file-rep:1-2",
            seq=1,
            file_id="file-rep",
            file_name="alpha_copy.pdf",
            page_from=1,
            page_to=2,
            record_json=json.dumps(rep_rec),
            system_status="Needs Review",
            flagged_checks_json=json.dumps(
                [
                    {
                        "check": f.POSSIBLE_REPEAT_CHECK,
                        "reason": "Possible duplicate of alpha_sds.pdf (text similarity 0.98); check revision date and values",
                        "field": "title",
                        "page": 1,
                    }
                ]
            ),
            now_iso="2026-12-16T00:01:00Z",
        )
        store.upsert_synced_review_record(
            record_id=stable_record_id("run-cmp-1", "file-other:1-2"),
            run_id="run-cmp-1",
            user_id="alice",
            unit_key="file-other:1-2",
            seq=2,
            file_id="file-other",
            file_name="beta_sds.pdf",
            page_from=1,
            page_to=2,
            record_json=json.dumps(other_rec),
            system_status="Ready",
            flagged_checks_json="[]",
            now_iso="2026-12-16T00:01:00Z",
        )
        return tmp, alice, bob

    def test_compare_candidates_mark_conflict_undo_and_ownership(self) -> None:
        _, alice, bob = self._setup()
        rep_id = stable_record_id("run-cmp-1", "file-rep:1-2")
        orig_id = stable_record_id("run-cmp-1", "file-orig:1-2")
        other_id = stable_record_id("run-cmp-1", "file-other:1-2")

        # 1. Candidates flag in review-records
        listed = alice.request("GET", "/api/runs/run-cmp-1/review-records")
        self.assertEqual(listed.status_code, 200)
        by_id = {r["record_id"]: r for r in listed.json()["records"]}
        self.assertTrue(by_id[rep_id]["is_repeat_candidate"])
        self.assertFalse(by_id[orig_id]["is_repeat_candidate"])
        self.assertFalse(by_id[other_id]["is_repeat_candidate"])

        # 2. GET /compare returns current + matched other_record
        cmp_res = alice.request("GET", f"/api/records/{rep_id}/compare")
        self.assertEqual(cmp_res.status_code, 200)
        cmp_data = cmp_res.json()
        self.assertEqual(cmp_data["record"]["record_id"], rep_id)
        self.assertEqual(cmp_data["other_record"]["record_id"], orig_id)

        # 3. Other user's record -> 404 on compare and repeat-decision
        self.assertEqual(bob.request("GET", f"/api/records/{rep_id}/compare").status_code, 404)
        self.assertEqual(
            bob.request("POST", f"/api/records/{rep_id}/repeat-decision", json_body={"decision": "repeat", "version": 1}).status_code,
            404,
        )

        # 4. Mark repeat -> version bumps, repeat_decision stored, event recorded
        v1 = cmp_data["record"]["version"]
        mark_res = alice.request(
            "POST",
            f"/api/records/{rep_id}/repeat-decision",
            json_body={"decision": "repeat", "version": v1},
        )
        self.assertEqual(mark_res.status_code, 200)
        marked = mark_res.json()
        self.assertEqual(marked["repeat_decision"], "repeat")
        self.assertEqual(marked["version"], v1 + 1)
        self.assertEqual(marked["events"][-1]["event_type"], "repeat_decision")
        self.assertEqual(marked["events"][-1]["new_value"], "repeat")

        # 5. Stale version -> 409 Conflict
        conflict = alice.request(
            "POST",
            f"/api/records/{rep_id}/repeat-decision",
            json_body={"decision": "different", "version": v1},
        )
        self.assertEqual(conflict.status_code, 409)

        # 6. Undo restores repeat_decision -> None and records undo event
        undo_res = alice.request(
            "POST",
            f"/api/records/{rep_id}/undo",
            json_body={"version": marked["version"]},
        )
        self.assertEqual(undo_res.status_code, 200)
        undone = undo_res.json()
        self.assertIsNone(undone["repeat_decision"])
        self.assertEqual(undone["events"][-1]["event_type"], "undo")

        # 7. C1: Ordinary non-candidate record is refused on both GET /compare and POST /repeat-decision
        self.assertEqual(alice.request("GET", f"/api/records/{other_id}/compare").status_code, 400)
        refuse_post = alice.request(
            "POST",
            f"/api/records/{other_id}/repeat-decision",
            json_body={"decision": "repeat", "version": 1},
        )
        self.assertEqual(refuse_post.status_code, 400)
        self.assertIn("not a repeat candidate", refuse_post.json()["detail"].lower())

    def test_ambiguous_same_name_multi_sds_and_brackets_near_duplicate(self) -> None:
        _, alice, _ = self._setup()
        store = self._store

        # Two different files with the same file_name ("dup_name.pdf") + copy referencing it
        for fid, seq, checks in [
            ("f-dup-1", 10, []),
            ("f-dup-2", 11, []),
            ("f-dup-3", 12, [{"check": f.REPEAT_REVIEW_CHECK, "reason": "Same content as dup_name.pdf: repeat of an earlier file", "field": "title", "page": 1}]),
        ]:
            store.upsert_synced_review_record(
                record_id=stable_record_id("run-cmp-1", f"{fid}:1-1"),
                run_id="run-cmp-1",
                user_id="alice",
                unit_key=f"{fid}:1-1",
                seq=seq,
                file_id=fid,
                file_name="dup_name.pdf",
                page_from=1,
                page_to=1,
                record_json=json.dumps({"title": {"value": "Dup"}, "case_type": "Repeat" if checks else None}),
                system_status="Needs Review" if checks else "Ready",
                flagged_checks_json=json.dumps(checks),
                now_iso="2026-12-16T00:02:00Z",
            )
        dup_copy_id = stable_record_id("run-cmp-1", "f-dup-3:1-1")
        dup_res = alice.request("GET", f"/api/records/{dup_copy_id}/compare")
        self.assertEqual(dup_res.status_code, 200)
        self.assertIsNone(dup_res.json()["other_record"])
        self.assertIn("multiple", (dup_res.json()["other_file_missing_reason"] or "").lower())

        # Near-duplicate wording with brackets/parentheses in file name
        orig_bracket_id = stable_record_id("run-cmp-1", "f-br-1:1-1")
        copy_bracket_id = stable_record_id("run-cmp-1", "f-br-2:1-1")
        store.upsert_synced_review_record(
            record_id=orig_bracket_id,
            run_id="run-cmp-1",
            user_id="alice",
            unit_key="f-br-1:1-1",
            seq=30,
            file_id="f-br-1",
            file_name="doc (v2) [final].pdf",
            page_from=1,
            page_to=1,
            record_json=json.dumps({"title": {"value": "Bracketed"}}),
            system_status="Ready",
            flagged_checks_json="[]",
            now_iso="2026-12-16T00:02:00Z",
        )
        store.upsert_synced_review_record(
            record_id=copy_bracket_id,
            run_id="run-cmp-1",
            user_id="alice",
            unit_key="f-br-2:1-1",
            seq=31,
            file_id="f-br-2",
            file_name="doc_copy.pdf",
            page_from=1,
            page_to=1,
            record_json=json.dumps({"title": {"value": "Bracketed"}, "case_type": "Repeat"}),
            system_status="Needs Review",
            flagged_checks_json=json.dumps(
                [
                    {
                        "check": f.NEAR_DUPLICATE_CHECK,
                        "reason": "Near-identical text to doc (v2) [final].pdf: probably a repeat of an earlier file",
                        "field": "title",
                        "page": 1,
                    }
                ]
            ),
            now_iso="2026-12-16T00:02:00Z",
        )
        br_res = alice.request("GET", f"/api/records/{copy_bracket_id}/compare")
        self.assertEqual(br_res.status_code, 200)
        self.assertEqual(br_res.json()["other_record"]["record_id"], orig_bracket_id)

    def test_repeat_decision_exported_in_everything_only(self) -> None:
        _, alice, _ = self._setup()
        rep_id = stable_record_id("run-cmp-1", "file-rep:1-2")
        res = alice.request(
            "POST",
            f"/api/records/{rep_id}/repeat-decision",
            json_body={"decision": "repeat", "version": 1},
        )
        self.assertEqual(res.status_code, 200)

        everything_res = alice.request("POST", "/api/runs/run-cmp-1/export", json_body={"mode": "everything", "format": "xlsx"})
        self.assertEqual(everything_res.status_code, 200)
        wb_all = openpyxl.load_workbook(io.BytesIO(everything_res.content))
        ws_all = wb_all["Results"]
        headers_all = [cell.value for cell in ws_all[1]]
        self.assertIn("Repeat decision", headers_all)
        rep_col = headers_all.index("Repeat decision") + 1
        decisions = [ws_all.cell(row=r, column=rep_col).value for r in range(2, ws_all.max_row + 1)]
        self.assertIn("repeat", decisions)

        ready_res = alice.request("POST", "/api/runs/run-cmp-1/export", json_body={"mode": "ready_only", "format": "xlsx"})
        self.assertEqual(ready_res.status_code, 200)
        wb_ready = openpyxl.load_workbook(io.BytesIO(ready_res.content))
        headers_ready = [cell.value for cell in wb_ready["Results"][1]]
        self.assertNotIn("Repeat decision", headers_ready)
