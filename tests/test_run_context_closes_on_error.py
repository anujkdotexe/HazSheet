"""Made-up cases that failed before each fix.

Review reasons only: nothing here may change a value, clear a mandatory reason or raise a status to Ready.
"""

from __future__ import annotations

import gc
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from sds_core.runtime.run import context as run_context
from sds_core.runtime.run.context import build_run_context
from sds_core.runtime.store.state import StateStore
from tests.agent_replies import AgentModel

TODAY = date(2026, 12, 4)
_MULTI = "Several product numbers in one value"


def _build(root: Path) -> object:
    return build_run_context(
        [],
        AgentModel(replies=[]),
        db_path=None,
        trace_path=None,
        run_dir=root / "run",
        run_id="r136",
        today=TODAY,
        finder_result=None,
        early_stop_limit=3,
        wait_progress_seconds=0.0,
        raise_if_none_runnable=False,
        progress_stream=None,






        a2a_task_id=None,
        a2a_request_id=None,
    )


class _Boom(RuntimeError):
    pass


class TestRunContextClosesOnError(unittest.TestCase):
    """Item 1: a failure after the state store is opened must not leave the sqlite file open."""

    def _assert_released(self, root: Path) -> None:
        db = root / "run" / "state.sqlite"
        self.assertTrue(db.is_file())
        for suffix in ("-wal", "-shm", ""):
            Path(str(db) + suffix).unlink(missing_ok=True)  # fails on Windows while a handle is open
        self.assertFalse(db.exists())
        StateStore(db).close()  # reopens cleanly

    def _fail_at(self, name: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            opened: list[StateStore] = []
            real_init = StateStore.__init__

            def _spy(self_: StateStore, *a: object, **kw: object) -> None:
                real_init(self_, *a, **kw)
                opened.append(self_)

            with (
                mock.patch.object(StateStore, "__init__", _spy),
                mock.patch.object(run_context, name, side_effect=_Boom("late failure")),
                self.assertRaises(_Boom) as caught,
            ):
                _build(root)
            self.assertEqual(str(caught.exception), "late failure")  # the original error, unchanged
            self.assertEqual(len(opened), 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                opened[0]._conn.execute("SELECT 1")  # connection closed
            gc.collect()
            self._assert_released(root)

    def test_failure_computing_the_settings_hash(self) -> None:
        self._fail_at("compute_agent_settings_hash")

    def test_failure_building_the_session_snapshot(self) -> None:
        self._fail_at("_session_snapshot")

    def test_failure_creating_the_context(self) -> None:
        self._fail_at("RunContext")

    def test_failure_starting_the_session(self) -> None:
        self._fail_at("_start_session")

    def test_failure_inside_the_store_setup_releases_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "s.sqlite"
            with mock.patch.object(StateStore, "_ensure_columns", side_effect=_Boom("setup")), self.assertRaises(_Boom):
                StateStore(db)
            gc.collect()
            for suffix in ("-wal", "-shm", ""):
                Path(str(db) + suffix).unlink(missing_ok=True)
            self.assertFalse(db.exists())

    def test_success_keeps_the_store_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _build(Path(tmp))
            ctx.state._conn.execute("SELECT 1")
            ctx.state.close()


def _origin(reason: str, check: str, field: str, *, mandatory: bool = False) -> dict[str, object]:
    item: dict[str, object] = {"reason": reason, "check": check, "field": field, "page": 1}
    if mandatory:
        item["mandatory"] = True
    return item






if __name__ == "__main__":
    unittest.main()
