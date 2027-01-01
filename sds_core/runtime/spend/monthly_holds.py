"""Monthly limit across parallel runs: estimated spend of calls in flight, shared through a file beside the ledger.

One run counts its own calls in flight (RunSpendTracker). Two runs at once (two A2A tasks, or the app and the
command line) would otherwise each pass the monthly check before either call is recorded. Each call holds its
estimate here, checked and written under the ledger lock, until the call is recorded.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from ...reference.base import DEFAULT_REFERENCE_DIR, _load_cached
from ..atomic_io import atomic_write_json
from ..models.base import _logger
from .budget import BudgetExceededError, MonthlyLedgerError
from .monthly_ledger import (
    _ledger_lock,
    _read_rows_unlocked,
    _sum_month_rows,
    current_local_month,
)


def _hold_seconds() -> float:
    def _parse(data: dict[str, Any], path: Any) -> float:
        value = data.get("spend_hold_seconds")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{path}: spend_hold_seconds must be a number above 0")
        return float(value)

    return _load_cached(DEFAULT_REFERENCE_DIR, "run_settings.json", _parse, cache_tag="spend_hold")


class MonthlyHolds:
    """The holds of one run; every thread of the run has at most one hold at a time."""

    def __init__(self, ledger_path: Path, limit_usd: float) -> None:
        self._ledger_path = Path(ledger_path)
        self._path = self._ledger_path.with_name(f"{self._ledger_path.name}.holds.json")
        self._limit_usd = limit_usd
        self._run = secrets.token_hex(8)

    def _key(self) -> str:
        return f"{self._run}:{threading.get_ident()}"

    def _read(self) -> dict[str, dict[str, float]]:
        """Holds that have not expired (a crashed process leaves its holds behind)."""
        if not self._path.is_file():
            return {}
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            oldest = time.time() - _hold_seconds()
            return {k: v for k, v in saved.items() if float(v["at"]) >= oldest}
        except (json.JSONDecodeError, AttributeError, KeyError, TypeError, ValueError) as exc:
            raise MonthlyLedgerError(f"Monthly spend holds file is unreadable: {self._path}: {exc}") from exc

    def take(self, *, own_usd: float, held_usd: float, in_flight_usd: float) -> None:
        """Hold held_usd for this thread, or raise BudgetExceededError when other runs leave no room."""
        try:
            with _ledger_lock(self._ledger_path):
                rows = _read_rows_unlocked(self._ledger_path)
                spent = float(_sum_month_rows(rows, current_local_month())["spend_usd"])
                holds = self._read()
                others = sum(float(v["usd"]) for k, v in holds.items() if not k.startswith(f"{self._run}:"))
                if others and spent + in_flight_usd + others + own_usd > self._limit_usd:
                    raise BudgetExceededError(spent_usd=spent, budget_usd=self._limit_usd, estimated_next_usd=own_usd)
                holds[self._key()] = {"usd": held_usd, "at": time.time()}
                atomic_write_json(self._path, holds)
        except OSError as exc:
            raise MonthlyLedgerError(f"Monthly spend holds cannot be written: {exc}") from exc

    def release(self) -> None:
        """Drop this thread's hold. A failure is logged: the hold then expires by itself."""
        try:
            with _ledger_lock(self._ledger_path):
                holds = self._read()
                if holds.pop(self._key(), None) is not None:
                    atomic_write_json(self._path, holds)
        except (OSError, MonthlyLedgerError) as exc:
            _logger.warning("Could not release a monthly spend hold in %s: %s", self._path, exc)
