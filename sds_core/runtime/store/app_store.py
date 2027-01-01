"""SQLite store for local API users, scrypt password hashes, sessions, and sign-in throttling."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from .app_accounts import AccountsMixin
from .run_queue import CREATE_RUN_QUEUE_SQL, RunQueueMixin

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SALT_BYTES = 16
_SCHEMA_VERSION = 1
_PURGE_SESSIONS_BATCH = 500

_CREATE_USERS_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    scrypt_n INTEGER NOT NULL,
    scrypt_r INTEGER NOT NULL,
    scrypt_p INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_CREATE_SESSIONS_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    expires_at REAL NOT NULL
)
"""

_CREATE_FAILURES_SQL = """
CREATE TABLE IF NOT EXISTS auth_failures (
    key TEXT PRIMARY KEY,
    fail_count INTEGER NOT NULL,
    locked_until REAL NOT NULL
)
"""

_CREATE_BATCHES_SQL = """
CREATE TABLE IF NOT EXISTS upload_batches (
    batch_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""

_CREATE_BATCH_FILES_SQL = """
CREATE TABLE IF NOT EXISTS batch_files (
    file_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    uploaded_at TEXT NOT NULL
)
"""

_CREATE_BATCH_LISTS_SQL = """
CREATE TABLE IF NOT EXISTS batch_lists (
    batch_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    uploaded_at TEXT NOT NULL
)
"""

_CREATE_RUNS_SQL = """
CREATE TABLE IF NOT EXISTS app_runs (
    run_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL,
    model_name TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    context_size INTEGER,
    select_pages INTEGER NOT NULL,
    has_list INTEGER NOT NULL,
    budget_usd REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_CREATE_RUN_FILES_SQL = """
CREATE TABLE IF NOT EXISTS run_files (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    file_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    rel_input_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
)
"""

_CREATE_REVIEW_RECORDS_SQL = """
CREATE TABLE IF NOT EXISTS review_records (
    record_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    unit_key TEXT NOT NULL,
    seq INTEGER NOT NULL DEFAULT 0,
    file_id TEXT NOT NULL,
    file_name TEXT NOT NULL,
    page_from INTEGER NOT NULL,
    page_to INTEGER NOT NULL,
    original_record_json TEXT NOT NULL,
    current_record_json TEXT NOT NULL,
    system_status TEXT NOT NULL,
    lifecycle TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    flagged_checks_json TEXT NOT NULL DEFAULT '[]',
    rerun_conflict INTEGER NOT NULL DEFAULT 0,
    rerun_record_json TEXT,
    rerun_at TEXT,
    last_note TEXT,
    repeat_decision TEXT,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, unit_key)
)
"""

_CREATE_REVIEW_EVENTS_SQL = """
CREATE TABLE IF NOT EXISTS review_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    field_name TEXT,
    old_value_json TEXT,
    new_value_json TEXT,
    undone INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    created_at TEXT NOT NULL
)
"""


_CREATE_USER_PREFS_SQL = """
CREATE TABLE IF NOT EXISTS user_preferences (
    user_id TEXT PRIMARY KEY,
    text_size TEXT NOT NULL,
    theme TEXT NOT NULL,
    high_contrast INTEGER NOT NULL,
    updated_at TEXT NOT NULL
)
"""

_CREATE_APP_PREFS_SQL = """
CREATE TABLE IF NOT EXISTS app_preferences (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    model_profile TEXT,
    default_run_budget_usd REAL,
    monthly_limit_usd REAL,
    updated_at TEXT NOT NULL
)
"""


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _hash_password(password: str, salt: bytes, *, n: int = _SCRYPT_N, r: int = _SCRYPT_R, p: int = _SCRYPT_P) -> str:
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_SCRYPT_DKLEN)
    return digest.hex()


_logger = logging.getLogger(__name__)

OPENED_NOTE = "Opened for review"
DISABLED_RUN_DETAIL = "This account is disabled."
# Values of review_records.rerun_conflict
RERUN_CONFLICT = 1
RERUN_REMOVED = 2  # a person took the row out of export because a newer run no longer produces it


_CREATE_MATCHING_SQL = """
CREATE TABLE IF NOT EXISTS matching_proposals (
    record_id TEXT NOT NULL, user_id TEXT NOT NULL, run_id TEXT NOT NULL,
    input_key TEXT NOT NULL, proposal_json TEXT NOT NULL,
    PRIMARY KEY (record_id, user_id)
)
"""


