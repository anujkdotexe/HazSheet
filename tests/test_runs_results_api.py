"""Tests for GET /api/runs and GET /api/runs/{run_id}/results."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from app.api import AppSettings, create_app
from app.api.review import sync_run_review_records
from app.api.store import AppStore
from sds_core.extract.check_registry import list_check_metadata
from tests.test_app_api import _AppClient


def _seed_record(
    store: AppStore,
    *,
    run_id: str,
    user_id: str,
    idx: int,
    file_name: str,
    system_status: str = "Ready",
    lifecycle: str = "Not reviewed",
    doc_type: str = "SDS",
    title: str | None = None,
    manufacturer: str = "MadeUp Mfg",
    supplier: str = "MadeUp Sup",
    jurisdiction: str = "United States",
    language: str = "English",
    case_type: str = "standard",
    flagged_checks: list[dict[str, object]] | None = None,
    edited: bool = False,
) -> str:
    rec_id = f"rec-{run_id}-{idx}"
    title_val = title or f"Product {idx}"
    payload = {
        "doc_type": doc_type,
        "title": {"value": title_val},
        "manufacturers": [{"value": manufacturer}],
        "suppliers": [{"value": supplier}],
        "jurisdiction": {"value": jurisdiction},
        "languages": [{"value": language}],
        "case_type": case_type,
    }
    now = f"2026-12-15T10:{idx % 60:02d}:00Z"
    with store._lock, store._conn:
        store._conn.execute(
            """
            INSERT INTO review_records (
                record_id, run_id, user_id, unit_key, seq, file_id, file_name,
                page_from, page_to, original_record_json, current_record_json,
                system_status, lifecycle, version, flagged_checks_json,
                rerun_conflict, updated_by, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                rec_id,
                run_id,
                user_id,
                f"unit-{idx}",
                idx,
                f"file-{idx}",
                file_name,
                1,
                2,
                json.dumps(payload),
                json.dumps(payload),
                system_status,
                lifecycle,
                2 if edited else 1,
                json.dumps(flagged_checks or []),
                user_id,
                now,
            ),
        )
        if edited:
            store._conn.execute(
                """
                INSERT INTO review_events (
                    record_id, run_id, user_id, event_type, field_name,
                    old_value_json, new_value_json, undone, created_at
                ) VALUES (?, ?, ?, 'edit', 'title', '"Old"', '"New"', 0, ?)
                """,
                (rec_id, run_id, user_id, now),
            )
    return rec_id


