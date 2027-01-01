"""The archive interface, and a mock archive kept in SQLite.

Another system is plugged in by implementing `Archive`. The mock starts each owner with the made-up seed
in reference/mock_archive.json and keeps that owner's entries apart from everyone else's.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from ..reference.base import DEFAULT_REFERENCE_DIR
from .models import Company, Document, Product, Snapshot

COMPANY, PRODUCT, DOCUMENT = "company", "product", "document"
_PREFIXES = {COMPANY: "C", PRODUCT: "P", DOCUMENT: "D"}
_ID_DIGITS = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_items (
    owner TEXT NOT NULL, kind TEXT NOT NULL, item_id TEXT NOT NULL, data_json TEXT NOT NULL,
    PRIMARY KEY (owner, kind, item_id)
);
CREATE TABLE IF NOT EXISTS archive_owners (owner TEXT PRIMARY KEY, change INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS archive_filings (
    owner TEXT NOT NULL, record_id TEXT NOT NULL, filing_json TEXT NOT NULL,
    PRIMARY KEY (owner, record_id)
);
"""


class ArchiveChangedError(Exception):
    """The archive changed, or the record was filed, between preparing and writing."""


@dataclass
class Filing:
    """What was done for one record after a person approved it."""

    record_id: str
    action: str
    document_id: str
    product_id: str
    company_ids: list[str] = field(default_factory=list)
    created_ids: list[str] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    verified: bool = False
    filed_by: str = ""
    filed_at: str = ""


class Archive(Protocol):
    """What referencing, matching and record creation need from a system of records."""

    def snapshot(self, owner: str) -> Snapshot:
        """Everything the owner can see."""
        ...

    def new_id(self, snapshot: Snapshot, kind: str) -> str:
        """The next free ID of a kind."""
        ...

    def write(self, owner: str, items: list[Company | Product | Document], filing: Filing, change: int) -> None:
        """Store items and the filing together, only if the archive is still at `change`."""
        ...

    def save_checks(self, owner: str, filing: Filing) -> None:
        """Store the result of checking a filing."""
        ...

    def filings(self, owner: str) -> dict[str, Filing]:
        """The owner's filings by record ID."""
        ...


def _key(item: Company | Product | Document) -> tuple[str, str]:
    if isinstance(item, Company):
        return COMPANY, item.company_id
    if isinstance(item, Product):
        return PRODUCT, item.product_id
    return DOCUMENT, item.document_id


class MockArchive:
    """A made-up archive in one SQLite file."""

    def __init__(self, db_path: Path, seed_path: Path = DEFAULT_REFERENCE_DIR / "mock_archive.json") -> None:
        self.db_path = db_path
        self.seed_path = seed_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        try:
            conn.executescript(_SCHEMA)
        finally:
            conn.close()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """One connection, one write transaction: committed on success, rolled back on any error."""
        conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        try:
            conn.execute("PRAGMA secure_delete=ON")
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    def _seed(self, conn: sqlite3.Connection, owner: str) -> int:
        row = conn.execute("SELECT change FROM archive_owners WHERE owner = ?", (owner,)).fetchone()
        if row is not None:
            return int(row[0])
        seed = json.loads(self.seed_path.read_text(encoding="utf-8"))
        for section, model in (("companies", Company), ("products", Product), ("documents", Document)):
            for data in seed[section]:
                self._put(conn, owner, model.from_dict(data))
        conn.execute("INSERT INTO archive_owners (owner, change) VALUES (?, 0)", (owner,))
        return 0

    @staticmethod
    def _put(conn: sqlite3.Connection, owner: str, item: Company | Product | Document) -> None:
        kind, item_id = _key(item)
        conn.execute(
            "INSERT OR REPLACE INTO archive_items (owner, kind, item_id, data_json) VALUES (?, ?, ?, ?)",
            (owner, kind, item_id, json.dumps(item.to_dict())),
        )

    def snapshot(self, owner: str) -> Snapshot:
        with self._connect() as conn:
            change = self._seed(conn, owner)
            rows = conn.execute(
                "SELECT kind, data_json FROM archive_items WHERE owner = ? ORDER BY item_id", (owner,)
            ).fetchall()
        by_kind: dict[str, list[dict[str, Any]]] = {COMPANY: [], PRODUCT: [], DOCUMENT: []}
        for kind, data in rows:
            by_kind[kind].append(json.loads(data))
        return Snapshot(
            companies={d["company_id"]: Company.from_dict(d) for d in by_kind[COMPANY]},
            products={d["product_id"]: Product.from_dict(d) for d in by_kind[PRODUCT]},
            documents={d["document_id"]: Document.from_dict(d) for d in by_kind[DOCUMENT]},
            change=change,
        )

    def new_id(self, snapshot: Snapshot, kind: str) -> str:
        existing = {COMPANY: snapshot.companies, PRODUCT: snapshot.products, DOCUMENT: snapshot.documents}[kind]
        highest = max((int(i.split("-")[1]) for i in existing), default=0)
        return f"{_PREFIXES[kind]}-{highest + 1:0{_ID_DIGITS}d}"

    def write(self, owner: str, items: list[Company | Product | Document], filing: Filing, change: int) -> None:
        with self._connect() as conn:
            if self._seed(conn, owner) != change:
                raise ArchiveChangedError("The archive changed. Prepare the record again.")
            filing.filed_at = datetime.now(UTC).isoformat(timespec="seconds")
            try:
                conn.execute(
                    "INSERT INTO archive_filings (owner, record_id, filing_json) VALUES (?, ?, ?)",
                    (owner, filing.record_id, json.dumps(filing.__dict__)),
                )
            except sqlite3.IntegrityError as exc:
                raise ArchiveChangedError("This record is already filed.") from exc
            for item in items:
                self._put(conn, owner, item)
            conn.execute("UPDATE archive_owners SET change = change + 1 WHERE owner = ?", (owner,))

    def save_checks(self, owner: str, filing: Filing) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE archive_filings SET filing_json = ? WHERE owner = ? AND record_id = ?",
                (json.dumps(filing.__dict__), owner, filing.record_id),
            )

    def filings(self, owner: str) -> dict[str, Filing]:
        with self._connect() as conn:
            rows = conn.execute("SELECT filing_json FROM archive_filings WHERE owner = ?", (owner,)).fetchall()
        return {f.record_id: f for f in (Filing(**json.loads(row[0])) for row in rows)}

    def load(self, owner: str, items: list[Company | Product | Document]) -> None:
        """Replace everything an owner has with `items`. Their filings are removed too."""
        self.delete_owner(owner)
        with self._connect() as conn:
            for item in items:
                self._put(conn, owner, item)
            conn.execute("INSERT INTO archive_owners (owner, change) VALUES (?, 0)", (owner,))

    def delete_owner(self, owner: str) -> None:
        """Remove everything an owner added. The next visit starts from the seed again."""
        with self._connect() as conn:
            for table in ("archive_items", "archive_owners", "archive_filings"):
                conn.execute(f"DELETE FROM {table} WHERE owner = ?", (owner,))
