"""Runs take turns: one reads files at a time, the others wait in the order they arrived.

A waiting run has the status "running", so everything that protects a running run (delete, account removal,
restart) protects it too. Its row in run_queue says it has not had its turn. The queue is in the database, so the
app and the A2A server, which are separate programs, share it.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

QUEUED_MESSAGE = "Waiting for the run ahead of it to finish. It starts by itself."
_POLL_SECONDS = 0.2

CREATE_RUN_QUEUE_SQL = "CREATE TABLE IF NOT EXISTS run_queue (run_id TEXT PRIMARY KEY, queued_at TEXT NOT NULL)"


class RunQueueMixin:
    """Queue methods of AppStore (uses its connection, lock and write transaction)."""

    def _join_queue(self, run_id: str) -> str:
        """Inside a write transaction, before run_id is marked running: queue it if another run is running.

        Returns the message the run starts with.
        """
        self._conn.execute("DELETE FROM run_queue WHERE run_id = ?", (run_id,))
        busy = self._conn.execute(
            "SELECT 1 FROM app_runs WHERE status = 'running' AND run_id != ? LIMIT 1", (run_id,)
        ).fetchone()
        if busy is None:
            return ""
        self._conn.execute(
            "INSERT INTO run_queue (run_id, queued_at) VALUES (?, ?)", (run_id, datetime.now(UTC).isoformat())
        )
        return QUEUED_MESSAGE

    def is_waiting(self, run_id: str) -> bool:
        """True while the run is running in name only: it has not had its turn."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM run_queue q JOIN app_runs r ON r.run_id = q.run_id "
                "WHERE q.run_id = ? AND r.status = 'running'",
                (run_id,),
            ).fetchone()
            return row is not None

    def claim_turn(self, run_id: str) -> bool:
        """Take the turn if no run is reading files and this one has waited longest (one atomic statement)."""
        with self._write_txn():
            taken = self._conn.execute(
                """
                DELETE FROM run_queue
                WHERE run_id = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM app_runs r WHERE r.status = 'running'
                      AND r.run_id NOT IN (SELECT run_id FROM run_queue))
                  AND run_id = (
                      SELECT q.run_id FROM run_queue q JOIN app_runs r ON r.run_id = q.run_id
                      WHERE r.status = 'running' ORDER BY q.queued_at, q.rowid LIMIT 1)
                """,
                (run_id,),
            ).rowcount
            if taken:
                self._conn.execute("UPDATE app_runs SET message = '' WHERE run_id = ?", (run_id,))
        return bool(taken)

    def leave_queue(self, run_id: str) -> None:
        with self._write_txn():
            self._conn.execute("DELETE FROM run_queue WHERE run_id = ?", (run_id,))

    def wait_for_turn(self, run_id: str, stop_file: Path) -> None:
        """Return when the run may read files, or when it was asked to stop (the run then records that itself)."""
        while self.is_waiting(run_id) and not self.claim_turn(run_id):
            if stop_file.exists():
                self.leave_queue(run_id)
                return
            time.sleep(_POLL_SECONDS)
