"""Each visitor's data folder (their database, uploads and results) kept in Postgres.

A serverless instance has only a temporary disk. Before a request it brings the visitor's folder up to date from
Postgres, and after a change it writes the changed files back. The app itself keeps reading and writing plain files
and SQLite. Rows are deleted when the visit expires.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS hz_workspace (id TEXT PRIMARY KEY, version BIGINT NOT NULL,"
    " expires_at DOUBLE PRECISION NOT NULL, lease_until DOUBLE PRECISION NOT NULL DEFAULT 0,"
    " stop_requested INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS hz_file (workspace_id TEXT NOT NULL, path TEXT NOT NULL, sha TEXT NOT NULL,"
    " data BYTEA NOT NULL, PRIMARY KEY (workspace_id, path))",
)
_SKIP_SUFFIXES = (".lock", "-wal", "-shm", "-journal", ".tmp")


def _files(folder: Path) -> dict[str, bytes]:
    """Every file worth keeping, by its path inside the folder. A database is read as one consistent copy."""
    found: dict[str, bytes] = {}
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name.endswith(_SKIP_SUFFIXES) or path.name == "STOP":
            continue
        if path.suffix == ".sqlite":
            source, copy = sqlite3.connect(path), sqlite3.connect(":memory:")
            try:
                source.backup(copy)
                data = copy.serialize()
            finally:
                source.close()
                copy.close()
        else:
            data = path.read_bytes()
        found[path.relative_to(folder).as_posix()] = data
    return found


class WorkspaceStore:
    """Rows in Postgres. The SQL also runs on SQLite, which the tests use in its place."""

    def __init__(
        self, connect: Callable[[], Any], *, placeholder: str = "%s", clock: Callable[[], float] = time.time
    ) -> None:
        self._connect = connect
        self._mark = placeholder
        self._clock = clock
        self._ready = False

    @classmethod
    def postgres(cls, url: str) -> WorkspaceStore:
        import psycopg  # only the serverless site needs it

        # no prepared statements: Neon's pooled address does not keep them
        return cls(lambda: psycopg.connect(url, prepare_threshold=None))

    def _run(self, *statements: tuple[str, tuple[Any, ...]]) -> list[tuple[list[Any], int]]:
        """Run the statements in one transaction; for each, its rows and how many rows it changed."""
        connection = self._connect()
        try:
            cursor = connection.cursor()
            if not self._ready:
                for statement in _SCHEMA:
                    cursor.execute(statement)
                self._ready = True
            results = []
            for sql, values in statements:
                cursor.execute(sql.replace("%s", self._mark), values)
                rows = cursor.fetchall() if cursor.description else []
                results.append((rows, cursor.rowcount))
            connection.commit()
            return results
        finally:
            connection.close()

    def create(self, workspace_id: str, ttl_seconds: float) -> None:
        self._run((
            "INSERT INTO hz_workspace (id, version, expires_at) VALUES (%s, 0, %s)",
            (workspace_id, self._clock() + ttl_seconds),
        ))

    def state(self, workspace_id: str) -> dict[str, Any] | None:
        """The workspace's row, or None when it does not exist or has expired."""
        rows = self._run((
            "SELECT version, expires_at, lease_until, stop_requested FROM hz_workspace WHERE id = %s",
            (workspace_id,),
        ))[0][0]
        if not rows or rows[0][1] <= self._clock():
            return None
        version, _, lease_until, stop = rows[0]
        return {
            "version": version,
            "running": lease_until > self._clock(),
            "abandoned": 0 < lease_until <= self._clock(),
            "stop_requested": bool(stop),
        }

    def claim(self, workspace_id: str, seconds: float) -> bool:
        """Take the one place for a run in this workspace."""
        now = self._clock()
        return self._run((
            "UPDATE hz_workspace SET lease_until = %s, stop_requested = 0 WHERE id = %s AND lease_until <= %s",
            (now + seconds, workspace_id, now),
        ))[0][1] == 1

    def release(self, workspace_id: str) -> None:
        self._run(("UPDATE hz_workspace SET lease_until = 0, stop_requested = 0 WHERE id = %s", (workspace_id,)))

    def request_stop(self, workspace_id: str) -> None:
        self._run(("UPDATE hz_workspace SET stop_requested = 1 WHERE id = %s", (workspace_id,)))

    def load(self, workspace_id: str, folder: Path) -> None:
        """Make folder hold what Postgres holds."""
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in self._run(("SELECT path, data FROM hz_file WHERE workspace_id = %s", (workspace_id,)))[0][0]:
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(bytes(data))

    def save(self, workspace_id: str, folder: Path) -> int:
        """Write the changed files back and return the new version."""
        kept = dict(self._run(("SELECT path, sha FROM hz_file WHERE workspace_id = %s", (workspace_id,)))[0][0])
        now = _files(folder)
        statements: list[tuple[str, tuple[Any, ...]]] = []
        for name, data in now.items():
            sha = hashlib.sha256(data).hexdigest()
            if kept.get(name) != sha:
                statements.append((
                    "INSERT INTO hz_file (workspace_id, path, sha, data) VALUES (%s, %s, %s, %s)"
                    " ON CONFLICT (workspace_id, path) DO UPDATE SET sha = excluded.sha, data = excluded.data",
                    (workspace_id, name, sha, data),
                ))
        statements += [
            ("DELETE FROM hz_file WHERE workspace_id = %s AND path = %s", (workspace_id, name))
            for name in kept if name not in now
        ]
        statements += [
            ("UPDATE hz_workspace SET version = version + 1 WHERE id = %s", (workspace_id,)),
            ("SELECT version FROM hz_workspace WHERE id = %s", (workspace_id,)),
        ]
        rows = self._run(*statements)[-1][0]
        return rows[0][0] if rows else 0

    def delete(self, workspace_id: str) -> None:
        self._run(
            ("DELETE FROM hz_file WHERE workspace_id = %s", (workspace_id,)),
            ("DELETE FROM hz_workspace WHERE id = %s", (workspace_id,)),
        )

    def purge_expired(self) -> int:
        """Delete every expired visit and its files."""
        now = self._clock()
        return self._run(
            ("DELETE FROM hz_file WHERE workspace_id IN (SELECT id FROM hz_workspace WHERE expires_at <= %s)", (now,)),
            ("DELETE FROM hz_workspace WHERE expires_at <= %s", (now,)),
        )[1][1]