class TestRunsAndResultsApi(unittest.TestCase):
    def _setup(self) -> tuple[Path, _AppClient, _AppClient, AppStore]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = AppSettings(data_dir=tmp / "app_data", web_dist_dir=tmp / "missing_dist")
        app = create_app(settings)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        store: AppStore = app.state.store
        store.set_password("alice", "AlicePass123!")
        store.set_password("bob", "BobPass123!")
        alice = _AppClient(app)
        bob = _AppClient(app)
        self.assertEqual(
            alice.request("POST", "/api/session", json_body={"user_id": "alice", "password": "AlicePass123!"}).status_code,
            200,
        )
        self.assertEqual(
            bob.request("POST", "/api/session", json_body={"user_id": "bob", "password": "BobPass123!"}).status_code,
            200,
        )
        return tmp, alice, bob, store

    def _create_run(self, store: AppStore, *, run_id: str, user_id: str, status: str = "done", created_at: str) -> None:
        with store._lock, store._conn:
            store._conn.execute(
                """
                INSERT INTO app_runs (
                    run_id, user_id, batch_id, status, message, model_name,
                    prompt_version, context_size, select_pages, has_list, budget_usd,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, '', 'fake-model', 'v1', NULL, 0, 0, 10.0, ?, ?)
                """,
                (run_id, user_id, f"batch-{run_id}", status, created_at, created_at),
            )

    def test_list_runs_newest_first_limit_50_and_owner_scoped(self) -> None:
        _, alice, bob, store = self._setup()
        for i in range(55):
            self._create_run(
                store,
                run_id=f"run-a-{i:02d}",
                user_id="alice",
                created_at=f"2026-12-15T10:{i:02d}:00Z",
            )
        self._create_run(store, run_id="run-bob-1", user_id="bob", created_at="2026-12-15T12:00:00Z")

        resp = alice.request("GET", "/api/runs")
        self.assertEqual(resp.status_code, 200, resp.text)
        runs = resp.json()["runs"]
        self.assertEqual(len(runs), 50)
        self.assertEqual(runs[0]["run_id"], "run-a-54")
        self.assertTrue(all(r["run_id"].startswith("run-a-") for r in runs))
        self.assertIn("status", runs[0])
        self.assertIn("file_count", runs[0])
        self.assertIn("spend_usd", runs[0])
        self.assertIn("budget_usd", runs[0])

        bob_resp = bob.request("GET", "/api/runs")
        self.assertEqual([r["run_id"] for r in bob_resp.json()["runs"]], ["run-bob-1"])

    def test_results_filtering_sorting_paging_validation_and_ownership(self) -> None:
        _, alice, bob, store = self._setup()
        self._create_run(store, run_id="run-1", user_id="alice", created_at="2026-12-15T10:00:00Z")
        sample_check = list_check_metadata()[0]["check"]
        _seed_record(
            store,
            run_id="run-1",
            user_id="alice",
            idx=1,
            file_name="evil\u202Egnp.pdf",
            system_status="Needs Review",
            lifecycle="In review",
            title="Alpha Solvent",
            case_type="scan",
            flagged_checks=[{"check": sample_check, "reason": "Check flagged"}],
            edited=True,
        )
        _seed_record(
            store,
            run_id="run-1",
            user_id="alice",
            idx=2,
            file_name="beta.pdf",
            system_status="Ready",
            lifecycle="Approved",
            title="Beta Acid",
            case_type="standard",
            flagged_checks=[],
            edited=False,
        )

        # Other user's run -> 404
        self.assertEqual(bob.request("GET", "/api/runs/run-1/results").status_code, 404)

        # Full run summary + cleaned filename + edited marker
        r_all = alice.request("GET", "/api/runs/run-1/results?sort=title&order=asc&limit=200&offset=0")
        self.assertEqual(r_all.status_code, 200, r_all.text)
        body = r_all.json()
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["status_counts"]["Ready"], 1)
        self.assertEqual(body["status_counts"]["Needs Review"], 1)
        self.assertEqual(body["lifecycle_counts"]["Approved"], 1)
        self.assertEqual(body["lifecycle_counts"]["In review"], 1)
        self.assertEqual(body["rows"][0]["file_name"], "evilgnp.pdf")
        self.assertIs(body["rows"][0]["edited"], True)
        self.assertEqual(body["rows"][0]["reason_count"], 1)

        # Filter by status, reason, search
        r_filtered = alice.request("GET", f"/api/runs/run-1/results?status=Needs%20Review&reason={sample_check}&search=Alpha")
        self.assertEqual(r_filtered.status_code, 200, r_filtered.text)
        self.assertEqual(r_filtered.json()["total"], 1)
        self.assertEqual(r_filtered.json()["rows"][0]["title"], "Alpha Solvent")
        # Whole-run counts remain over the whole run even when filtered
        self.assertEqual(r_filtered.json()["status_counts"]["Ready"], 1)

        # Unknown sort / filter / hostile SQL values -> 422
        for bad_qs in (
            "sort=nonexistent_col",
            "sort=title;DROP%20TABLE%20review_records;--",
            "order=sideways",
            "status=UnknownStatus",
            "lifecycle=BogusLifecycle",
            "reason=nonexistent_check",
            "limit=201",
            "offset=-1",
        ):
            r_bad = alice.request("GET", f"/api/runs/run-1/results?{bad_qs}")
            self.assertEqual(r_bad.status_code, 422, f"Expected 422 for {bad_qs}, got {r_bad.status_code}: {r_bad.text}")

    def test_results_700_records_fast(self) -> None:
        _, alice, _, store = self._setup()
        self._create_run(store, run_id="run-700", user_id="alice", created_at="2026-12-15T10:00:00Z")
        for i in range(700):
            _seed_record(
                store,
                run_id="run-700",
                user_id="alice",
                idx=i,
                file_name=f"doc_{i:04d}.pdf",
                system_status="Ready" if i % 2 == 0 else "Needs Review",
                lifecycle="Not reviewed",
                title=f"Compound {i:04d}",
            )

        t0 = time.perf_counter()
        resp = alice.request("GET", "/api/runs/run-700/results?sort=file_name&order=asc&limit=200&offset=200")
        elapsed = time.perf_counter() - t0
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["total"], 700)
        self.assertEqual(len(data["rows"]), 200)
        self.assertEqual(data["rows"][0]["file_name"], "doc_0200.pdf")
        self.assertLess(elapsed, 10.0)

    def test_meta_marks_main_columns(self) -> None:
        _, alice, _, _ = self._setup()
        meta = alice.request("GET", "/api/meta").json()
        main_keys = {f["key"] for f in meta["fields"] if f.get("main_column")}
        for expected in ("doc_type", "title", "manufacturers", "suppliers", "jurisdiction", "languages", "case_type"):
            self.assertIn(expected, main_keys)
        # Ensure review_records sync helper still referenced cleanly
        self.assertTrue(callable(sync_run_review_records))

    def test_results_group_by_reason_and_filters_paging(self) -> None:
        _, alice, _, store = self._setup()
        self._create_run(store, run_id="run-grp", user_id="alice", created_at="2026-12-15T10:00:00Z")
        meta = list_check_metadata()
        mandatory_meta, optional_meta = meta[0], meta[1]  # every reason is mandatory now

        _seed_record(
            store,
            run_id="run-grp",
            user_id="alice",
            idx=1,
            file_name="a_mand.pdf",
            system_status="Needs Review",
            title="Alpha Mandatory",
            flagged_checks=[
                {"check": mandatory_meta["check"], "reason": mandatory_meta["label"]},
                {"check": optional_meta["check"], "reason": optional_meta["label"]},
            ],
        )
        _seed_record(
            store,
            run_id="run-grp",
            user_id="alice",
            idx=2,
            file_name="b_opt.pdf",
            system_status="Needs Review",
            title="Beta Optional",
            flagged_checks=[
                {"check": optional_meta["check"], "reason": optional_meta["label"]},
            ],
        )
        _seed_record(
            store,
            run_id="run-grp",
            user_id="alice",
            idx=3,
            file_name="c_none.pdf",
            system_status="Ready",
            title="Gamma Clean",
            flagged_checks=[],
        )

        # Ungrouped default includes primary_reason fields without groups
        r_default = alice.request("GET", "/api/runs/run-grp/results")
        self.assertEqual(r_default.status_code, 200, r_default.text)
        default_data = r_default.json()
        self.assertNotIn("groups", default_data)
        self.assertEqual(default_data["rows"][0]["primary_reason"], mandatory_meta["label"])
        self.assertTrue(default_data["rows"][0]["primary_reason_mandatory"])
        self.assertEqual(default_data["rows"][2]["primary_reason"], "No flagged reasons")
        self.assertFalse(default_data["rows"][2]["primary_reason_mandatory"])

        # Grouped by primary reason
        r_grouped = alice.request("GET", "/api/runs/run-grp/results?group_by=reason&sort=file_name&order=asc")
        self.assertEqual(r_grouped.status_code, 200, r_grouped.text)
        grouped = r_grouped.json()
        self.assertEqual(grouped["total"], 3)
        groups = grouped["groups"]
        self.assertEqual(len(groups), 3)
        # First record only appears under its first (mandatory) reason
        mand_group = next(g for g in groups if g["reason_check"] == mandatory_meta["check"])
        self.assertEqual(mand_group["reason"], mandatory_meta["label"])
        self.assertTrue(mand_group["mandatory"])
        self.assertEqual(mand_group["count"], 1)
        self.assertEqual([r["title"] for r in mand_group["records"]], ["Alpha Mandatory"])

        opt_group = next(g for g in groups if g["reason_check"] == optional_meta["check"])
        self.assertTrue(opt_group["mandatory"])
        self.assertEqual(opt_group["count"], 1)
        self.assertEqual([r["title"] for r in opt_group["records"]], ["Beta Optional"])

        none_group = groups[-1]
        self.assertEqual(none_group["reason"], "No flagged reasons")
        self.assertEqual(none_group["reason_check"], "")
        self.assertFalse(none_group["mandatory"])
        self.assertEqual(none_group["count"], 1)

        # Filters + paging + empty group still work
        r_paged = alice.request("GET", "/api/runs/run-grp/results?group_by=reason&status=Needs%20Review&limit=1&offset=1")
        self.assertEqual(r_paged.status_code, 200, r_paged.text)
        paged = r_paged.json()
        self.assertEqual(paged["total"], 2)
        self.assertEqual(len(paged["rows"]), 1)
        self.assertEqual(sum(g["count"] for g in paged["groups"]), 1)

        r_empty = alice.request("GET", "/api/runs/run-grp/results?group_by=reason&search=NoSuchChemical")
        self.assertEqual(r_empty.status_code, 200, r_empty.text)
        self.assertEqual(r_empty.json()["total"], 0)
        self.assertEqual(r_empty.json()["groups"], [])

        r_bad = alice.request("GET", "/api/runs/run-grp/results?group_by=invalid")
        self.assertEqual(r_bad.status_code, 422)

    def test_review_records_group_by_reason_and_no_bulk_endpoint(self) -> None:
        _, alice, _, store = self._setup()
        self._create_run(store, run_id="run-q", user_id="alice", created_at="2026-12-15T10:00:00Z")
        meta = list_check_metadata()
        mandatory_meta = meta[0]

        _seed_record(
            store,
            run_id="run-q",
            user_id="alice",
            idx=1,
            file_name="q1.pdf",
            system_status="Needs Review",
            flagged_checks=[{"check": mandatory_meta["check"], "reason": mandatory_meta["label"]}],
        )
        _seed_record(
            store,
            run_id="run-q",
            user_id="alice",
            idx=2,
            file_name="q2.pdf",
            system_status="Ready",
            flagged_checks=[],
        )

        r_queue = alice.request("GET", "/api/runs/run-q/review-records?group_by=reason")
        self.assertEqual(r_queue.status_code, 200, r_queue.text)
        data = r_queue.json()
        self.assertEqual(len(data["groups"]), 2)
        self.assertEqual(data["groups"][0]["reason"], mandatory_meta["label"])
        self.assertTrue(data["groups"][0]["mandatory"])
        self.assertEqual(data["groups"][1]["reason"], "No flagged reasons")
        self.assertFalse(data["groups"][1]["mandatory"])

        # Confirm no bulk approval route exists
        for bulk_path in ("/api/runs/run-q/records/bulk", "/api/records/bulk"):
            r_bulk = alice.request("POST", bulk_path, json_body={"lifecycle": "Approved"})
            self.assertIn(r_bulk.status_code, (404, 405))

    def test_results_group_by_reason_spans_pages_without_splitting_other_groups(self) -> None:
        _, alice, _, store = self._setup()
        self._create_run(store, run_id="run-span", user_id="alice", created_at="2026-12-15T10:00:00Z")
        meta = list_check_metadata()
        reason_a = meta[0]
        reason_b = meta[1]

        # Seed interleaved file names so ungrouped order scatters groups across pages.
        _seed_record(
            store,
            run_id="run-span",
            user_id="alice",
            idx=1,
            file_name="01_b.pdf",
            system_status="Needs Review",
            flagged_checks=[{"check": reason_b["check"], "reason": reason_b["label"]}],
        )
        _seed_record(
            store,
            run_id="run-span",
            user_id="alice",
            idx=2,
            file_name="02_none.pdf",
            system_status="Ready",
            flagged_checks=[],
        )
        for i, fname in enumerate(("03_a.pdf", "04_a.pdf", "05_a.pdf", "06_a.pdf", "07_a.pdf"), start=3):
            _seed_record(
                store,
                run_id="run-span",
                user_id="alice",
                idx=i,
                file_name=fname,
                system_status="Needs Review",
                flagged_checks=[{"check": reason_a["check"], "reason": reason_a["label"]}],
            )
        _seed_record(
            store,
            run_id="run-span",
            user_id="alice",
            idx=8,
            file_name="08_b.pdf",
            system_status="Needs Review",
            flagged_checks=[{"check": reason_b["check"], "reason": reason_b["label"]}],
        )
        _seed_record(
            store,
            run_id="run-span",
            user_id="alice",
            idx=9,
            file_name="09_none.pdf",
            system_status="Ready",
            flagged_checks=[],
        )

        # Ungrouped stays interleaved by file_name
        r_ungrouped = alice.request("GET", "/api/runs/run-span/results?sort=file_name&order=asc&limit=3&offset=0")
        self.assertEqual(r_ungrouped.status_code, 200, r_ungrouped.text)
        self.assertEqual([r["file_name"] for r in r_ungrouped.json()["rows"]], ["01_b.pdf", "02_none.pdf", "03_a.pdf"])
        self.assertNotIn("groups", r_ungrouped.json())

        # Grouped page 1 (offset=0, limit=3): all 3 rows are group A (total count 5)
        p1 = alice.request("GET", "/api/runs/run-span/results?group_by=reason&sort=file_name&order=asc&limit=3&offset=0").json()
        self.assertEqual(p1["total"], 9)
        self.assertEqual(len(p1["groups"]), 1)
        g1 = p1["groups"][0]
        self.assertEqual(g1["reason_check"], reason_a["check"])
        self.assertEqual(g1["count"], 5)
        self.assertFalse(g1["continues_from_previous"])
        self.assertTrue(g1["continues_on_next"])
        self.assertEqual([r["file_name"] for r in g1["records"]], ["03_a.pdf", "04_a.pdf", "05_a.pdf"])

        # Grouped page 2 (offset=3, limit=3): remaining 2 of group A + first 1 of group B
        p2 = alice.request("GET", "/api/runs/run-span/results?group_by=reason&sort=file_name&order=asc&limit=3&offset=3").json()
        self.assertEqual(len(p2["groups"]), 2)
        g2_a, g2_b = p2["groups"]
        self.assertEqual(g2_a["reason_check"], reason_a["check"])
        self.assertEqual(g2_a["count"], 5)
        self.assertTrue(g2_a["continues_from_previous"])
        self.assertFalse(g2_a["continues_on_next"])
        self.assertEqual([r["file_name"] for r in g2_a["records"]], ["06_a.pdf", "07_a.pdf"])

        self.assertEqual(g2_b["reason_check"], reason_b["check"])
        self.assertEqual(g2_b["count"], 2)
        self.assertFalse(g2_b["continues_from_previous"])
        self.assertTrue(g2_b["continues_on_next"])
        self.assertEqual([r["file_name"] for r in g2_b["records"]], ["01_b.pdf"])

        # Grouped page 3 (offset=6, limit=3): remaining 1 of group B + all 2 of No flagged reasons
        p3 = alice.request("GET", "/api/runs/run-span/results?group_by=reason&sort=file_name&order=asc&limit=3&offset=6").json()
        self.assertEqual(len(p3["groups"]), 2)
        g3_b, g3_none = p3["groups"]
        self.assertEqual(g3_b["reason_check"], reason_b["check"])
        self.assertEqual(g3_b["count"], 2)
        self.assertTrue(g3_b["continues_from_previous"])
        self.assertFalse(g3_b["continues_on_next"])
        self.assertEqual([r["file_name"] for r in g3_b["records"]], ["08_b.pdf"])

        self.assertEqual(g3_none["reason"], "No flagged reasons")
        self.assertEqual(g3_none["count"], 2)
        self.assertFalse(g3_none["continues_from_previous"])
        self.assertFalse(g3_none["continues_on_next"])
        self.assertEqual([r["file_name"] for r in g3_none["records"]], ["02_none.pdf", "09_none.pdf"])

        # Filter narrows whole-filtered group totals
        p_filt = alice.request("GET", "/api/runs/run-span/results?group_by=reason&status=Needs%20Review&limit=3&offset=0").json()
        self.assertEqual(p_filt["total"], 7)
        self.assertEqual(p_filt["groups"][0]["count"], 5)
        self.assertTrue(p_filt["groups"][0]["continues_on_next"])

        # Empty filtered result
        p_empty = alice.request("GET", "/api/runs/run-span/results?group_by=reason&search=MissingThing").json()
        self.assertEqual(p_empty["total"], 0)
        self.assertEqual(p_empty["groups"], [])

        # review-records?group_by=reason keeps reason list order and No flagged reasons last
        q_resp = alice.request("GET", "/api/runs/run-span/review-records?group_by=reason").json()
        self.assertEqual([g["reason_check"] for g in q_resp["groups"]], [reason_a["check"], reason_b["check"], ""])
        self.assertFalse(q_resp["groups"][0]["continues_from_previous"])
        self.assertFalse(q_resp["groups"][0]["continues_on_next"])

    def test_case_type_on_review_records_results_filter_and_meta(self) -> None:
        _, alice, _, store = self._setup()
        self._create_run(store, run_id="run-ct", user_id="alice", created_at="2026-12-15T10:00:00Z")
        _seed_record(store, run_id="run-ct", user_id="alice", idx=1, file_name="ct1.pdf", case_type="Repeat")
        _seed_record(store, run_id="run-ct", user_id="alice", idx=2, file_name="ct2.pdf", case_type="Possible repeat")
        _seed_record(store, run_id="run-ct", user_id="alice", idx=3, file_name="ct3.pdf", case_type="")

        meta_resp = alice.request("GET", "/api/meta").json()
        self.assertEqual(meta_resp["case_types"], ["Repeat", "Possible repeat"])

        q_resp = alice.request("GET", "/api/runs/run-ct/review-records").json()
        self.assertEqual([r["case_type"] for r in q_resp["records"]], ["Repeat", "Possible repeat", ""])

        res_rep = alice.request("GET", "/api/runs/run-ct/results?case_type=Repeat&group_by=reason").json()
        self.assertEqual(res_rep["total"], 1)
        self.assertEqual(res_rep["rows"][0]["case_type"], "Repeat")

    def test_backup_key_used_surfaced_on_run_and_results(self) -> None:
        tmp, alice, _, store = self._setup()
        run_dir = tmp / "app_data" / "runs" / "run-bk"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "run_summary.json").write_text(
            json.dumps({"backup_key_used": {"reason": "http_401", "calls_after_switch": 3}}),
            encoding="utf-8",
        )
        self._create_run(store, run_id="run-bk", user_id="alice", created_at="2026-12-15T10:00:00Z")
        _seed_record(store, run_id="run-bk", user_id="alice", idx=1, file_name="bk1.pdf")

        run_resp = alice.request("GET", "/api/runs/run-bk").json()
        self.assertEqual(run_resp["backup_key_used"], {"reason": "http_401", "calls_after_switch": 3})

        res_resp = alice.request("GET", "/api/runs/run-bk/results").json()
        self.assertEqual(res_resp["backup_key_used"], {"reason": "http_401", "calls_after_switch": 3})

        # Absent run_summary.json returns None
        self._create_run(store, run_id="run-nobk", user_id="alice", created_at="2026-12-15T10:05:00Z")
        self.assertIsNone(alice.request("GET", "/api/runs/run-nobk").json()["backup_key_used"])
        self.assertIsNone(alice.request("GET", "/api/runs/run-nobk/results").json()["backup_key_used"])

    def test_reason_count_skips_cleared_checks_in_results_and_search(self) -> None:
        _, alice, _, store = self._setup()
        self._create_run(store, run_id="run-rc", user_id="alice", created_at="2026-12-15T10:00:00Z")
        _seed_record(
            store,
            run_id="run-rc",
            user_id="alice",
            idx=1,
            file_name="rc.pdf",
            system_status="Needs Review",
            flagged_checks=[
                {"check": "model_doubt", "reason": "Cleared doubt", "cleared": True},
                {"check": "jurisdiction_presence_check", "reason": "Jurisdiction is missing", "cleared": False},
            ],
        )

        res_rows = alice.request("GET", "/api/runs/run-rc/results").json()["rows"]
        self.assertEqual(len(res_rows), 1)
        self.assertEqual(res_rows[0]["reason_count"], 1)

        search_rows = alice.request("GET", "/api/search?q=rc.pdf").json()["rows"]
        self.assertEqual(len(search_rows), 1)
        self.assertEqual(search_rows[0]["reason_count"], 1)

    def test_search_records_sql_prefilter_parity_with_special_chars(self) -> None:
        from app.api.home_search import search_records

        _, _, _, store = self._setup()
        self._create_run(store, run_id="run-par1", user_id="alice", created_at="2026-12-15T10:00:00Z")
        self._create_run(store, run_id="run-par2", user_id="alice", created_at="2026-12-15T10:05:00Z")

        _seed_record(
            store,
            user_id="alice",
            run_id="run-par1",
            idx=1,
            file_name="100%_pure_a.pdf",
            system_status="Ready",
            lifecycle="Approved",
            title='Solvent "Alpha" 100%',
            manufacturer="Acme_Corp",
            supplier="Supply_One",
        )
        _seed_record(
            store,
            user_id="alice",
            run_id="run-par1",
            idx=2,
            file_name="plain_b.pdf",
            system_status="Needs Review",
            lifecycle="In Review",
            title="Plain Beta",
            manufacturer="Beta Co",
            supplier="Beta Sup",
        )
        _seed_record(
            store,
            user_id="alice",
            run_id="run-par2",
            idx=1,
            file_name="100X_pure_c.pdf",
            system_status="Ready",
            lifecycle="Approved",
            title="Solvent Gamma",
            manufacturer="Gamma Co",
            supplier="Gamma Sup",
        )

        def _legacy_search(q: str | None, *, status_f: str | None = None, life_f: str | None = None, run_f: str | None = None) -> list[str]:
            rows = store.list_user_review_records_with_runs("alice")
            out = []
            needle = (q or "").strip().lower()
            for r in rows:
                if status_f is not None and r["system_status"] != status_f:
                    continue
                if life_f is not None and r["lifecycle"] != life_f:
                    continue
                if run_f is not None and r["run_id"] != run_f:
                    continue
                cur = r["current_record"]
                title = cur.get("title", {}).get("value", "") if isinstance(cur.get("title"), dict) else ""
                mfr = cur.get("manufacturers", [{}])[0].get("value", "") if cur.get("manufacturers") else ""
                sup = cur.get("suppliers", [{}])[0].get("value", "") if cur.get("suppliers") else ""
                hay = " ".join((r["file_name"], r.get("doc_type", "") or cur.get("doc_type", ""), title, mfr, sup, r["run_id"])).lower()
                if needle and needle not in hay:
                    continue
                out.append((str(r["updated_at"]).lower(), r["record_id"]))
            out.sort(key=lambda t: t[0], reverse=True)
            return [t[1] for t in out]

        # Verify SQL pre-filter parameters are accepted by store and used by search_records.
        filtered = store.list_user_review_records_with_runs(
            "alice", status_filter="Ready", lifecycle_filter="Approved", run_id="run-par1", like_tokens=("100%",)
        )
        self.assertEqual([r["file_name"] for r in filtered], ["100%_pure_a.pdf"])

        for q, st, lf, rn in (
            ("100%", None, None, None),
            ("acme_corp", None, None, None),
            ('"alpha"', None, None, None),
            ("100%", "Ready", "Approved", "run-par1"),
            ("plain_b.pdf sds", "Needs Review", None, None),
            (None, "Ready", None, None),
        ):
            res = search_records(
                store, user_id="alice", q=q, status_filter=st, lifecycle_filter=lf, run_id=rn
            )
            self.assertEqual([r["record_id"] for r in res["rows"]], _legacy_search(q, status_f=st, life_f=lf, run_f=rn))

    def test_get_record_positions_merges_component_positions_for_kit_record(self) -> None:
        from reportlab.lib.pagesizes import letter
        from reportlab.pdfgen import canvas

        from app.api.files import get_record_positions
        from sds_core.extract import fields as f
        from sds_core.read.positions import locate_record_positions
        from sds_core.runtime.store.state import StateStore

        tmp, _, _, store = self._setup()
        data_dir = tmp / "app_data"
        self._create_run(store, run_id="run-kitpos", user_id="alice", created_at="2026-12-15T10:00:00Z")
        run_dir = data_dir / "runs" / "run-kitpos"
        run_dir.mkdir(parents=True, exist_ok=True)

        pdf_path = tmp / "kit.pdf"
        c = canvas.Canvas(str(pdf_path), pagesize=letter)
        c.drawString(72, 700, "SAFETY DATA SHEET")
        c.drawString(72, 680, "Product name: Part A: Kit AB")
        c.drawString(72, 660, "Manufacturer: Beta Labs")
        c.drawString(72, 640, "Manufacturer: Acme Corp")
        c.drawString(72, 620, "Revision date: 2024-01-01")
        c.drawString(72, 600, "Version: 3.0")
        c.showPage()
        c.drawString(72, 700, "SAFETY DATA SHEET")
        c.drawString(72, 680, "Product name: Part B: Kit AB")
        c.drawString(72, 660, "Manufacturer: Acme Corp")
        c.drawString(72, 640, "Manufacturer: Beta Labs")
        c.drawString(72, 620, "Revision date: 2025-02-01")
        c.drawString(72, 600, "Version: 3.0")
        c.showPage()
        c.save()

        rec_a = f.SdsRecord(
            file_name="kit.pdf",
            page_from=1,
            page_to=1,
            kit_role="Component",
            kit_id="KIT-hashkit",
            title=f.Value(value="Part A: Kit AB", page=1, quote="Product name: Part A: Kit AB"),
            manufacturers=[
                f.Value(value="Beta Labs", page=1, quote="Manufacturer: Beta Labs"),
                f.Value(value="Acme Corp", page=1, quote="Manufacturer: Acme Corp"),
            ],
            revision_date=f.Value(value="01/01/2024", as_written="2024-01-01", page=1, quote="Revision date: 2024-01-01"),
            version_number=f.Value(value="3.0", page=1, quote="Version: 3.0"),
        )
        rec_b = f.SdsRecord(
            file_name="kit.pdf",
            page_from=2,
            page_to=2,
            kit_role="Component",
            kit_id="KIT-hashkit",
            title=f.Value(value="Part B: Kit AB", page=2, quote="Product name: Part B: Kit AB"),
            manufacturers=[
                f.Value(value="Acme Corp", page=2, quote="Manufacturer: Acme Corp"),
                f.Value(value="Beta Labs", page=2, quote="Manufacturer: Beta Labs"),
            ],
            revision_date=f.Value(value="02/01/2025", as_written="2025-02-01", page=2, quote="Revision date: 2025-02-01"),
            version_number=f.Value(value="3.0", page=2, quote="Version: 3.0"),
        )
        pos_a = locate_record_positions(pdf_path, rec_a)
        pos_b = locate_record_positions(pdf_path, rec_b)

        with StateStore(run_dir / "state.sqlite") as st:
            st.save_positions("run-kitpos", "hashkit:p1-1", pos_a)
            st.save_positions("run-kitpos", "hashkit:p2-2", pos_b)

        comp_a = rec_a.to_dict()
        comp_b = rec_b.to_dict()
        kit_rec = {
            "kit_role": "Kit",
            "kit_id": "KIT-hashkit",
            "title": {"value": "Kit AB"},
            "revision_date": {"value": "02/01/2025"},
            "manufacturers": [{"value": "Acme Corp"}, {"value": "Beta Labs"}],
            "numbers": [],
            "version_number": {"value": "3.0"},
        }
        with store._lock, store._conn:
            for rec_id, unit_key, seq, p_from, p_to, payload in (
                ("rec-comp-a", "hashkit:1-1", 1, 1, 1, comp_a),
                ("rec-comp-b", "hashkit:2-2", 2, 2, 2, comp_b),
                ("rec-kit-sum", "hashkit:1-2", 3, 1, 2, kit_rec),
            ):
                store._conn.execute(
                    """
                    INSERT INTO review_records (
                        record_id, run_id, user_id, unit_key, seq, file_id, file_name,
                        page_from, page_to, original_record_json, current_record_json,
                        system_status, lifecycle, version, flagged_checks_json,
                        rerun_conflict, updated_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        rec_id,
                        "run-kitpos",
                        "alice",
                        unit_key,
                        seq,
                        "f-kit",
                        "kit.pdf",
                        p_from,
                        p_to,
                        json.dumps(payload),
                        json.dumps(payload),
                        "Needs Review",
                        "Not reviewed",
                        1,
                        "[]",
                        "alice",
                        "2026-12-15T10:00:00Z",
                    ),
                )
        res = get_record_positions(store, data_dir=data_dir, record_id="rec-kit-sum", user_id="alice")
        got = [(p["field"], p["page"]) for p in res["positions"]]
        self.assertNotIn(("title", 1), got)
        self.assertNotIn(("title", 2), got)
        self.assertNotIn(("revision_date", 1), got)
        self.assertEqual(
            got,
            [
                ("manufacturers[1]", 1),
                ("manufacturers[0]", 1),
                ("version_number", 1),
                ("manufacturers[0]", 2),
                ("manufacturers[1]", 2),
                ("revision_date", 2),
                ("version_number", 2),
            ],
        )
