"""Tests for AppStore transaction rollback and concurrency safety."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from app.api.store import AppStore


class TestAppStoreTransactions(unittest.TestCase):
    """Verify multi-statement writes roll back cleanly on failure and handle CAS races."""

    def _seed_run_and_record(self, store: AppStore, *, user_id: str = "u1") -> tuple[str, str]:
        store.set_password(user_id, "pass-word-1")
        batch = store.create_batch(user_id)
        store.add_batch_files(
            batch["batch_id"],
            user_id,
            [
                {
                    "file_id": "f1",
                    "name": "sample.pdf",
                    "size_bytes": 123,
                    "sha256": "abc123",
                }
            ],
        )
        run_id = "run-1"
        store.try_create_run(
            run_id=run_id,
            user_id=user_id,
            batch_id=batch["batch_id"],
            model_name="fake-local",
            prompt_version="v1",
            context_size=8192,
            has_list=False,
            files=[
                {
                    "file_id": "f1",
                    "name": "sample.pdf",
                    "rel_input_path": "sample.pdf",
                    "sha256": "abc123",
                }
            ],
        )
        store.update_run_status(run_id, "completed")
        record_id = "rec-1"
        store.upsert_synced_review_record(
            record_id=record_id,
            run_id=run_id,
            user_id=user_id,
            unit_key="u1:f1:1:1",
            seq=0,
            file_id="f1",
            file_name="sample.pdf",
            page_from=1,
            page_to=1,
            record_json=json.dumps({"Product Title": "Sample Cleaner"}),
            system_status="Needs Review",
            flagged_checks_json="[]",
            now_iso="2026-01-01T00:00:00+00:00",
        )
        return run_id, record_id

    def test_update_review_record_cas_rolls_back_when_second_statement_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td, AppStore(Path(td) / "app.db") as store:
            _, record_id = self._seed_run_and_record(store)

            with self.assertRaises(sqlite3.IntegrityError):
                store.update_review_record_cas(
                    record_id=record_id,
                    user_id="u1",
                    expected_version=1,
                    current_record_json=json.dumps({"Product Title": "Edited Name"}),
                    lifecycle="Approved",
                    flagged_checks_json="[]",
                    last_note="should roll back",
                    now_iso="2026-01-01T00:01:00+00:00",
                    event_type=cast(Any, None),  # violates NOT NULL on review_events.event_type
                )

            self.assertFalse(store._conn.in_transaction)
            # Another write on the same connection must not commit partial CAS state.
            store.set_user_preferences("u1", text_size="large", theme="light", high_contrast=False)

            rec = store.get_review_record(record_id, "u1")
            assert rec is not None
            self.assertEqual(rec["version"], 1)
            self.assertEqual(rec["lifecycle"], "Not reviewed")
            self.assertEqual(json.loads(rec["current_record_json"])["Product Title"], "Sample Cleaner")
            self.assertEqual(store.list_review_events(record_id, "u1"), [])

    def test_upsert_synced_review_record_rolls_back_when_second_statement_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td, AppStore(Path(td) / "app.db") as store:
            run_id, record_id = self._seed_run_and_record(store)
            # Create human work so the next upsert takes the rerun_conflict + event path.
            updated = store.update_review_record_cas(
                record_id=record_id,
                user_id="u1",
                expected_version=1,
                current_record_json=json.dumps({"Product Title": "Human Title"}),
                lifecycle="In review",
                flagged_checks_json="[]",
                last_note="human edit",
                now_iso="2026-01-01T00:01:00+00:00",
                event_type="edit",
                field_name="Product Title",
                old_value_json=json.dumps("Sample Cleaner"),
                new_value_json=json.dumps("Human Title"),
            )
            assert updated is not None

            store._conn.execute(
                """
                CREATE TRIGGER fail_review_event_insert
                BEFORE INSERT ON review_events
                BEGIN
                    SELECT RAISE(ABORT, 'injected_event_insert_failure');
                END;
                """
            )
            store._conn.commit()

            with self.assertRaises(sqlite3.DatabaseError):
                store.upsert_synced_review_record(
                    record_id=record_id,
                    run_id=run_id,
                    user_id="u1",
                    unit_key="u1:f1:1:1",
                    seq=0,
                    file_id="f1",
                    file_name="sample.pdf",
                    page_from=1,
                    page_to=1,
                    record_json=json.dumps({"Product Title": "New Model Title"}),
                    system_status="Needs Review",
                    flagged_checks_json="[]",
                    now_iso="2026-01-01T00:02:00+00:00",
                )

            self.assertFalse(store._conn.in_transaction)
            store._conn.execute("DROP TRIGGER fail_review_event_insert")
            store._conn.commit()

            rec = store.get_review_record(record_id, "u1")
            assert rec is not None
            self.assertFalse(rec["rerun_conflict"])
            self.assertIsNone(rec["rerun_record_json"])

    def test_delete_run_rolls_back_when_later_statement_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td, AppStore(Path(td) / "app.db") as store:
            run_id, record_id = self._seed_run_and_record(store)

            store._conn.execute(
                """
                CREATE TRIGGER fail_app_runs_delete
                BEFORE DELETE ON app_runs
                BEGIN
                    SELECT RAISE(ABORT, 'injected_run_delete_failure');
                END;
                """
            )
            store._conn.commit()

            with self.assertRaises(sqlite3.DatabaseError):
                store.delete_run(run_id, "u1")

            self.assertFalse(store._conn.in_transaction)
            store._conn.execute("DROP TRIGGER fail_app_runs_delete")
            store._conn.commit()

            self.assertIsNotNone(store.get_run(run_id, "u1"))
            self.assertIsNotNone(store.get_review_record(record_id, "u1"))
            # Connection remains usable afterwards.
            deleted = store.delete_run(run_id, "u1")
            self.assertEqual(deleted, {"run_id": run_id, "deleted": True, "batch_deleted": True})

    def test_set_password_rolls_back_when_session_revoke_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td, AppStore(Path(td) / "app.db") as store:
            store.set_password("u1", "old-pass-1")
            token = store.create_session("u1", idle_minutes=30)

            store._conn.execute(
                """
                CREATE TRIGGER fail_sessions_delete
                BEFORE DELETE ON sessions
                BEGIN
                    SELECT RAISE(ABORT, 'injected_session_delete_failure');
                END;
                """
            )
            store._conn.commit()

            with self.assertRaises(sqlite3.DatabaseError):
                store.set_password("u1", "new-pass-2")

            self.assertFalse(store._conn.in_transaction)
            store._conn.execute("DROP TRIGGER fail_sessions_delete")
            store._conn.commit()

            # Next write must not commit the failed password change.
            store.set_user_preferences("u1", text_size="small", theme="light", high_contrast=False)
            self.assertTrue(store.verify_user_password("u1", "old-pass-1"))
            self.assertFalse(store.verify_user_password("u1", "new-pass-2"))
            self.assertEqual(store.peek_session_user(token), "u1")

    def test_concurrent_cas_updates_exactly_one_wins(self) -> None:
        with tempfile.TemporaryDirectory() as td, AppStore(Path(td) / "app.db") as store:
            _, record_id = self._seed_run_and_record(store)
            barrier = threading.Barrier(2)
            results: list[dict[str, Any] | None] = []
            errors: list[Exception] = []
            lock = threading.Lock()

            def _worker(new_title: str) -> None:
                try:
                    barrier.wait(timeout=5.0)
                    res = store.update_review_record_cas(
                        record_id=record_id,
                        user_id="u1",
                        expected_version=1,
                        current_record_json=json.dumps({"Product Title": new_title}),
                        lifecycle="In review",
                        flagged_checks_json="[]",
                        last_note=new_title,
                        now_iso="2026-01-01T00:03:00+00:00",
                        event_type="edit",
                        field_name="Product Title",
                        old_value_json=json.dumps("Sample Cleaner"),
                        new_value_json=json.dumps(new_title),
                    )
                    with lock:
                        results.append(res)
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        errors.append(exc)

            t1 = threading.Thread(target=_worker, args=("Title A",))
            t2 = threading.Thread(target=_worker, args=("Title B",))
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

            self.assertEqual(errors, [])
            winners = [r for r in results if r is not None]
            losers = [r for r in results if r is None]
            self.assertEqual(len(winners), 1)
            self.assertEqual(len(losers), 1)
            self.assertEqual(winners[0]["version"], 2)
            self.assertEqual(len(store.list_review_events(record_id, "u1")), 1)


class TestAppStoreSecurityAndSchema(unittest.TestCase):
    def test_runs_take_turns_in_the_order_they_arrived(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, AppStore(Path(tmp) / "app.sqlite") as store:
            def _create(run_id: str) -> str:
                batch = store.create_batch("u1")
                return store.try_create_run(
                    run_id=run_id, user_id="u1", batch_id=batch["batch_id"], model_name="m", prompt_version="v",
                    context_size=None, has_list=False, files=[],
                )["message"]

            self.assertEqual([bool(_create(run_id)) for run_id in ("a", "b", "c")], [False, True, True])
            self.assertFalse(store.claim_turn("b"))  # "a" is still reading
            store.update_run_status("a", "finished")
            self.assertFalse(store.claim_turn("c"))  # "b" has waited longer
            self.assertTrue(store.claim_turn("b"))
            self.assertTrue(store.is_waiting("c"))
            store.wait_for_turn("b", Path(tmp) / "STOP")  # it has its turn: returns at once
            (Path(tmp) / "STOP").write_text("stop", encoding="utf-8")
            store.wait_for_turn("c", Path(tmp) / "STOP")  # asked to stop while waiting: leaves the queue
            self.assertFalse(store.is_waiting("c"))

    def test_lockout_cannot_be_extended_and_is_scoped_by_key(self) -> None:
        now_box = [1000.0]
        with tempfile.TemporaryDirectory() as tmp, AppStore(Path(tmp) / "app.sqlite", clock=lambda: now_box[0]) as store:
            store.set_password("owner", "CorrectPass123!")
            for _ in range(3):
                out, _ = store.authenticate_and_create_session(
                    "owner", "wrong", limit=3, wait_seconds=60, idle_minutes=30, key="signin:10.0.0.1"
                )
            self.assertEqual(out, "invalid")
            self.assertTrue(store.is_locked_out("signin:10.0.0.1"))
            # Another client key is not locked out by the first client's typos.
            ok_out, tok = store.authenticate_and_create_session(
                "owner", "CorrectPass123!", limit=3, wait_seconds=60, idle_minutes=30, key="signin:10.0.0.2"
            )
            self.assertEqual(ok_out, "ok")
            self.assertIsNotNone(tok)
            # Calling record_failure while already locked must not extend locked_until.
            now_box[0] = 1030.0
            store.record_failure(limit=3, wait_seconds=60, key="signin:10.0.0.1")
            now_box[0] = 1061.0
            self.assertFalse(store.is_locked_out("signin:10.0.0.1"))

    def test_scrypt_verify_does_not_hold_store_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, AppStore(Path(tmp) / "app.sqlite") as store:
            store.set_password("owner", "CorrectPass123!")
            entered = threading.Event()
            release = threading.Event()

            def _slow_hash(password: str, salt: bytes, *, n: int = 16384, r: int = 8, p: int = 1) -> str:
                entered.set()
                release.wait(timeout=2.0)
                return "00" * 32

            result: list[str] = []

            def _signin_worker() -> None:
                outcome, _ = store.authenticate_and_create_session(
                    "owner", "wrong", limit=5, wait_seconds=60, idle_minutes=30
                )
                result.append(outcome)

            with patch("sds_core.runtime.store.app_store._hash_password", side_effect=_slow_hash):
                th = threading.Thread(target=_signin_worker)
                th.start()
                self.assertTrue(entered.wait(timeout=2.0))
                t0 = time.monotonic()
                has_user = store.has_any_user()
                elapsed = time.monotonic() - t0
                release.set()
                th.join(timeout=2.0)
            self.assertTrue(has_user)
            self.assertEqual(result, ["invalid"])
            self.assertLess(elapsed, 0.2)

    def test_expired_sessions_purged_on_signin_and_startup(self) -> None:
        now_box = [1000.0]
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "app.sqlite"
            with AppStore(db_path, clock=lambda: now_box[0]) as store:
                store.create_session("u1", idle_minutes=1)
                store.create_session("u1", idle_minutes=1)
                now_box[0] = 1200.0
                # Creating a new session purges expired ones.
                store.create_session("u1", idle_minutes=10)
                with store._lock:
                    count = store._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                self.assertEqual(count, 1)
                # Advance past the remaining session and reopen store -> purged on startup.
                now_box[0] = 2000.0
            with AppStore(db_path, clock=lambda: now_box[0]) as store2:
                with store2._lock:
                    count2 = store2._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                self.assertEqual(count2, 0)

    def test_schema_version_fresh_legacy_and_newer_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fresh_db = Path(tmp) / "fresh.sqlite"
            with AppStore(fresh_db) as store:
                ver = store._conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(ver, 1)

            # Simulate legacy v0 DB (user_version=0 with existing user).
            legacy_db = Path(tmp) / "legacy.sqlite"
            with AppStore(legacy_db) as store:
                store.set_password("legacy_user", "LegacyPass123!")
                store._conn.execute("PRAGMA user_version = 0")
                store._conn.commit()
            with AppStore(legacy_db) as store2:
                ver2 = store2._conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(ver2, 1)
                self.assertTrue(store2.verify_user_password("legacy_user", "LegacyPass123!"))

            # Newer version must be refused clearly.
            newer_db = Path(tmp) / "newer.sqlite"
            with AppStore(newer_db) as store:
                store._conn.execute("PRAGMA user_version = 99")
                store._conn.commit()
            with self.assertRaises(RuntimeError) as ctx:
                AppStore(newer_db)
            self.assertIn("99", str(ctx.exception))