class BatchLimitExceededError(Exception):
    """Raised when an atomic batch commit would exceed file count or byte limits."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class RunConflictError(Exception):
    """Raised when starting or resuming a run conflicts with an already-running run."""


def _without_file_id(record_json: str) -> dict[str, Any]:
    """Return a stored record without the file_id label, which says where a row came from, not what was read."""
    data = json.loads(record_json)
    data.pop("file_id", None)
    return data


class AppStore(AccountsMixin, RunQueueMixin):
    """Dedicated SQLite store under data/app/ for user credentials and session tokens."""

    def __init__(self, db_path: str | Path, *, clock: Callable[[], float] | None = None) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            current_ver = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if current_ver > _SCHEMA_VERSION:
                raise RuntimeError(
                    f"Unsupported AppStore schema version {current_ver} (expected <= {_SCHEMA_VERSION})."
                )
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA secure_delete=ON;")  # deleted rows are overwritten, not just unlinked
            self._conn.execute(_CREATE_USERS_SQL)
            self._conn.execute(_CREATE_SESSIONS_SQL)
            self._conn.execute(_CREATE_FAILURES_SQL)
            self._conn.execute(_CREATE_BATCHES_SQL)
            self._conn.execute(_CREATE_BATCH_FILES_SQL)
            self._conn.execute(_CREATE_BATCH_LISTS_SQL)
            self._conn.execute(_CREATE_RUNS_SQL)
            self._conn.execute(_CREATE_RUN_FILES_SQL)
            self._conn.execute(CREATE_RUN_QUEUE_SQL)
            self._conn.execute(_CREATE_REVIEW_RECORDS_SQL)
            self._conn.execute(_CREATE_REVIEW_EVENTS_SQL)
            self._conn.execute(_CREATE_USER_PREFS_SQL)
            self._conn.execute(_CREATE_APP_PREFS_SQL)
            self._conn.execute(_CREATE_MATCHING_SQL)
            self._migrate_schema(current_ver)
            self._init_accounts_schema()
            self._conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            self._conn.commit()
            self.purge_expired_sessions()
        except BaseException:
            self._conn.close()
            raise

    def _migrate_schema(self, from_version: int) -> None:
        """Apply idempotent in-place schema upgrades from from_version to _SCHEMA_VERSION."""
        if from_version < _SCHEMA_VERSION:
            cols = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(app_runs)").fetchall()}
            if "budget_usd" not in cols:
                self._conn.execute("ALTER TABLE app_runs ADD COLUMN budget_usd REAL")
            rr_cols = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(review_records)").fetchall()}
            if "repeat_decision" not in rr_cols:
                self._conn.execute("ALTER TABLE review_records ADD COLUMN repeat_decision TEXT")

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the SQLite connection."""
        with self._lock:
            self._conn.close()

    @contextmanager
    def _write_txn(self) -> Iterator[None]:
        """Acquire the store lock, begin a write transaction, commit on success, and roll back on Exception."""
        with self._lock:
            if not self._conn.in_transaction:
                self._conn.execute("BEGIN")
            try:
                yield
            except Exception:
                self._conn.rollback()
                raise
            self._conn.commit()

    def scrub(self) -> None:
        """Rewrite the database and empty its write-ahead log, so deleted names are not left in the bytes."""
        with self._lock:
            self._conn.commit()
            try:
                self._conn.execute("VACUUM")
                busy = self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            except sqlite3.OperationalError:
                _logger.warning("Could not clear deleted data from the database file.", exc_info=True)
                return
            if busy:
                _logger.warning("The write-ahead log is in use; deleted data stays in it until the next checkpoint.")

    def has_any_user(self) -> bool:
        """Return True if at least one user account has a password configured."""
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM users LIMIT 1").fetchone()
            return row is not None

    def set_password(self, user_id: str, password: str) -> None:
        """Create or update user_id's scrypt password hash and revoke all existing sessions for that user."""
        with self._write_txn():
            self._upsert_password(user_id, password)

    def _upsert_password(self, user_id: str, password: str) -> None:
        """Write the password hash inside the caller's transaction, keeping role and account state."""
        salt = os.urandom(_SALT_BYTES)
        pw_hash = _hash_password(password, salt)
        now_iso = datetime.now(UTC).isoformat()
        self._conn.execute(
            """
            INSERT INTO users
            (user_id, password_hash, salt, scrypt_n, scrypt_r, scrypt_p, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                password_hash = excluded.password_hash, salt = excluded.salt,
                scrypt_n = excluded.scrypt_n, scrypt_r = excluded.scrypt_r, scrypt_p = excluded.scrypt_p,
                updated_at = excluded.updated_at
            """,
            (user_id, pw_hash, salt.hex(), _SCRYPT_N, _SCRYPT_R, _SCRYPT_P, now_iso, now_iso),
        )
        self._conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def verify_user_password(self, user_id: str, password: str) -> bool:
        """Verify password for user_id using scrypt and constant-time comparison."""
        with self._lock:
            row = self._conn.execute(
                "SELECT password_hash, salt, scrypt_n, scrypt_r, scrypt_p FROM users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return False
        expected_hex, salt_hex, n, r, p = row
        computed_hex = _hash_password(password, bytes.fromhex(salt_hex), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(computed_hex, str(expected_hex))

    def is_locked_out(self, key: str = "signin") -> bool:
        """Return True when sign-ins are currently locked out by failed attempts."""
        with self._lock:
            now = self._clock()
            row = self._conn.execute("SELECT locked_until FROM auth_failures WHERE key = ?", (key,)).fetchone()
            if row is None:
                return False
            locked_until = float(row[0])
            if locked_until > now:
                return True
            if locked_until > 0:
                self.reset_failures(key)
            return False

    def record_failure(self, *, limit: int, wait_seconds: int, key: str = "signin") -> None:
        """Increment failure counter and set bounded lockout window without extending an active lock."""
        with self._write_txn():
            now = self._clock()
            row = self._conn.execute(
                "SELECT fail_count, locked_until FROM auth_failures WHERE key = ?",
                (key,),
            ).fetchone()
            count = (int(row[0]) if row else 0) + 1
            existing_locked = float(row[1]) if row else 0.0
            if existing_locked > now:
                locked_until = existing_locked
            else:
                locked_until = (now + wait_seconds) if count >= limit else 0.0
            self._conn.execute(
                "INSERT OR REPLACE INTO auth_failures (key, fail_count, locked_until) VALUES (?, ?, ?)",
                (key, count, locked_until),
            )

    def reset_failures(self, key: str = "signin") -> None:
        """Clear recorded sign-in failures."""
        with self._write_txn():
            self._conn.execute("DELETE FROM auth_failures WHERE key = ?", (key,))

    def purge_expired_sessions(self, *, limit: int = _PURGE_SESSIONS_BATCH) -> int:
        """Delete up to `limit` expired sessions and return the count removed."""
        with self._write_txn():
            now = self._clock()
            cur = self._conn.execute(
                "DELETE FROM sessions WHERE rowid IN (SELECT rowid FROM sessions WHERE expires_at <= ? LIMIT ?)",
                (now, int(limit)),
            )
            return int(cur.rowcount or 0)

    def authenticate_and_create_session(
        self,
        user_id: str,
        password: str,
        *,
        limit: int,
        wait_seconds: int,
        idle_minutes: int,
        key: str = "signin",
        global_key: str | None = None,
        global_limit: int | None = None,
    ) -> tuple[str, str | None]:
        """Check lockout, verify scrypt credentials outside the lock, update failure state, and issue session."""
        with self._lock:
            if not self.has_any_user():
                return "no_user", None
            if self.is_locked_out(key) or (global_key is not None and self.is_locked_out(global_key)):
                return "locked_out", None
            user_row = (
                self._conn.execute(
                    "SELECT password_hash, salt, scrypt_n, scrypt_r, scrypt_p FROM users WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                if user_id
                else None
            )

        verified = False
        if user_row is not None:
            expected_hex, salt_hex, n, r, p = user_row
            computed_hex = _hash_password(password, bytes.fromhex(salt_hex), n=int(n), r=int(r), p=int(p))
            verified = hmac.compare_digest(computed_hex, str(expected_hex))

        with self._write_txn():
            if self.is_locked_out(key) or (global_key is not None and self.is_locked_out(global_key)):
                return "locked_out", None
            account = self.get_account(user_id) if verified else None
            if account is None or not account["active"]:
                self.record_failure(limit=limit, wait_seconds=wait_seconds, key=key)
                if global_key is not None and global_limit is not None:
                    self.record_failure(limit=global_limit, wait_seconds=wait_seconds, key=global_key)
                return "invalid", None
            self.reset_failures(key)
            if global_key is not None:
                self.reset_failures(global_key)
            self._conn.execute(
                "UPDATE users SET last_signin_at = ? WHERE user_id = ?", (datetime.now(UTC).isoformat(), user_id)
            )
            return "ok", self.create_session(user_id, idle_minutes=idle_minutes)

    def create_session(self, user_id: str, *, idle_minutes: int) -> str:
        """Create a new random session token, purge expired rows, and return raw token."""
        raw_token = secrets.token_urlsafe(32)
        with self._write_txn():
            self.purge_expired_sessions()
            now = self._clock()
            expires_at = now + idle_minutes * 60.0
            self._conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (_hash_token(raw_token), user_id, now, now, expires_at),
            )
        return raw_token

    def validate_session(self, raw_token: str, *, idle_minutes: int) -> str | None:
        """Return user_id if raw_token is valid and not idle-expired (sliding expiry), else None."""
        if not raw_token:
            return None
        token_hash = _hash_token(raw_token)
        with self._write_txn():
            row = self._conn.execute(
                "SELECT user_id, expires_at FROM sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            user_id, expires_at = str(row[0]), float(row[1])
            now = self._clock()
            if now >= expires_at or self._is_disabled(user_id):
                self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                return None
            new_exp = now + idle_minutes * 60.0
            self._conn.execute(
                "UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
                (now, new_exp, token_hash),
            )
            return user_id

    def peek_session_user(self, raw_token: str) -> str | None:
        """Return user_id if raw_token is a valid non-expired session without updating last_seen_at."""
        if not raw_token:
            return None
        token_hash = _hash_token(raw_token)
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, expires_at FROM sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
            if row is None:
                return None
            if self._clock() >= float(row[1]) or self._is_disabled(str(row[0])):
                return None
            return str(row[0])

    def _is_disabled(self, user_id: str) -> bool:
        account = self.get_account(user_id)
        return account is not None and not account["active"]

    def delete_session(self, raw_token: str) -> None:
        """Remove one session token from the store."""
        if not raw_token:
            return
        with self._write_txn():
            self._conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_hash_token(raw_token),))

    def create_batch(self, user_id: str) -> dict[str, Any]:
        """Create a new upload batch owned by user_id and return its metadata."""
        batch_id = secrets.token_urlsafe(16)
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            self._conn.execute(
                "INSERT INTO upload_batches (batch_id, user_id, created_at) VALUES (?, ?, ?)",
                (batch_id, user_id, now_iso),
            )
        return {
            "batch_id": batch_id,
            "created_at": now_iso,
            "files": [],
            "list_file": None,
        }

    def get_batch(self, batch_id: str, user_id: str) -> dict[str, Any] | None:
        """Return batch metadata, files, and optional list_file if owned by user_id, else None."""
        with self._lock:
            row = self._conn.execute(
                "SELECT batch_id, created_at FROM upload_batches WHERE batch_id = ? AND user_id = ?",
                (batch_id, user_id),
            ).fetchone()
            if row is None:
                return None
            file_rows = self._conn.execute(
                """
                SELECT file_id, display_name, size_bytes, sha256, uploaded_at
                FROM batch_files
                WHERE batch_id = ? AND user_id = ?
                ORDER BY rowid ASC
                """,
                (batch_id, user_id),
            ).fetchall()
            list_row = self._conn.execute(
                """
                SELECT display_name, size_bytes, uploaded_at
                FROM batch_lists
                WHERE batch_id = ? AND user_id = ?
                """,
                (batch_id, user_id),
            ).fetchone()
            started_row = self._conn.execute(
                "SELECT 1 FROM app_runs WHERE batch_id = ? AND user_id = ? LIMIT 1",
                (batch_id, user_id),
            ).fetchone()
        return {
            "batch_id": str(row[0]),
            "created_at": str(row[1]),
            "started": started_row is not None,
            "files": [
                {
                    "file_id": str(fr[0]),
                    "name": str(fr[1]),
                    "size_bytes": int(fr[2]),
                    "sha256": str(fr[3]),
                    "uploaded_at": str(fr[4]),
                }
                for fr in file_rows
            ],
            "list_file": (
                {
                    "name": str(list_row[0]),
                    "size_bytes": int(list_row[1]),
                    "uploaded_at": str(list_row[2]),
                }
                if list_row is not None
                else None
            ),
        }

    def batch_totals(self, batch_id: str, user_id: str) -> tuple[int, int] | None:
        """Return (file_count, total_file_bytes) for a user's batch, or None if not found."""
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM upload_batches WHERE batch_id = ? AND user_id = ?",
                (batch_id, user_id),
            ).fetchone()
            if exists is None:
                return None
            row = self._conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM batch_files WHERE batch_id = ? AND user_id = ?",
                (batch_id, user_id),
            ).fetchone()
            return int(row[0]), int(row[1])

    def add_batch_files(
        self,
        batch_id: str,
        user_id: str,
        records: list[dict[str, Any]],
        *,
        max_files: int | None = None,
        max_bytes: int | None = None,
    ) -> list[dict[str, Any]]:
        """Persist uploaded file metadata records atomically, enforcing batch limits under lock."""
        now_iso = datetime.now(UTC).isoformat()
        saved: list[dict[str, Any]] = []
        with self._write_txn():
            exists = self._conn.execute(
                "SELECT 1 FROM upload_batches WHERE batch_id = ? AND user_id = ?",
                (batch_id, user_id),
            ).fetchone()
            if exists is None:
                raise KeyError("Batch not found")
            fresh: list[dict[str, Any]] = []
            seen: dict[tuple[str, str], str] = {
                (str(r[1]), str(r[2])): str(r[0])
                for r in self._conn.execute(
                    "SELECT file_id, display_name, sha256 FROM batch_files WHERE batch_id = ? AND user_id = ?",
                    (batch_id, user_id),
                ).fetchall()
            }
            for rec in records:
                key = (str(rec["name"]), str(rec["sha256"]))
                if key in seen:  # a retried upload: answer with the file already saved
                    saved.append({"file_id": seen[key], "name": key[0], "size_bytes": int(rec["size_bytes"]), "sha256": key[1]})
                    continue
                seen[key] = str(rec["file_id"])
                fresh.append(rec)
            records = fresh
            if max_files is not None or max_bytes is not None:
                row = self._conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(size_bytes), 0) FROM batch_files WHERE batch_id = ? AND user_id = ?",
                    (batch_id, user_id),
                ).fetchone()
                current_count, current_bytes = int(row[0]), int(row[1])
                incoming_bytes = sum(int(rec["size_bytes"]) for rec in records)
                if max_files is not None and current_count + len(records) > max_files:
                    raise BatchLimitExceededError(f"Batch exceeds the maximum of {max_files} files")
                if max_bytes is not None and current_bytes + incoming_bytes > max_bytes:
                    raise BatchLimitExceededError("Batch exceeds the total size limit")
            for rec in records:
                self._conn.execute(
                    """
                    INSERT INTO batch_files
                    (file_id, batch_id, user_id, display_name, size_bytes, sha256, uploaded_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec["file_id"],
                        batch_id,
                        user_id,
                        rec["name"],
                        int(rec["size_bytes"]),
                        rec["sha256"],
                        now_iso,
                    ),
                )
                saved.append(
                    {
                        "file_id": rec["file_id"],
                        "name": rec["name"],
                        "size_bytes": int(rec["size_bytes"]),
                        "sha256": rec["sha256"],
                        "uploaded_at": now_iso,
                    }
                )
        return saved

    def remove_batch_file(self, batch_id: str, user_id: str, file_id: str) -> dict[str, Any] | None:
        """Remove one file record from a user's batch and return it, or None if not found."""
        with self._write_txn():
            row = self._conn.execute(
                """
                SELECT file_id, display_name, size_bytes, sha256, uploaded_at
                FROM batch_files
                WHERE batch_id = ? AND user_id = ? AND file_id = ?
                """,
                (batch_id, user_id, file_id),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute(
                "DELETE FROM batch_files WHERE batch_id = ? AND user_id = ? AND file_id = ?",
                (batch_id, user_id, file_id),
            )
        return {
            "file_id": str(row[0]),
            "name": str(row[1]),
            "size_bytes": int(row[2]),
            "sha256": str(row[3]),
            "uploaded_at": str(row[4]),
        }

    def set_batch_list(self, batch_id: str, user_id: str, *, display_name: str, size_bytes: int) -> dict[str, Any]:
        """Set or replace the optional Excel list metadata for a user's batch."""
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            exists = self._conn.execute(
                "SELECT 1 FROM upload_batches WHERE batch_id = ? AND user_id = ?",
                (batch_id, user_id),
            ).fetchone()
            if exists is None:
                raise KeyError("Batch not found")
            self._conn.execute(
                """
                INSERT OR REPLACE INTO batch_lists
                (batch_id, user_id, display_name, size_bytes, uploaded_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (batch_id, user_id, display_name, int(size_bytes), now_iso),
            )
        return {
            "name": display_name,
            "size_bytes": int(size_bytes),
            "uploaded_at": now_iso,
        }

    def remove_batch_list(self, batch_id: str, user_id: str) -> bool:
        """Remove the optional Excel list metadata from a user's batch. Return True if existed."""
        with self._write_txn():
            cur = self._conn.execute(
                "DELETE FROM batch_lists WHERE batch_id = ? AND user_id = ?",
                (batch_id, user_id),
            )
            return cur.rowcount > 0

    def delete_batch(self, batch_id: str, user_id: str) -> bool:
        """Delete a user's batch and all its file/list records. Return True if existed."""
        with self._write_txn():
            exists = self._conn.execute(
                "SELECT 1 FROM upload_batches WHERE batch_id = ? AND user_id = ?",
                (batch_id, user_id),
            ).fetchone()
            if exists is None:
                return False
            self._conn.execute("DELETE FROM batch_files WHERE batch_id = ? AND user_id = ?", (batch_id, user_id))
            self._conn.execute("DELETE FROM batch_lists WHERE batch_id = ? AND user_id = ?", (batch_id, user_id))
            self._conn.execute("DELETE FROM upload_batches WHERE batch_id = ? AND user_id = ?", (batch_id, user_id))
            return True

    def mark_running_runs_interrupted(self) -> int:
        """Mark any runs left in 'running' state after a server restart as 'interrupted'."""
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            cur = self._conn.execute(
                """
                UPDATE app_runs
                SET status = 'interrupted', message = 'Run was interrupted by server restart', updated_at = ?
                WHERE status = 'running'
                """,
                (now_iso,),
            )
            return cur.rowcount

    def has_running_run(self) -> bool:
        """Return True if any run is currently marked 'running'."""
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM app_runs WHERE status = 'running' LIMIT 1").fetchone()
            return row is not None

    def try_create_run(
        self,
        *,
        run_id: str,
        user_id: str,
        batch_id: str,
        model_name: str,
        prompt_version: str,
        context_size: int | None,
        has_list: bool,
        budget_usd: float | None = None,
        files: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Create a new 'running' run record, queued behind any run that is already running."""
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            if self.is_disabled(user_id):  # a request that was already signed in when the account was disabled
                raise RunConflictError(DISABLED_RUN_DETAIL)
            message = self._join_queue(run_id)
            self._conn.execute(
                """
                INSERT INTO app_runs (
                    run_id, user_id, batch_id, status, message,
                    model_name, prompt_version, context_size, select_pages, has_list, budget_usd,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    user_id,
                    batch_id,
                    message,
                    model_name,
                    prompt_version,
                    context_size,
                    1,  # select_pages: no longer used, kept so databases made earlier still open
                    1 if has_list else 0,
                    budget_usd,
                    now_iso,
                    now_iso,
                ),
            )
            for seq, item in enumerate(files):
                self._conn.execute(
                    """
                    INSERT INTO run_files (run_id, seq, file_id, display_name, rel_input_path, sha256)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        seq,
                        item["file_id"],
                        item["name"],
                        item["rel_input_path"],
                        item["sha256"],
                    ),
                )
        return {
            "run_id": run_id,
            "user_id": user_id,
            "batch_id": batch_id,
            "status": "running",
            "message": message,
            "model_name": model_name,
            "prompt_version": prompt_version,
            "context_size": context_size,
            "has_list": has_list,
            "budget_usd": budget_usd,
            "created_at": now_iso,
            "updated_at": now_iso,
            "files": files,
        }

    def try_mark_run_resumed(
        self, run_id: str, user_id: str, *, budget_usd: float | None = None, update_budget: bool = False
    ) -> dict[str, Any]:
        """Atomically verify ownership, then mark run_id 'running', queued behind any run that is already running."""
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            if self.is_disabled(user_id):
                raise RunConflictError(DISABLED_RUN_DETAIL)
            row = self._conn.execute(
                "SELECT status FROM app_runs WHERE run_id = ? AND user_id = ?",
                (run_id, user_id),
            ).fetchone()
            if row is None:
                raise KeyError("Run not found")
            if str(row[0]) == "running":
                raise RunConflictError("This run is already in progress")
            message = self._join_queue(run_id)
            if update_budget:
                self._conn.execute(
                    "UPDATE app_runs SET status = 'running', message = ?, budget_usd = ?, updated_at = ? WHERE run_id = ? AND user_id = ?",
                    (message, budget_usd, now_iso, run_id, user_id),
                )
            else:
                self._conn.execute(
                    "UPDATE app_runs SET status = 'running', message = ?, updated_at = ? WHERE run_id = ? AND user_id = ?",
                    (message, now_iso, run_id, user_id),
                )
        run = self.get_run(run_id, user_id)
        assert run is not None
        return run

    def update_run_status(self, run_id: str, status: str, message: str = "") -> None:
        """Update status and message of a run."""
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            self._conn.execute(
                "UPDATE app_runs SET status = ?, message = ?, updated_at = ? WHERE run_id = ?",
                (status, message, now_iso, run_id),
            )

    def list_runs(
        self,
        user_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return recent runs owned by user_id, optionally filtered by status, newest first."""
        safe_limit = max(1, min(int(limit), 200))
        safe_offset = max(0, int(offset))
        with self._lock:
            if status is not None:
                rows = self._conn.execute(
                    """
                    SELECT ar.run_id, ar.batch_id, ar.status, ar.message, ar.model_name,
                           ar.budget_usd, ar.created_at, ar.updated_at,
                           (SELECT COUNT(*) FROM run_files rf WHERE rf.run_id = ar.run_id) AS file_count
                    FROM app_runs ar
                    WHERE ar.user_id = ? AND ar.status = ?
                    ORDER BY ar.created_at DESC, ar.run_id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (user_id, status, safe_limit, safe_offset),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT ar.run_id, ar.batch_id, ar.status, ar.message, ar.model_name,
                           ar.budget_usd, ar.created_at, ar.updated_at,
                           (SELECT COUNT(*) FROM run_files rf WHERE rf.run_id = ar.run_id) AS file_count
                    FROM app_runs ar
                    WHERE ar.user_id = ?
                    ORDER BY ar.created_at DESC, ar.run_id DESC
                    LIMIT ? OFFSET ?
                    """,
                    (user_id, safe_limit, safe_offset),
                ).fetchall()
        return [
            {
                "run_id": str(r[0]),
                "batch_id": str(r[1]),
                "status": str(r[2]),
                "message": str(r[3]),
                "model_name": str(r[4]),
                "budget_usd": float(r[5]) if r[5] is not None else None,
                "created_at": str(r[6]),
                "updated_at": str(r[7]),
                "file_count": int(r[8]),
            }
            for r in rows
        ]

    def get_delete_run_plan(self, run_id: str, user_id: str) -> tuple[str, bool] | None:
        """Return (batch_id, should_delete_batch) for a non-running user-owned run, or None if not found."""
        with self._lock:
            row = self._conn.execute(
                "SELECT status, batch_id FROM app_runs WHERE run_id = ? AND user_id = ?",
                (run_id, user_id),
            ).fetchone()
            if row is None:
                return None
            if str(row[0]) == "running":
                raise RunConflictError("Cannot delete a running run.")
            batch_id = str(row[1])
            other = self._conn.execute(
                "SELECT 1 FROM app_runs WHERE batch_id = ? AND run_id != ? LIMIT 1",
                (batch_id, run_id),
            ).fetchone()
            return batch_id, (other is None)

    def delete_run(self, run_id: str, user_id: str, *, delete_batch: bool = True) -> dict[str, Any] | None:
        """Delete a non-running user-owned run and optionally its unshared upload batch rows."""
        with self._write_txn():
            row = self._conn.execute(
                "SELECT status, batch_id FROM app_runs WHERE run_id = ? AND user_id = ?",
                (run_id, user_id),
            ).fetchone()
            if row is None:
                return None
            if str(row[0]) == "running":
                raise RunConflictError("Cannot delete a running run.")
            batch_id = str(row[1])
            should_delete_batch = delete_batch and (
                self._conn.execute(
                    "SELECT 1 FROM app_runs WHERE batch_id = ? AND run_id != ? LIMIT 1",
                    (batch_id, run_id),
                ).fetchone()
                is None
            )
            self._conn.execute(
                "DELETE FROM review_events WHERE run_id = ? AND user_id = ?",
                (run_id, user_id),
            )
            self._conn.execute(
                "DELETE FROM review_records WHERE run_id = ? AND user_id = ?",
                (run_id, user_id),
            )
            self._conn.execute("DELETE FROM matching_proposals WHERE run_id = ? AND user_id = ?", (run_id, user_id))
            self._conn.execute("DELETE FROM run_files WHERE run_id = ?", (run_id,))
            self._conn.execute(
                "DELETE FROM app_runs WHERE run_id = ? AND user_id = ?",
                (run_id, user_id),
            )
            if should_delete_batch:
                self._conn.execute(
                    "DELETE FROM batch_lists WHERE batch_id = ? AND user_id = ?",
                    (batch_id, user_id),
                )
                self._conn.execute(
                    "DELETE FROM batch_files WHERE batch_id = ? AND user_id = ?",
                    (batch_id, user_id),
                )
                self._conn.execute(
                    "DELETE FROM upload_batches WHERE batch_id = ? AND user_id = ?",
                    (batch_id, user_id),
                )
        return {"run_id": run_id, "deleted": True, "batch_deleted": should_delete_batch}

    def save_matching_proposal(
        self, *, record_id: str, user_id: str, run_id: str, input_key: str, proposal_json: str
    ) -> None:
        """Keep the agent's latest comparison of a record with the archive."""
        with self._write_txn():
            self._conn.execute(
                "INSERT OR REPLACE INTO matching_proposals VALUES (?, ?, ?, ?, ?)",
                (record_id, user_id, run_id, input_key, proposal_json),
            )

    def get_matching_proposal(self, record_id: str, user_id: str, input_key: str) -> str | None:
        """The saved comparison, only while the record and the archive are as they were."""
        with self._lock:
            row = self._conn.execute(
                "SELECT proposal_json FROM matching_proposals WHERE record_id = ? AND user_id = ? AND input_key = ?",
                (record_id, user_id, input_key),
            ).fetchone()
        return str(row[0]) if row else None

    def file_has_human_edits(self, run_id: str, file_id: str, user_id: str) -> bool:
        """Return True if a person edited, noted or decided any review record of (run_id, file_id)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT record_id FROM review_records WHERE run_id = ? AND file_id = ? AND user_id = ?",
                (run_id, file_id, user_id),
            ).fetchall()
            return any(self._has_human_work(str(row[0]), user_id) for row in rows)

    def resolve_rerun_cas(
        self,
        *,
        record_id: str,
        user_id: str,
        expected_version: int,
        state: int,
        new_record: tuple[str, str, str] | None,
        old_value_json: str,
        new_value_json: str,
        note: str,
        now_iso: str,
    ) -> dict[str, Any] | None:
        """Settle a re-run conflict if the version matches; None when it moved on.

        new_record is (record_json, system_status, flagged_checks_json): it replaces the row, resets its review
        and marks earlier edits undone so they cannot be applied onto the new result.
        """
        with self._write_txn():
            cur = self._conn.execute(
                """
                UPDATE review_records
                SET rerun_conflict = ?, version = version + 1, updated_by = ?, updated_at = ?
                WHERE record_id = ? AND user_id = ? AND version = ?
                """,
                (state, user_id, now_iso, record_id, user_id, expected_version),
            )
            if cur.rowcount == 0:
                return None
            if new_record is not None:
                record_json, system_status, flagged_json = new_record
                self._conn.execute(
                    """
                    UPDATE review_records
                    SET original_record_json = ?, current_record_json = ?, system_status = ?,
                        flagged_checks_json = ?, lifecycle = 'Not reviewed', last_note = NULL,
                        repeat_decision = NULL, rerun_record_json = NULL, rerun_at = NULL
                    WHERE record_id = ? AND user_id = ?
                    """,
                    (record_json, record_json, system_status, flagged_json, record_id, user_id),
                )
                self._conn.execute(
                    "UPDATE review_events SET undone = 1 "
                    "WHERE record_id = ? AND event_type IN ('edit', 'repeat_decision')",
                    (record_id,),
                )
            self._conn.execute(
                """
                INSERT INTO review_events (
                    record_id, run_id, user_id, event_type, field_name,
                    old_value_json, new_value_json, undone, note, created_at
                )
                SELECT ?, run_id, ?, 'rerun_resolved', NULL, ?, ?, 0, ?, ?
                FROM review_records WHERE record_id = ?
                """,
                (record_id, user_id, old_value_json, new_value_json, note, now_iso, record_id),
            )
        return self.get_review_record(record_id, user_id)

    def delete_file_review_records(self, run_id: str, file_id: str, user_id: str) -> None:
        """Delete review records and events for one file inside a user-owned run."""
        with self._write_txn():
            self._conn.execute(
                """
                DELETE FROM review_events
                WHERE record_id IN (
                    SELECT record_id FROM review_records
                    WHERE run_id = ? AND file_id = ? AND user_id = ?
                )
                """,
                (run_id, file_id, user_id),
            )
            self._conn.execute(
                "DELETE FROM review_records WHERE run_id = ? AND file_id = ? AND user_id = ?",
                (run_id, file_id, user_id),
            )

    def list_user_review_records_with_runs(
        self,
        user_id: str,
        *,
        status_filter: str | None = None,
        lifecycle_filter: str | None = None,
        run_id: str | None = None,
        like_tokens: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        """Return review records owned by user_id joined with parent run metadata, with optional SQL pre-filters."""
        clauses = ["rr.user_id = ?"]
        params: list[Any] = [user_id]
        if status_filter is not None:
            clauses.append("rr.system_status = ?")
            params.append(status_filter)
        if lifecycle_filter is not None:
            clauses.append("rr.lifecycle = ?")
            params.append(lifecycle_filter)
        if run_id is not None:
            clauses.append("rr.run_id = ?")
            params.append(run_id)
        for token in like_tokens:
            escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pat = f"%{escaped}%"
            clauses.append(
                "(LOWER(rr.file_name) LIKE ? ESCAPE '\\' OR LOWER(rr.run_id) LIKE ? ESCAPE '\\' OR LOWER(rr.current_record_json) LIKE ? ESCAPE '\\')"
            )
            params.extend((pat, pat, pat))
        where_sql = " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT rr.record_id, rr.run_id, rr.file_id, rr.file_name, rr.page_from, rr.page_to,
                       rr.current_record_json, rr.system_status, rr.lifecycle, rr.flagged_checks_json,
                       rr.updated_at, ar.created_at, ar.status
                FROM review_records rr
                JOIN app_runs ar ON ar.run_id = rr.run_id AND ar.user_id = rr.user_id
                WHERE {where_sql}
                ORDER BY rr.updated_at DESC, rr.seq ASC
                """,
                params,
            ).fetchall()
        return [
            {
                "record_id": str(r[0]),
                "run_id": str(r[1]),
                "file_id": str(r[2]),
                "file_name": str(r[3]),
                "page_from": int(r[4]),
                "page_to": int(r[5]),
                "current_record": json.loads(str(r[6])),
                "system_status": str(r[7]),
                "lifecycle": str(r[8]),
                "flagged_checks": json.loads(str(r[9])),
                "updated_at": str(r[10]),
                "run_created_at": str(r[11]),
                "run_status": str(r[12]),
            }
            for r in rows
        ]

    def get_user_preferences(self, user_id: str) -> dict[str, Any]:
        """Return per-user display preferences with defaults."""
        with self._lock:
            row = self._conn.execute(
                "SELECT text_size, theme, high_contrast FROM user_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            return {"text_size": "small", "theme": "light", "high_contrast": False}
        raw_size = str(row[0])
        return {
            "text_size": raw_size if raw_size == "small" else "small",
            "theme": str(row[1]) if str(row[1]) in ("light", "dark") else "light",
            "high_contrast": bool(row[2]),
        }

    def set_user_preferences(
        self,
        user_id: str,
        *,
        text_size: str,
        theme: str,
        high_contrast: bool,
    ) -> None:
        """Persist per-user display preferences."""
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            self._conn.execute(
                """
                INSERT OR REPLACE INTO user_preferences (user_id, text_size, theme, high_contrast, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, text_size, theme, 1 if high_contrast else 0, now_iso),
            )

    def get_app_preferences(self) -> dict[str, Any]:
        """Return stored model profile, default run budget, and monthly limit."""
        with self._lock:
            row = self._conn.execute(
                "SELECT model_profile, default_run_budget_usd, monthly_limit_usd FROM app_preferences WHERE id = 1"
            ).fetchone()
        if row is None:
            return {"model_profile": None, "default_run_budget_usd": None, "monthly_limit_usd": None}
        return {
            "model_profile": str(row[0]) if row[0] is not None else None,
            "default_run_budget_usd": float(row[1]) if row[1] is not None else None,
            "monthly_limit_usd": float(row[2]) if row[2] is not None else None,
        }

    def set_app_preferences(
        self,
        *,
        model_profile: str | None,
        default_run_budget_usd: float | None,
        monthly_limit_usd: float | None,
    ) -> None:
        """Persist model profile, default run budget, and monthly limit."""
        now_iso = datetime.now(UTC).isoformat()
        with self._write_txn():
            self._conn.execute(
                """
                INSERT OR REPLACE INTO app_preferences
                (id, model_profile, default_run_budget_usd, monthly_limit_usd, updated_at)
                VALUES (1, ?, ?, ?, ?)
                """,
                (model_profile, default_run_budget_usd, monthly_limit_usd, now_iso),
            )

    def has_running_run_for_user(self, user_id: str) -> bool:
        """Return True if any run owned by user_id is currently 'running'."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM app_runs WHERE user_id = ? AND status = 'running' LIMIT 1",
                (user_id,),
            ).fetchone()
            return row is not None

    def list_user_run_ids(self, user_id: str) -> list[str]:
        """Return all run_ids owned by user_id."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT run_id FROM app_runs WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def list_user_orphan_batch_ids(self, user_id: str) -> list[str]:
        """Return batch_ids owned by user_id that have no remaining app_runs."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT ub.batch_id FROM upload_batches ub
                WHERE ub.user_id = ?
                  AND NOT EXISTS (SELECT 1 FROM app_runs ar WHERE ar.batch_id = ub.batch_id)
                """,
                (user_id,),
            ).fetchall()
        return [str(r[0]) for r in rows]

    def delete_batch_rows(self, batch_id: str, user_id: str) -> None:
        """Delete batch_lists, batch_files, and upload_batches rows for a user-owned batch."""
        with self._write_txn():
            self._conn.execute("DELETE FROM batch_lists WHERE batch_id = ? AND user_id = ?", (batch_id, user_id))
            self._conn.execute("DELETE FROM batch_files WHERE batch_id = ? AND user_id = ?", (batch_id, user_id))
            self._conn.execute("DELETE FROM upload_batches WHERE batch_id = ? AND user_id = ?", (batch_id, user_id))

    def get_quality_records_and_edits(
        self,
        user_id: str,
        *,
        since_iso: str | None = None,
    ) -> tuple[list[dict[str, Any]], set[str]]:
        """Return (review_records, edited_record_ids) for user_id filtered by optional since_iso."""
        with self._lock:
            if since_iso is not None:
                rec_rows = self._conn.execute(
                    """
                    SELECT rr.record_id, rr.system_status, rr.lifecycle, ar.created_at
                    FROM review_records rr
                    JOIN app_runs ar ON ar.run_id = rr.run_id AND ar.user_id = rr.user_id
                    WHERE rr.user_id = ? AND ar.created_at >= ?
                    """,
                    (user_id, since_iso),
                ).fetchall()
            else:
                rec_rows = self._conn.execute(
                    """
                    SELECT rr.record_id, rr.system_status, rr.lifecycle, ar.created_at
                    FROM review_records rr
                    JOIN app_runs ar ON ar.run_id = rr.run_id AND ar.user_id = rr.user_id
                    WHERE rr.user_id = ?
                    """,
                    (user_id,),
                ).fetchall()
            ev_rows = self._conn.execute(
                """
                SELECT DISTINCT record_id FROM review_events
                WHERE user_id = ? AND event_type = 'edit' AND undone = 0
                """,
                (user_id,),
            ).fetchall()
        records = [
            {
                "record_id": str(r[0]),
                "system_status": str(r[1]),
                "lifecycle": str(r[2]),
                "run_created_at": str(r[3]),
            }
            for r in rec_rows
        ]
        edited_ids = {str(r[0]) for r in ev_rows}
        return records, edited_ids

    def get_run(self, run_id: str, user_id: str) -> dict[str, Any] | None:
        """Return run metadata and snapshot file list if owned by user_id, else None."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT run_id, user_id, batch_id, status, message,
                       model_name, prompt_version, context_size, has_list, budget_usd,
                       created_at, updated_at
                FROM app_runs
                WHERE run_id = ? AND user_id = ?
                """,
                (run_id, user_id),
            ).fetchone()
            if row is None:
                return None
            file_rows = self._conn.execute(
                """
                SELECT seq, file_id, display_name, rel_input_path, sha256
                FROM run_files
                WHERE run_id = ?
                ORDER BY seq ASC
                """,
                (run_id,),
            ).fetchall()
        return {
            "run_id": str(row[0]),
            "user_id": str(row[1]),
            "batch_id": str(row[2]),
            "status": str(row[3]),
            "message": str(row[4]),
            "model_name": str(row[5]),
            "prompt_version": str(row[6]),
            "context_size": int(row[7]) if row[7] is not None else None,
            "has_list": bool(row[8]),
            "budget_usd": float(row[9]) if row[9] is not None else None,
            "created_at": str(row[10]),
            "updated_at": str(row[11]),
            "files": [
                {
                    "seq": int(fr[0]),
                    "file_id": str(fr[1]),
                    "name": str(fr[2]),
                    "rel_input_path": str(fr[3]),
                    "sha256": str(fr[4]),
                }
                for fr in file_rows
            ],
        }

    def get_run_file(self, run_id: str, file_id: str, user_id: str) -> dict[str, Any] | None:
        """Return metadata for one file in a user-owned run, or None if not found/owned."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT rf.seq, rf.file_id, rf.display_name, rf.rel_input_path, rf.sha256
                FROM run_files rf
                JOIN app_runs ar ON ar.run_id = rf.run_id
                WHERE rf.run_id = ? AND rf.file_id = ? AND ar.user_id = ?
                """,
                (run_id, file_id, user_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "seq": int(row[0]),
            "file_id": str(row[1]),
            "name": str(row[2]),
            "rel_input_path": str(row[3]),
            "sha256": str(row[4]),
        }

    def _row_to_review_record(self, row: tuple[Any, ...]) -> dict[str, Any]:
        return {
            "record_id": str(row[0]),
            "run_id": str(row[1]),
            "user_id": str(row[2]),
            "unit_key": str(row[3]),
            "seq": int(row[4]),
            "file_id": str(row[5]),
            "file_name": str(row[6]),
            "page_from": int(row[7]),
            "page_to": int(row[8]),
            "original_record_json": str(row[9]),
            "current_record_json": str(row[10]),
            "system_status": str(row[11]),
            "lifecycle": str(row[12]),
            "version": int(row[13]),
            "flagged_checks_json": str(row[14]),
            "rerun_conflict": row[15] == RERUN_CONFLICT,
            "rerun_removed": row[15] == RERUN_REMOVED,
            "rerun_record_json": str(row[16]) if row[16] is not None else None,
            "rerun_at": str(row[17]) if row[17] is not None else None,
            "last_note": str(row[18]) if row[18] is not None else None,
            "updated_by": str(row[19]),
            "updated_at": str(row[20]),
            "repeat_decision": str(row[21]) if len(row) > 21 and row[21] is not None else None,
        }

    def list_review_records(self, run_id: str, user_id: str) -> list[dict[str, Any]]:
        """List all review_records for a user-owned run ordered by sequence."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT record_id, run_id, user_id, unit_key, seq, file_id, file_name,
                       page_from, page_to, original_record_json, current_record_json,
                       system_status, lifecycle, version, flagged_checks_json,
                       rerun_conflict, rerun_record_json, rerun_at, last_note,
                       updated_by, updated_at, repeat_decision
                FROM review_records
                WHERE run_id = ? AND user_id = ?
                ORDER BY seq ASC, page_from ASC, record_id ASC
                """,
                (run_id, user_id),
            ).fetchall()
        return [self._row_to_review_record(r) for r in rows]

    def get_review_record(self, record_id: str, user_id: str) -> dict[str, Any] | None:
        """Return one review_record row if owned by user_id, else None."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT record_id, run_id, user_id, unit_key, seq, file_id, file_name,
                       page_from, page_to, original_record_json, current_record_json,
                       system_status, lifecycle, version, flagged_checks_json,
                       rerun_conflict, rerun_record_json, rerun_at, last_note,
                       updated_by, updated_at, repeat_decision
                FROM review_records
                WHERE record_id = ? AND user_id = ?
                """,
                (record_id, user_id),
            ).fetchone()
        return self._row_to_review_record(row) if row is not None else None

    def _has_human_work(self, record_id: str, user_id: str) -> bool:
        """True when a person edited, noted or decided this row. Opening it alone does not count."""
        row = self._conn.execute(
            """
            SELECT lifecycle, version, last_note, repeat_decision
            FROM review_records WHERE record_id = ? AND user_id = ?
            """,
            (record_id, user_id),
        ).fetchone()
        if row is None:
            return False
        lifecycle, version, note, decision = row
        if note is not None or decision is not None or lifecycle not in ("Not reviewed", "In review"):
            return True
        events = self._conn.execute(
            "SELECT event_type, note FROM review_events WHERE record_id = ?", (record_id,)
        ).fetchall()
        if not events:
            return lifecycle != "Not reviewed" or int(version) > 1
        return any(
            kind != "rerun_flagged" and not (kind == "lifecycle" and text == OPENED_NOTE) for kind, text in events
        )

    def upsert_synced_review_record(
        self,
        *,
        record_id: str,
        run_id: str,
        user_id: str,
        unit_key: str,
        seq: int,
        file_id: str,
        file_name: str,
        page_from: int,
        page_to: int,
        record_json: str,
        system_status: str,
        flagged_checks_json: str,
        now_iso: str,
    ) -> None:
        """Insert a review record, take a newer result, or flag a rerun conflict if a person worked on the row."""
        with self._write_txn():
            existing = self._conn.execute(
                """
                SELECT original_record_json, lifecycle, version, rerun_record_json, rerun_conflict
                FROM review_records
                WHERE record_id = ? AND user_id = ?
                """,
                (record_id, user_id),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO review_records (
                        record_id, run_id, user_id, unit_key, seq, file_id, file_name,
                        page_from, page_to, original_record_json, current_record_json,
                        system_status, lifecycle, version, flagged_checks_json,
                        rerun_conflict, rerun_record_json, rerun_at, last_note,
                        updated_by, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Not reviewed', 1, ?, 0, NULL, NULL, NULL, ?, ?)
                    """,
                    (
                        record_id, run_id, user_id, unit_key, seq, file_id, file_name,
                        page_from, page_to, record_json, record_json,
                        system_status, flagged_checks_json, user_id, now_iso,
                    ),
                )
                return

            # Nothing new for this row: results and review pages sync on every read
            if existing[0] == record_json and existing[3] is None:
                return

            orig_json, lifecycle, version, prev_rerun_json = (
                str(existing[0]),
                str(existing[1]),
                int(existing[2]),
                existing[3],
            )
            same_result = _without_file_id(orig_json) == _without_file_id(record_json)
            if not self._has_human_work(record_id, user_id):
                if orig_json != record_json:
                    # An opened page holds the old version number, so a changed result must move it on.
                    step = 1 if version > 1 or lifecycle != "Not reviewed" else 0
                    self._conn.execute(
                        """
                        UPDATE review_records
                        SET original_record_json = ?, current_record_json = ?,
                            system_status = ?, flagged_checks_json = ?,
                            rerun_conflict = 0, rerun_record_json = NULL,
                            version = version + ?, updated_at = ?
                        WHERE record_id = ? AND user_id = ?
                        """,
                        (
                            record_json, record_json, system_status, flagged_checks_json,
                            0 if same_result else step, now_iso, record_id, user_id,
                        ),
                    )
                return
            if same_result:
                if prev_rerun_json is not None:  # the run produces the reviewed result again
                    self._conn.execute(
                        "UPDATE review_records SET rerun_conflict = 0, rerun_record_json = NULL "
                        "WHERE record_id = ? AND user_id = ?",
                        (record_id, user_id),
                    )
                return

            if orig_json != record_json and prev_rerun_json != record_json:
                self._conn.execute(
                    """
                    UPDATE review_records
                    SET rerun_conflict = 1, rerun_record_json = ?, rerun_at = ?
                    WHERE record_id = ? AND user_id = ?
                    """,
                    (record_json, now_iso, record_id, user_id),
                )
                self._conn.execute(
                    """
                    INSERT INTO review_events (
                        record_id, run_id, user_id, event_type, field_name,
                        old_value_json, new_value_json, undone, note, created_at
                    ) VALUES (?, ?, ?, 'rerun_flagged', NULL, ?, ?, 0, 'Rerun produced new model output; human edits kept', ?)
                    """,
                    (record_id, run_id, user_id, orig_json, record_json, now_iso),
                )

    def prune_stale_review_records(self, run_id: str, user_id: str, keep_ids: set[str], now_iso: str) -> None:
        """Deal with rows of a run that its current output no longer has.

        A row nobody worked on is removed. A row with human work is kept and marked as a re-run conflict, with
        the JSON text "null" as its newer result so the person's answer to it is remembered.
        """
        with self._write_txn():
            rows = self._conn.execute(
                """
                SELECT record_id, rerun_conflict, rerun_record_json, original_record_json
                FROM review_records
                WHERE run_id = ? AND user_id = ?
                """,
                (run_id, user_id),
            ).fetchall()
            for record_id, conflict, rerun_json, orig_json in rows:
                if record_id in keep_ids:
                    continue
                if not self._has_human_work(record_id, user_id):
                    self._conn.execute(
                        "DELETE FROM review_records WHERE record_id = ? AND user_id = ?", (record_id, user_id)
                    )
                elif rerun_json != "null":
                    self._conn.execute(
                        """
                        UPDATE review_records SET rerun_conflict = 1, rerun_record_json = 'null', rerun_at = ?
                        WHERE record_id = ? AND user_id = ?
                        """,
                        (now_iso, record_id, user_id),
                    )
                    if conflict == RERUN_CONFLICT:
                        continue
                    self._conn.execute(
                        """
                        INSERT INTO review_events (
                            record_id, run_id, user_id, event_type, field_name,
                            old_value_json, new_value_json, undone, note, created_at
                        ) VALUES (?, ?, ?, 'rerun_flagged', NULL, ?, NULL, 0, ?, ?)
                        """,
                        (record_id, run_id, user_id, orig_json, "A re-run no longer produced this row; human edits kept", now_iso),
                    )

    def update_review_record_cas(
        self,
        *,
        record_id: str,
        user_id: str,
        expected_version: int,
        current_record_json: str,
        lifecycle: str,
        flagged_checks_json: str,
        last_note: str | None,
        now_iso: str,
        event_type: str,
        field_name: str | None = None,
        old_value_json: str | None = None,
        new_value_json: str | None = None,
        note: str | None = None,
        mark_undone_event_id: int | None = None,
        update_repeat_decision: bool = False,
        repeat_decision: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically update a review record if version matches; returns updated row or None on conflict."""
        with self._write_txn():
            if update_repeat_decision:
                cur = self._conn.execute(
                    """
                    UPDATE review_records
                    SET current_record_json = ?,
                        lifecycle = ?,
                        version = version + 1,
                        flagged_checks_json = ?,
                        last_note = ?,
                        updated_by = ?,
                        updated_at = ?,
                        repeat_decision = ?
                    WHERE record_id = ? AND user_id = ? AND version = ?
                    """,
                    (
                        current_record_json,
                        lifecycle,
                        flagged_checks_json,
                        last_note,
                        user_id,
                        now_iso,
                        repeat_decision,
                        record_id,
                        user_id,
                        expected_version,
                    ),
                )
            else:
                cur = self._conn.execute(
                    """
                    UPDATE review_records
                    SET current_record_json = ?,
                        lifecycle = ?,
                        version = version + 1,
                        flagged_checks_json = ?,
                        last_note = ?,
                        updated_by = ?,
                        updated_at = ?
                    WHERE record_id = ? AND user_id = ? AND version = ?
                    """,
                    (
                        current_record_json,
                        lifecycle,
                        flagged_checks_json,
                        last_note,
                        user_id,
                        now_iso,
                        record_id,
                        user_id,
                        expected_version,
                    ),
                )
            if cur.rowcount == 0:
                return None
            if mark_undone_event_id is not None:
                self._conn.execute(
                    "UPDATE review_events SET undone = 1 WHERE event_id = ? AND record_id = ?",
                    (mark_undone_event_id, record_id),
                )
            self._conn.execute(
                """
                INSERT INTO review_events (
                    record_id, run_id, user_id, event_type, field_name,
                    old_value_json, new_value_json, undone, note, created_at
                )
                SELECT ?, run_id, ?, ?, ?, ?, ?, 0, ?, ?
                FROM review_records WHERE record_id = ?
                """,
                (
                    record_id,
                    user_id,
                    event_type,
                    field_name,
                    old_value_json,
                    new_value_json,
                    note,
                    now_iso,
                    record_id,
                ),
            )
        return self.get_review_record(record_id, user_id)

    def list_review_events(self, record_id: str, user_id: str) -> list[dict[str, Any]]:
        """List audit events for a user-owned review record in chronological order."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT re.event_id, re.record_id, re.run_id, re.user_id, re.event_type,
                       re.field_name, re.old_value_json, re.new_value_json, re.undone,
                       re.note, re.created_at
                FROM review_events re
                JOIN review_records rr ON rr.record_id = re.record_id
                WHERE re.record_id = ? AND rr.user_id = ?
                ORDER BY re.event_id ASC
                """,
                (record_id, user_id),
            ).fetchall()
        return [
            {
                "event_id": int(r[0]),
                "record_id": str(r[1]),
                "run_id": str(r[2]),
                "user_id": str(r[3]),
                "event_type": str(r[4]),
                "field_name": str(r[5]) if r[5] is not None else None,
                "old_value": json.loads(str(r[6])) if r[6] is not None else None,
                "new_value": json.loads(str(r[7])) if r[7] is not None else None,
                "undone": bool(r[8]),
                "note": str(r[9]) if r[9] is not None else None,
                "created_at": str(r[10]),
            }
            for r in rows
        ]

    def latest_undoable_edit_event(self, record_id: str, user_id: str) -> dict[str, Any] | None:
        """Return the most recent non-undone edit or repeat_decision event for record_id, or None."""
        with self._lock:
            row = self._conn.execute(
                """
                SELECT re.event_id, re.field_name, re.old_value_json, re.new_value_json, re.event_type
                FROM review_events re
                JOIN review_records rr ON rr.record_id = re.record_id
                WHERE re.record_id = ? AND rr.user_id = ?
                  AND re.event_type IN ('edit', 'repeat_decision') AND re.undone = 0
                ORDER BY re.event_id DESC
                LIMIT 1
                """,
                (record_id, user_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "event_id": int(row[0]),
            "field_name": str(row[1]) if row[1] is not None else "",
            "old_value": json.loads(str(row[2])) if row[2] is not None else None,
            "new_value": json.loads(str(row[3])) if row[3] is not None else None,
            "event_type": str(row[4]),
        }
