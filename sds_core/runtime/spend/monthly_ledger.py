"""Cross-process local monthly spend ledger and SDS_MONTHLY_LIMIT_USD enforcement."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from ...reference.base import _REPO_ROOT
from ..models.base import _DEFAULT_ENV_PATH, _logger, _read_dotenv_values
from ..tokens import estimate_prompt_tokens
from .budget import (
    DEFAULT_ESTIMATE_OUTPUT_AND_THINKING_TOKENS,
    BudgetExceededError,
    MonthlyLedgerError,
    compute_call_costs,
    load_model_pricing_rates,
    usd_to_inr,
    validate_budget_usd,
)

if os.name == "nt":
    import msvcrt
else:
    import fcntl

DEFAULT_MONTHLY_LEDGER_PATH = _REPO_ROOT / "data" / "monthly_spend.jsonl"
_THREAD_LOCK = threading.Lock()
_LOCK_TIMEOUT_SECONDS = 10.0


def resolve_monthly_ledger_path(
    explicit_path: str | Path | None = None,
    *,
    allow_test_host: bool = False,
) -> Path:
    """Resolve the monthly ledger JSONL path from explicit path, SDS_MONTHLY_LEDGER_PATH, or data/."""
    _ = allow_test_host
    if explicit_path is not None:
        return Path(explicit_path)
    env_val = os.environ.get("SDS_MONTHLY_LEDGER_PATH", "").strip()
    if env_val:
        return Path(env_val)
    return DEFAULT_MONTHLY_LEDGER_PATH


def load_monthly_limit_usd(env_path: Path | None = None) -> float | None:
    """Load optional SDS_MONTHLY_LIMIT_USD from environment or .env and validate it (> 0)."""
    raw = os.environ.get("SDS_MONTHLY_LIMIT_USD")
    if raw is None:
        dotenv_vals = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, ("SDS_MONTHLY_LIMIT_USD",))
        raw = dotenv_vals.get("SDS_MONTHLY_LIMIT_USD", "")
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    try:
        parsed = float(cleaned)
    except ValueError as exc:
        raise ValueError(f"SDS_MONTHLY_LIMIT_USD must be a positive number, got {cleaned!r}") from exc
    return validate_budget_usd(parsed)


def resolve_effective_monthly_limit_usd(
    stored_limit_usd: float | None = None,
    *,
    env_path: Path | None = None,
) -> tuple[float | None, float | None, bool]:
    """Return (effective_limit_usd, env_limit_usd, capped_by_env) taking the lower of both when set."""
    env_limit = load_monthly_limit_usd(env_path)
    if env_limit is not None and stored_limit_usd is not None:
        if env_limit <= stored_limit_usd:
            return env_limit, env_limit, (env_limit < stored_limit_usd)
        return stored_limit_usd, env_limit, False
    if env_limit is not None:
        return env_limit, env_limit, False
    return stored_limit_usd, None, False


def current_local_month(now: datetime | None = None) -> str:
    """Return the current local calendar month as YYYY-MM."""
    dt = now if now is not None else datetime.now().astimezone()
    return dt.strftime("%Y-%m")


def _entry_local_month(row: dict[str, Any]) -> str:
    month_val = str(row.get("month") or "").strip()
    if len(month_val) == 7 and month_val[4] == "-":
        return month_val
    ts_raw = str(row.get("ts") or "").strip()
    if ts_raw:
        try:
            dt = datetime.fromisoformat(ts_raw)
            if dt.tzinfo is not None:
                dt = dt.astimezone()
            return dt.strftime("%Y-%m")
        except ValueError:
            pass
    return ""


def _entry_local_date(row: dict[str, Any]) -> str:
    ts_raw = str(row.get("ts") or "").strip()
    if ts_raw:
        try:
            dt = datetime.fromisoformat(ts_raw)
            if dt.tzinfo is not None:
                dt = dt.astimezone()
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            if len(ts_raw) >= 10:
                return ts_raw[:10]
    return ""


def _acquire_os_lock(fd: int) -> None:
    if os.name == "nt":
        deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
        while True:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX)


def _release_os_lock(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def _ledger_lock(ledger_path: Path) -> Iterator[None]:
    with _THREAD_LOCK:
        if ledger_path.exists() and ledger_path.is_dir():
            raise MonthlyLedgerError(f"Monthly ledger path is a directory: {ledger_path}")
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = ledger_path.with_name(f"{ledger_path.name}.lock")
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
            _acquire_os_lock(fd)
            try:
                yield
            finally:
                _release_os_lock(fd)
        finally:
            os.close(fd)


def _read_rows_unlocked(ledger_path: Path, *, skip_corrupt: bool = False) -> list[dict[str, Any]]:
    if not ledger_path.exists():
        return []
    if ledger_path.is_dir():
        raise MonthlyLedgerError(f"Monthly ledger path is a directory: {ledger_path}")
    text = ledger_path.read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            if skip_corrupt:
                _logger.warning("Skipping corrupt monthly ledger %s line %d: %s", ledger_path, line_no, exc)
                continue
            raise MonthlyLedgerError(f"Corrupt monthly ledger {ledger_path} line {line_no}: {exc}") from exc
        if not isinstance(obj, dict):
            if skip_corrupt:
                _logger.warning("Skipping corrupt monthly ledger %s line %d: expected JSON object", ledger_path, line_no)
                continue
            raise MonthlyLedgerError(f"Corrupt monthly ledger {ledger_path} line {line_no}: expected JSON object")
        rows.append(obj)
    return rows


def _sum_month_rows(
    rows: list[dict[str, Any]],
    target_month: str,
) -> dict[str, Any]:
    spend_usd = 0.0
    spend_inr = 0.0
    call_count = 0
    estimated_call_count = 0
    unknown_cost_call_count = 0
    max_out_and_thinking = DEFAULT_ESTIMATE_OUTPUT_AND_THINKING_TOKENS
    earliest_date: str | None = None

    for row in rows:
        d = _entry_local_date(row)
        if d and (earliest_date is None or d < earliest_date):
            earliest_date = d
        if _entry_local_month(row) != target_month:
            continue
        call_count += 1
        if row.get("estimated"):
            estimated_call_count += 1
        out_plus_think = int(row.get("completion_tokens") or 0) + int(row.get("thinking_tokens") or 0)
        max_out_and_thinking = max(max_out_and_thinking, out_plus_think)
        cu = row.get("cost_usd")
        ci = row.get("cost_inr")
        if isinstance(cu, (int, float)) and isinstance(ci, (int, float)):
            spend_usd += float(cu)
            spend_inr += float(ci)
        else:
            unknown_cost_call_count += 1

    return {
        "month": target_month,
        "spend_usd": spend_usd,
        "spend_inr": spend_inr,
        "call_count": call_count,
        "estimated_call_count": estimated_call_count,
        "unknown_cost_call_count": unknown_cost_call_count,
        "max_out_and_thinking": max_out_and_thinking,
        "recording_started_at": earliest_date,
    }


def check_monthly_limit_before_call(
    *,
    ledger_path: Path | None,
    model_name: str,
    messages: list[dict[str, Any]] | None = None,
    max_tokens: int | None = None,
    env_path: Path | None = None,
    limit_usd: float | None = None,
    in_flight_usd: float = 0.0,
) -> tuple[int, int]:
    """Enforce SDS_MONTHLY_LIMIT_USD or explicit limit_usd if set; return (est_in, est_out)."""
    est_in = estimate_prompt_tokens(messages) if messages is not None else 0
    est_out = DEFAULT_ESTIMATE_OUTPUT_AND_THINKING_TOKENS
    if isinstance(max_tokens, int) and 0 < max_tokens < est_out:
        est_out = max_tokens

    resolved_limit, _, _ = resolve_effective_monthly_limit_usd(limit_usd, env_path=env_path)
    if resolved_limit is None:
        return est_in, est_out

    rates = load_model_pricing_rates(model_name)
    if rates is None:
        raise ValueError(
            f"Model {model_name!r} has no listed price in reference/pricing.json; cannot enforce monthly limit"
        )
    if ledger_path is None:
        raise MonthlyLedgerError("Monthly spend ledger path is unavailable; cannot enforce monthly limit")

    try:
        with _ledger_lock(ledger_path):
            rows = _read_rows_unlocked(ledger_path)
            # Verify the ledger file can be opened for appending before making a paid call.
            with ledger_path.open("a", encoding="utf-8"):
                pass
    except MonthlyLedgerError:
        raise
    except OSError as exc:
        raise MonthlyLedgerError(f"Monthly spend ledger cannot be accessed: {exc}") from exc

    summary = _sum_month_rows(rows, current_local_month())
    est_out = max(est_out, int(summary["max_out_and_thinking"]))
    if isinstance(max_tokens, int) and 0 < max_tokens < est_out:
        est_out = max_tokens
    est_usd, _ = compute_call_costs(est_in, est_out, 0, rates)
    spent_usd = float(summary["spend_usd"])
    if est_usd is not None and (spent_usd >= resolved_limit or spent_usd + in_flight_usd + est_usd > resolved_limit):
        raise BudgetExceededError(
            spent_usd=spent_usd,
            budget_usd=resolved_limit,
            estimated_next_usd=est_usd,
        )
    return est_in, est_out


def record_hosted_call(
    *,
    ledger_path: Path | None,
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    thinking_tokens: int,
    estimated: bool,
    outcome: str,
    cached_tokens: int = 0,
    env_path: Path | None = None,
    limit_usd: float | None = None,
) -> None:
    """Append one hosted call entry (no prompt, reply, file name, or key) to the monthly ledger.

    cached_tokens is recorded only: the cost prices every input token at the full rate.
    """
    if ledger_path is None:
        return
    rates = load_model_pricing_rates(model_name)
    cost_usd, cost_inr = compute_call_costs(prompt_tokens, completion_tokens, thinking_tokens, rates)
    now = datetime.now().astimezone()
    entry = {
        "ts": now.isoformat(timespec="seconds"),
        "month": current_local_month(now),
        "model": model_name,
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": int(completion_tokens),
        "thinking_tokens": int(thinking_tokens),
        "cached_tokens": int(cached_tokens),
        "total_tokens": int(prompt_tokens) + int(completion_tokens) + int(thinking_tokens),
        "cost_usd": cost_usd,
        "cost_inr": cost_inr,
        "estimated": bool(estimated),
        "outcome": outcome,
    }
    try:
        with _ledger_lock(ledger_path):
            needs_leading_newline = False
            if ledger_path.exists() and ledger_path.stat().st_size > 0:
                with ledger_path.open("rb") as rfh:
                    rfh.seek(-1, os.SEEK_END)
                    needs_leading_newline = rfh.read(1) != b"\n"
            with ledger_path.open("a", encoding="utf-8") as fh:
                if needs_leading_newline:
                    fh.write("\n")
                fh.write(json.dumps(entry) + "\n")
                fh.flush()
    except (OSError, MonthlyLedgerError) as exc:
        effective_limit, _, _ = resolve_effective_monthly_limit_usd(limit_usd, env_path=env_path)
        if effective_limit is not None:
            raise MonthlyLedgerError(f"Failed to record call to monthly spend ledger: {exc}") from exc
        _logger.warning("Failed to record call to monthly spend ledger %s: %s", ledger_path, exc)


def read_monthly_spend_summary(
    ledger_path: Path | None = None,
    *,
    limit_usd: float | None = None,
    month: str | None = None,
    env_path: Path | None = None,
) -> dict[str, Any]:
    """Read current local month's spend summary for API/CLI reporting."""
    resolved_path = ledger_path if ledger_path is not None else resolve_monthly_ledger_path()
    resolved_limit, _, _ = resolve_effective_monthly_limit_usd(limit_usd, env_path=env_path)
    target_month = month or current_local_month()

    if resolved_path is None:
        rows: list[dict[str, Any]] = []
    else:
        try:
            with _ledger_lock(resolved_path):
                rows = _read_rows_unlocked(resolved_path, skip_corrupt=True)
        except OSError as exc:
            raise MonthlyLedgerError(f"Monthly spend ledger cannot be read: {exc}") from exc

    stats = _sum_month_rows(rows, target_month)
    call_count = int(stats["call_count"])
    est_count = int(stats["estimated_call_count"])
    est_share = round(est_count / call_count, 4) if call_count > 0 else 0.0
    return {
        "month": target_month,
        "month_timezone": "local",
        "spend_usd": round(float(stats["spend_usd"]), 6),
        "spend_inr": round(float(stats["spend_inr"]), 4),
        "limit_usd": resolved_limit,
        "limit_inr": round(usd_to_inr(resolved_limit), 4) if resolved_limit is not None else None,
        "call_count": call_count,
        "estimated_call_count": est_count,
        "estimated_share": est_share,
        "unknown_cost_call_count": int(stats["unknown_cost_call_count"]),
        "recording_started_at": stats["recording_started_at"],
        "note": "This is the tool's own estimate; your provider's bill is the reference.",
    }
