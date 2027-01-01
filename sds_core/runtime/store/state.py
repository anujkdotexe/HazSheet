"""SQLite state store for extraction runs, keyed by hash, model, and prompt version."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from ...brain.version import BRAIN_PROMPT_VERSION
from ...read.language import get_detector_version

_DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[3]

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS extractions (
    run_id TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    file_name TEXT NOT NULL,
    model_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    status TEXT NOT NULL,
    record_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    context_size INTEGER,
    code_ref_hash TEXT,
    PRIMARY KEY (run_id, file_hash, model_name, prompt_version)
)
"""

_CREATE_SESSIONS_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    run_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    stopped_at TEXT,
    snapshot_json TEXT NOT NULL
)
"""

_CREATE_POSITIONS_SQL = """
CREATE TABLE IF NOT EXISTS record_positions (
    run_id TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    positions_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, file_hash)
)
"""

_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("context_size", "INTEGER"),
    ("code_ref_hash", "TEXT"),
)


def compute_code_and_reference_hash(
    ref_dir: Path | None = None,
    code_dir: Path | None = None,
) -> str:
    """Return a SHA-256 digest of all files in reference/ and all .py files in sds_core/."""
    resolved_ref = ref_dir or (_DEFAULT_PROJECT_ROOT / "reference")
    resolved_code = code_dir or (_DEFAULT_PROJECT_ROOT / "sds_core")
    digest = hashlib.sha256()

    for label, root, suffix_filter in (
        ("reference", resolved_ref, None),
        ("sds_core", resolved_code, ".py"),
    ):
        if not root.is_dir():
            digest.update(f"{label}:missing".encode())
            continue
        files = sorted(
            (
                p
                for p in root.rglob("*")
                if p.is_file()
                and p.name != "run_settings.json"  # how a run executes, not what it produces
                and "__pycache__" not in p.parts
                and (suffix_filter is None or p.suffix == suffix_filter)
            ),
            key=lambda p: p.relative_to(root).as_posix(),
        )
        for path in files:
            rel = path.relative_to(root).as_posix()
            digest.update(f"{label}/{rel}\n".encode())
            digest.update(path.read_bytes())

    digest.update(f"language_detector:{get_detector_version()}\n".encode())
    digest.update(f"prompts:{BRAIN_PROMPT_VERSION}\n".encode())
    return digest.hexdigest()


def compute_agent_settings_hash(ref_dir: Path | None = None) -> str:
    """Return SHA-256 hex digest of reference/agent_settings.json."""
    path = (ref_dir or (_DEFAULT_PROJECT_ROOT / "reference")) / "agent_settings.json"
    if not path.is_file():
        return "missing"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compute_file_hash(file_path: str | Path) -> str:
    """Return SHA-256 hex digest of a file, or a fallback hash if unreadable."""
    path = Path(file_path)
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return hashlib.sha256(f"unreadable:{path.resolve()}".encode()).hexdigest()


class StateStore:
    """Persistent SQLite state for one-call extraction runs."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        try:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(_CREATE_TABLE_SQL)
            self._conn.execute(_CREATE_SESSIONS_SQL)
            self._conn.execute(_CREATE_POSITIONS_SQL)
            self._ensure_columns()
            self._conn.commit()
        except BaseException:
            self._conn.close()  # a failed setup must not leave the file open
            raise

    def _ensure_columns(self) -> None:
        existing = {
            str(row[1])
            for row in self._conn.execute("PRAGMA table_info(extractions)").fetchall()
        }
        for col_name, col_type in _EXTRA_COLUMNS:
            if col_name not in existing:
                self._conn.execute(f"ALTER TABLE extractions ADD COLUMN {col_name} {col_type}")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the SQLite connection."""
        self._conn.close()

    def get_completed(
        self,
        run_id: str,
        file_hash: str,
        model_name: str,
        prompt_version: str,
        *,
        context_size: int | None = None,
        code_ref_hash: str | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Return (saved_record, not_reused_reason) checking full reuse key."""
        row = self._conn.execute(
            """
            SELECT status, record_json, context_size, code_ref_hash
            FROM extractions
            WHERE run_id = ? AND file_hash = ? AND model_name = ? AND prompt_version = ?
            """,
            (run_id, file_hash, model_name, prompt_version),
        ).fetchone()
        if row is None:
            prior = self._conn.execute(
                "SELECT model_name FROM extractions WHERE run_id = ? AND file_hash = ? LIMIT 1",
                (run_id, file_hash),
            ).fetchone()
            if prior is None:
                return None, "no_saved_result"
            if prior[0] != model_name:
                return None, "model_changed"
            return None, "prompt_version_changed"

        status, record_json, row_ctx, row_hash = row
        if status == "Failed":
            return None, "previous_failed"
        if row_hash is None:
            return None, "legacy_state_format"
        if row_ctx != context_size:
            return None, "context_size_changed"
        if row_hash != code_ref_hash:
            return None, "code_or_reference_changed"
        return json.loads(record_json), None

    def save_result(
        self,
        run_id: str,
        file_hash: str,
        file_name: str,
        model_name: str,
        prompt_version: str,
        status: str,
        record_dict: dict[str, Any],
        *,
        context_size: int | None = None,
        code_ref_hash: str | None = None,
    ) -> None:
        """Save one extraction result row, replacing any earlier result of the same file in this run."""
        now = datetime.now(UTC).isoformat()
        self._conn.execute("DELETE FROM extractions WHERE run_id = ? AND file_hash = ?", (run_id, file_hash))
        self._conn.execute(
            """
            INSERT OR REPLACE INTO extractions (
                run_id, file_hash, file_name, model_name, prompt_version,
                status, record_json, updated_at,
                context_size, code_ref_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                file_hash,
                file_name,
                model_name,
                prompt_version,
                status,
                json.dumps(record_dict),
                now,
                context_size,
                code_ref_hash,
            ),
        )
        self._conn.commit()

    def save_positions(
        self,
        run_id: str,
        file_hash: str,
        positions: list[dict[str, Any]],
    ) -> None:
        """Insert or replace located quote positions for one run_id and record state key."""
        now = datetime.now(UTC).isoformat()
        self._conn.execute(
            """
            INSERT OR REPLACE INTO record_positions (run_id, file_hash, positions_json, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (run_id, file_hash, json.dumps(positions), now),
        )
        self._conn.commit()

    def get_positions(self, run_id: str, file_hash: str) -> list[dict[str, Any]] | None:
        """Return stored quote positions for (run_id, file_hash), or None if absent."""
        row = self._conn.execute(
            "SELECT positions_json FROM record_positions WHERE run_id = ? AND file_hash = ?",
            (run_id, file_hash),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])

    def delete_positions(self, run_id: str, file_hash: str) -> None:
        """Delete any stored quote positions for (run_id, file_hash)."""
        self._conn.execute(
            "DELETE FROM record_positions WHERE run_id = ? AND file_hash = ?",
            (run_id, file_hash),
        )
        self._conn.commit()

    def start_session(self, run_id: str, snapshot: dict[str, Any]) -> None:
        """Create or update a session row in 'running' state."""
        now = datetime.now(UTC).isoformat()
        existing = self.get_session(run_id)
        started_at = existing["started_at"] if existing else now
        self._conn.execute(
            """
            INSERT OR REPLACE INTO sessions (run_id, status, started_at, stopped_at, snapshot_json)
            VALUES (?, 'running', ?, NULL, ?)
            """,
            (run_id, started_at, json.dumps(snapshot)),
        )
        self._conn.commit()

    def finish_session(self, run_id: str, status: str) -> None:
        """Update session status ('stopped', 'finished', 'failed') and stopped_at timestamp."""
        now = datetime.now(UTC).isoformat()
        self._conn.execute(
            "UPDATE sessions SET status = ?, stopped_at = ? WHERE run_id = ?",
            (status, now, run_id),
        )
        self._conn.commit()

    def get_session(self, run_id: str) -> dict[str, Any] | None:
        """Return session metadata dict (without any document text or values), or None."""
        row = self._conn.execute(
            "SELECT run_id, status, started_at, stopped_at, snapshot_json FROM sessions WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "run_id": row[0],
            "status": row[1],
            "started_at": row[2],
            "stopped_at": row[3],
            "snapshot": json.loads(row[4]),
        }

    def list_sessions(self) -> list[dict[str, Any]]:
        """List all sessions ordered by started_at descending."""
        rows = self._conn.execute(
            "SELECT run_id, status, started_at, stopped_at, snapshot_json FROM sessions ORDER BY started_at DESC"
        ).fetchall()
        return [
            {
                "run_id": r[0],
                "status": r[1],
                "started_at": r[2],
                "stopped_at": r[3],
                "snapshot": json.loads(r[4]),
            }
            for r in rows
        ]

    def list_files_meta(self, run_id: str) -> list[dict[str, Any]]:
        """Return safe per-file status metadata for sessions show (no file text or values)."""
        rows = self._conn.execute(
            "SELECT file_hash, status, updated_at FROM extractions WHERE run_id = ? ORDER BY updated_at",
            (run_id,),
        ).fetchall()
        return [{"file_hash": fh, "status": st, "updated_at": upd} for fh, st, upd in rows]

    def list_run_extractions(self, run_id: str) -> list[tuple[str, str, str, str]]:
        """Return (file_hash, file_name, status, record_json) rows for run_id ordered by insert.

        Older databases can hold several rows for one file (one per model or prompt); only the latest is returned.
        """
        rows = self._conn.execute(
            "SELECT file_hash, file_name, status, record_json "
            "FROM extractions WHERE run_id = ? ORDER BY updated_at ASC, rowid ASC",
            (run_id,),
        ).fetchall()
        latest: dict[str, tuple[str, str, str, str]] = {}
        for r in rows:
            latest.pop(str(r[0]), None)
            latest[str(r[0])] = (str(r[0]), str(r[1]), str(r[2]), str(r[3]))
        return list(latest.values())

    def list_run_progress_rows(self, run_id: str) -> list[tuple[str, str]]:
        """Return (file_hash, status) rows for run_id progress reporting."""
        rows = self._conn.execute("SELECT file_hash, status FROM extractions WHERE run_id = ?", (run_id,)).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def clear_file(self, run_id: str, file_hash: str) -> None:
        """Remove cached extraction and position rows for one file in run_id."""
        prefix = f"{file_hash}:%"
        for table in ("extractions", "record_positions"):
            self._conn.execute(
                f"DELETE FROM {table} WHERE run_id = ? AND (file_hash = ? OR file_hash LIKE ?)",
                (run_id, file_hash, prefix),
            )
        self._conn.commit()

    def snapshot_file(
        self, run_id: str, file_hash: str
    ) -> dict[str, list[tuple[Any, ...]]]:
        """Snapshot cached extraction and position rows for one file without deleting."""
        prefix = f"{file_hash}:%"
        return {
            "extractions": self._conn.execute(
                """
                SELECT run_id, file_hash, file_name, model_name, prompt_version, status,
                       record_json, updated_at, context_size, code_ref_hash
                FROM extractions
                WHERE run_id = ? AND (file_hash = ? OR file_hash LIKE ?)
                """,
                (run_id, file_hash, prefix),
            ).fetchall(),
            "record_positions": self._conn.execute(
                """
                SELECT run_id, file_hash, positions_json, updated_at
                FROM record_positions
                WHERE run_id = ? AND (file_hash = ? OR file_hash LIKE ?)
                """,
                (run_id, file_hash, prefix),
            ).fetchall(),
        }

    def restore_file_snapshot(
        self, run_id: str, file_hash: str, backup: dict[str, list[tuple[Any, ...]]]
    ) -> None:
        """Restore previously snapshotted rows for one file in run_id."""
        self.clear_file(run_id, file_hash)
        if backup.get("extractions"):
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO extractions (
                    run_id, file_hash, file_name, model_name, prompt_version, status,
                    record_json, updated_at, context_size, code_ref_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                backup["extractions"],
            )
        if backup.get("record_positions"):
            self._conn.executemany(
                """
                INSERT OR REPLACE INTO record_positions (
                    run_id, file_hash, positions_json, updated_at
                ) VALUES (?, ?, ?, ?)
                """,
                backup["record_positions"],
            )
        self._conn.commit()
