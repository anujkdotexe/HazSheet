"""Per-run USD/INR spend tracking, call-level usage ledger, and pre-call budget enforcement."""

from __future__ import annotations

import json
import math
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...eval.cost import load_pricing
from ...reference.base import DEFAULT_REFERENCE_DIR
from ..models.base import ModelResponse
from ..models.hosted_http import HostedHttpError
from ..tokens import estimate_prompt_tokens

_DEFAULT_PRICING_FILE = DEFAULT_REFERENCE_DIR / "pricing.json"

# Conservative per-call output + thinking token estimate used for pre-call budget checks
# and for calls that fail or time out without returning token usage.
DEFAULT_ESTIMATE_OUTPUT_AND_THINKING_TOKENS = 1500


class MonthlyLedgerError(RuntimeError):
    """Raised when the monthly spend ledger cannot be read or written while a limit is set."""


class BudgetExceededError(Exception):
    """Raised before a model call when estimated spend would exceed the run's budget."""

    def __init__(self, *, spent_usd: float, budget_usd: float, estimated_next_usd: float) -> None:
        super().__init__(
            f"Spending limit reached (${spent_usd:.6f} spent + ${estimated_next_usd:.6f} est > ${budget_usd:.6f})"
        )
        self.spent_usd = spent_usd
        self.budget_usd = budget_usd
        self.estimated_next_usd = estimated_next_usd


NO_CAP_DETAIL = "No spending cap: set a budget, or confirm explicitly that this hosted run has no cap."


def hosted_cli_refusal(*, confirm_paid: bool, budget_usd: float | None, no_cap: bool) -> str | None:
    """Why a command-line hosted run must not start, or None when it is confirmed and capped."""
    if not confirm_paid:
        return "Refused: --model hosted requires --confirm-paid."
    if budget_usd is None and not no_cap:
        return "Refused: --model hosted requires --budget-usd, or --no-cap to run without a limit."
    return None


def validate_budget_usd(budget_usd: Any) -> float | None:
    """Validate optional budget_usd: must be None or a finite number > 0 (never bool)."""
    if budget_usd is None:
        return None
    if isinstance(budget_usd, bool) or not isinstance(budget_usd, (int, float)):
        raise TypeError("budget_usd must be a positive number")
    val = float(budget_usd)
    if not math.isfinite(val) or val <= 0.0:
        raise ValueError("budget_usd must be greater than 0")
    return val


def load_model_pricing_rates(
    model_name: str,
    *,
    pricing_path: Path | None = None,
) -> dict[str, float] | None:
    """Return pricing rates and INR conversion factors for model_name, or None if unlisted."""
    pricing = load_pricing(pricing_path) if pricing_path is not None else load_pricing(_DEFAULT_PRICING_FILE)
    models_cfg = pricing.get("models") or {}
    entry = models_cfg.get(model_name)
    if not isinstance(entry, dict):
        return None
    if "input_usd_per_1m" not in entry or "output_usd_per_1m" not in entry:
        return None
    return {
        "input_usd_per_1m": float(entry["input_usd_per_1m"]),
        "output_usd_per_1m": float(entry["output_usd_per_1m"]),
        "inr_per_usd": float(pricing.get("inr_per_usd") or 85.0),
        "meter_correction": float(pricing.get("meter_correction") or 1.0),
    }


def usd_to_inr(usd: float, *, pricing_path: Path | None = None) -> float:
    """Convert a USD amount (such as a cap or already-corrected spend) to INR using reference/pricing.json."""
    pricing = load_pricing(pricing_path) if pricing_path is not None else load_pricing(_DEFAULT_PRICING_FILE)
    inr_per_usd = float(pricing.get("inr_per_usd") or 85.0)
    return usd * inr_per_usd


def compute_call_costs(
    prompt_tokens: int,
    completion_tokens: int,
    thinking_tokens: int,
    rates: dict[str, float] | None,
) -> tuple[float | None, float | None]:
    """Compute (usd, inr) for one call with thinking tokens billed at the output rate.

    Applies meter_correction (from reference/pricing.json, defaulting to 1.0) to USD spend
    and derives INR from that corrected USD figure so caps and displayed spend agree.
    """
    if rates is None:
        return None, None
    billed_out = completion_tokens + thinking_tokens
    meter_correction = float(rates.get("meter_correction") or 1.0)
    usd = (
        (prompt_tokens / 1_000_000.0) * rates["input_usd_per_1m"]
        + (billed_out / 1_000_000.0) * rates["output_usd_per_1m"]
    ) * meter_correction
    inr = usd * float(rates["inr_per_usd"])
    return usd, inr


def _read_usage_rows(usage_path: Path) -> list[Any] | None:
    if not usage_path.is_file():
        return None
    for attempt in range(10):
        try:
            text = usage_path.read_text(encoding="utf-8")
            break
        except PermissionError:
            if attempt >= 9:
                raise
            time.sleep(0.01)
    try:
        rows = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MonthlyLedgerError(
            f"Usage ledger file is corrupt or unreadable JSON: {usage_path}: {exc}"
        ) from exc
    return rows if isinstance(rows, list) else None


def _write_usage_rows(usage_path: Path, records: list[dict[str, Any]]) -> None:
    usage_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = usage_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    for attempt in range(15):
        try:
            os.replace(tmp_path, usage_path)
            return
        except PermissionError:
            if attempt >= 14:
                raise
            time.sleep(0.01)


def read_run_spend_status(
    run_dir: Path,
    *,
    model_name: str = "",
    pricing_path: Path | None = None,
) -> tuple[float | None, float | None, int]:
    """Sum (spend_usd, spend_inr, call_count) from run_dir/calls_usage.json; None when cost is unknown."""
    usage_path = Path(run_dir) / "calls_usage.json"
    if not usage_path.is_file():
        if model_name and load_model_pricing_rates(model_name, pricing_path=pricing_path) is None:
            return None, None, 0
        return 0.0, 0.0, 0
    rows = _read_usage_rows(usage_path)
    if rows is None:
        return 0.0, 0.0, 0
    if not rows:
        if model_name and load_model_pricing_rates(model_name, pricing_path=pricing_path) is None:
            return None, None, 0
        return 0.0, 0.0, 0

    rates_cache: dict[str, dict[str, float] | None] = {}
    usd_parts: list[float] = []
    inr_parts: list[float] = []
    has_unknown = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_usd = row.get("cost_usd")
        row_inr = row.get("cost_inr")
        if isinstance(row_usd, (int, float)) and isinstance(row_inr, (int, float)):
            usd_parts.append(float(row_usd))
            inr_parts.append(float(row_inr))
            continue
        mname = str(row.get("model") or model_name)
        if mname not in rates_cache:
            rates_cache[mname] = load_model_pricing_rates(mname, pricing_path=pricing_path)
        r = rates_cache[mname]
        if r is not None:
            pt = int(row.get("prompt_tokens") or 0)
            ct = int(row.get("completion_tokens") or 0)
            th = int(row.get("thinking_tokens") or row.get("thinking_or_extra_tokens") or 0)
            cu, ci = compute_call_costs(pt, ct, th, r)
            if cu is not None and ci is not None:
                usd_parts.append(cu)
                inr_parts.append(ci)
                continue
        has_unknown = True
    if has_unknown:
        return None, None, len(rows)
    return sum(usd_parts), sum(inr_parts), len(rows)


def read_run_spend(
    run_dir: Path,
    *,
    model_name: str = "",
    pricing_path: Path | None = None,
) -> tuple[float, float, int]:
    """Sum (spend_usd, spend_inr, call_count) from run_dir/calls_usage.json."""
    usage_path = Path(run_dir) / "calls_usage.json"
    if not usage_path.is_file():
        return 0.0, 0.0, 0
    rows = _read_usage_rows(usage_path)
    if rows is None:
        return 0.0, 0.0, 0

    rates_cache: dict[str, dict[str, float] | None] = {}
    total_usd = 0.0
    total_inr = 0.0
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_usd = row.get("cost_usd")
        row_inr = row.get("cost_inr")
        if isinstance(row_usd, (int, float)) and isinstance(row_inr, (int, float)):
            total_usd += float(row_usd)
            total_inr += float(row_inr)
            continue
        mname = str(row.get("model") or model_name)
        if mname not in rates_cache:
            rates_cache[mname] = load_model_pricing_rates(mname, pricing_path=pricing_path)
        r = rates_cache[mname]
        if r is not None:
            pt = int(row.get("prompt_tokens") or 0)
            ct = int(row.get("completion_tokens") or 0)
            th = int(row.get("thinking_tokens") or row.get("thinking_or_extra_tokens") or 0)
            cu, ci = compute_call_costs(pt, ct, th, r)
            if cu is not None and ci is not None:
                total_usd += cu
                total_inr += ci
    return total_usd, total_inr, len(rows)


class RunSpendTracker:
    """Thread-safe per-run spend ledger backed by calls_usage.json."""

    def __init__(
        self,
        *,
        run_dir: Path | None,
        model_name: str,
        budget_usd: float | None = None,
        pricing_path: Path | None = None,
    ) -> None:
        self.budget_usd = validate_budget_usd(budget_usd)
        self.model_name = model_name
        self.rates = load_model_pricing_rates(model_name, pricing_path=pricing_path)
        if self.budget_usd is not None and self.rates is None:
            raise ValueError(
                f"Model {model_name!r} has no listed price in reference/pricing.json; cannot enforce budget"
            )

        self._lock = threading.RLock()
        self._released = threading.Condition(self._lock)
        self.monthly_holds: Any = None  # monthly_holds.MonthlyHolds, when a monthly limit is set
        self._in_flight: dict[int, float] = {}  # estimated USD of calls sent and not yet recorded, by thread
        self._running: set[int] = set()  # positions of the files running beside each other
        self._file = threading.local()
        self._usage_path = (Path(run_dir) / "calls_usage.json") if run_dir is not None else None
        self._records: list[dict[str, Any]] = []
        self.spent_usd = 0.0
        self.spent_inr = 0.0
        self.cost_known = self.rates is not None
        self._max_out_and_thinking = DEFAULT_ESTIMATE_OUTPUT_AND_THINKING_TOKENS

        if self._usage_path is not None and self._usage_path.is_file():
            existing = json.loads(self._usage_path.read_text(encoding="utf-8"))
            if isinstance(existing, list):
                self._records = [dict(r) for r in existing if isinstance(r, dict)]
                for row in self._records:
                    out_plus_think = int(row.get("completion_tokens") or 0) + int(
                        row.get("thinking_tokens") or row.get("thinking_or_extra_tokens") or 0
                    )
                    self._max_out_and_thinking = max(self._max_out_and_thinking, out_plus_think)
                known_usd, known_inr, _ = read_run_spend_status(
                    self._usage_path.parent, model_name=model_name, pricing_path=pricing_path
                )
                if known_usd is None or known_inr is None:
                    self.cost_known = False
                    self.spent_usd, self.spent_inr, _ = read_run_spend(
                        self._usage_path.parent, model_name=model_name, pricing_path=pricing_path
                    )
                else:
                    self.spent_usd = known_usd
                    self.spent_inr = known_inr

        if self.budget_usd is not None and self.spent_usd >= self.budget_usd:
            raise BudgetExceededError(
                spent_usd=self.spent_usd,
                budget_usd=self.budget_usd,
                estimated_next_usd=0.0,
            )

    def estimate_call(self, messages: list[dict[str, Any]], max_tokens: int | None = None) -> tuple[int, int, float | None, float | None]:
        """Estimate (input_tokens, output_and_thinking_tokens, usd, inr) for one model call."""
        est_in = estimate_prompt_tokens(messages)
        with self._lock:
            est_out = self._max_out_and_thinking
        if isinstance(max_tokens, int) and 0 < max_tokens < est_out:
            est_out = max_tokens
        est_usd, est_inr = compute_call_costs(est_in, est_out, 0, self.rates)
        return est_in, est_out, est_usd, est_inr

    def begin_file(self, position: int) -> None:
        """A file is about to run beside others (called in file order, before its worker starts)."""
        with self._released:
            self._running.add(position)

    def bind_file(self, position: int) -> None:
        """This thread is the one running that file."""
        self._file.position = position

    def end_file(self, position: int) -> None:
        with self._released:
            self._running.discard(position)
            self._released.notify_all()

    def reserve(
        self,
        est_usd: float | None,
        monthly_check: Callable[[float], None] | None = None,
        *,
        monthly_limited: bool = False,
        estimate: Callable[[], float | None] | None = None,
    ) -> None:
        """Check the limits counting the calls still in flight, then hold the estimate until release().

        A call that only fails to fit because of calls in flight waits for them and checks again with
        their real cost, so several files at once stop at the same spend as one file at a time. Under a
        limit, calls go in file order until the first reply is back and again once there is not room for
        every running file, so the same files are the ones left out.
        monthly_check(in_flight_usd) is the monthly limit's check; estimate() renews est_usd after a wait.
        """
        me = threading.get_ident()
        limited = self.budget_usd is not None or monthly_limited

        def _check(extra: float) -> None:
            if monthly_check is not None:
                monthly_check(extra)
            self.check_before_call(est_usd, extra)

        with self._released:
            while True:
                if estimate is not None:
                    est_usd = estimate()
                own = est_usd or 0.0
                others = sum(usd for owner, usd in self._in_flight.items() if owner != me)
                # An estimate can be low: beside other calls, count each as at least the dearest so far.
                held = max([own, *(float(r.get("cost_usd") or 0.0) for r in self._records)])
                extra = others + held - own if others else 0.0
                position = getattr(self._file, "position", None)
                if limited and position is not None and any(p < position for p in self._running):
                    try:
                        _check(extra + held * (len(self._running) - 1))
                        tight = not self._records
                    except BudgetExceededError:
                        tight = True
                    if tight:
                        self._released.wait(0.5)
                        continue
                if limited and others and not self._records:
                    self._released.wait(0.5)
                    continue
                try:
                    _check(extra)
                    if self.monthly_holds is not None:
                        self.monthly_holds.take(own_usd=own, held_usd=held, in_flight_usd=extra)
                except BudgetExceededError:
                    if not others:
                        raise
                    self._released.wait(0.5)
                    continue
                self._in_flight[me] = held
                return

    def release(self) -> None:
        """Drop this thread's held estimate (its call is recorded or failed)."""
        with self._released:
            self._in_flight.pop(threading.get_ident(), None)
            if self.monthly_holds is not None:
                self.monthly_holds.release()
            self._released.notify_all()

    def check_before_call(self, est_usd: float | None, in_flight_usd: float = 0.0) -> None:
        """Raise BudgetExceededError if spend so far plus est_usd exceeds budget_usd.

        A soft cap: it is checked before each call against an estimate, so a call that uses more
        than estimated can take the total over the budget.
        """
        with self._lock:
            if self.budget_usd is None or est_usd is None:
                return
            if self.spent_usd + in_flight_usd + est_usd > self.budget_usd:
                raise BudgetExceededError(
                    spent_usd=self.spent_usd,
                    budget_usd=self.budget_usd,
                    estimated_next_usd=est_usd,
                )

    def record_call(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        thinking_tokens: int,
        estimated: bool,
        outcome: str,
    ) -> dict[str, Any]:
        """Append one call record to memory and persist calls_usage.json."""
        cost_usd, cost_inr = compute_call_costs(prompt_tokens, completion_tokens, thinking_tokens, self.rates)
        entry: dict[str, Any] = {
            "model": self.model_name,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "thinking_tokens": thinking_tokens,
            "thinking_or_extra_tokens": thinking_tokens,
            "total_tokens": prompt_tokens + completion_tokens + thinking_tokens,
            "cost_usd": cost_usd,
            "cost_inr": cost_inr,
            "estimated": estimated,
            "outcome": outcome,
        }
        with self._lock:
            self._records.append(entry)
            out_plus_think = completion_tokens + thinking_tokens
            self._max_out_and_thinking = max(self._max_out_and_thinking, out_plus_think)
            if cost_usd is None or cost_inr is None:
                self.cost_known = False
            else:
                self.spent_usd += cost_usd
                self.spent_inr += cost_inr
            if self._usage_path is not None:
                _write_usage_rows(self._usage_path, self._records)
        return entry


class BudgetModelWrapper:
    """Wraps a ModelClient to enforce per-run budget and record every call including retries."""

    def __init__(
        self,
        inner: Any,
        tracker: RunSpendTracker,
        *,
        monthly_check: Any = None,
        monthly_limited: bool = False,
    ) -> None:
        self._inner = inner
        self.tracker = tracker
        self._monthly_check = monthly_check
        self._monthly_limited = monthly_limited
        self._local = threading.local()
        self._pre_run_transient_hook = getattr(inner, "transient_retry_hook", None)
        inner.transient_retry_hook = self._on_transient_retry

    def restore(self) -> None:
        """Restore the wrapped model's original transient_retry_hook."""
        self._inner.transient_retry_hook = self._pre_run_transient_hook

    def _on_transient_retry(self, retry_n: int, max_retries: int, reason: str, wait_s: float) -> None:
        hook = self.transient_retry_hook
        if hook is not None:
            hook(retry_n, max_retries, reason, wait_s)
        current = getattr(self._local, "current_estimate", None)
        if current is not None:
            est_in, est_out, est_usd = current
            self.tracker.record_call(
                prompt_tokens=est_in,
                completion_tokens=est_out,
                thinking_tokens=0,
                estimated=True,
                outcome="transient_retry",
            )
            self.tracker.release()
            self.tracker.reserve(
                est_usd, getattr(self._local, "monthly_check", None), monthly_limited=self._monthly_limited
            )

    @property
    def model_name(self) -> str:
        return str(self._inner.model_name)

    @property
    def transient_retry_hook(self) -> Any:
        # Per thread: each file run at the same time traces its own retries.
        return getattr(self._local, "hook", self._pre_run_transient_hook)

    @transient_retry_hook.setter
    def transient_retry_hook(self, hook: Any) -> None:
        self._local.hook = hook
        self._inner.transient_retry_hook = self._on_transient_retry

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @staticmethod
    def _extract_max_tokens(kwargs: dict[str, Any]) -> Any:
        if kwargs.get("max_tokens") is not None:
            return kwargs.get("max_tokens")
        overrides = kwargs.get("generation_overrides")
        if isinstance(overrides, dict):
            return overrides.get("max_tokens")
        return None

    def generate(self, messages: list[dict[str, Any]], **kwargs: Any) -> ModelResponse:
        max_tokens = self._extract_max_tokens(kwargs)
        est_in, est_out, est_usd, _ = self.tracker.estimate_call(
            messages, max_tokens=max_tokens
        )
        monthly = self._monthly_check
        check = (
            None
            if monthly is None
            else lambda in_flight: monthly(messages, max_tokens, **({"in_flight_usd": in_flight} if in_flight else {}))
        )
        self._local.monthly_check = check  # a retry of this call checks the monthly limit again
        self.tracker.reserve(
            est_usd,
            check,
            monthly_limited=self._monthly_limited,
            estimate=lambda: self.tracker.estimate_call(messages, max_tokens=max_tokens)[2],
        )
        try:
            return self._send(messages, kwargs, est_in, est_out, est_usd)
        finally:
            self.tracker.release()

    def _send(
        self,
        messages: list[dict[str, Any]],
        kwargs: dict[str, Any],
        est_in: int,
        est_out: int,
        est_usd: float | None,
    ) -> ModelResponse:
        self._local.current_estimate = (est_in, est_out, est_usd)
        try:
            resp = self._inner.generate(messages, **kwargs)
        except BudgetExceededError:
            raise
        except HostedHttpError as exc:
            if 400 <= int(exc.status_code) < 500:
                self.tracker.record_call(
                    prompt_tokens=0,
                    completion_tokens=0,
                    thinking_tokens=0,
                    estimated=False,
                    outcome=f"http_{int(exc.status_code)}",
                )
            else:
                self.tracker.record_call(
                    prompt_tokens=est_in,
                    completion_tokens=est_out,
                    thinking_tokens=0,
                    estimated=True,
                    outcome="error",
                )
            raise
        except Exception:
            self.tracker.record_call(
                prompt_tokens=est_in,
                completion_tokens=est_out,
                thinking_tokens=0,
                estimated=True,
                outcome="error",
            )
            raise
        finally:
            self._local.current_estimate = None

        zero_with_text = (
            resp.input_tokens == 0
            and resp.output_tokens == 0
            and bool((resp.text or "").strip())
        )
        if resp.input_tokens is None or resp.output_tokens is None or zero_with_text:
            self.tracker.record_call(
                prompt_tokens=est_in,
                completion_tokens=est_out,
                thinking_tokens=0,
                estimated=True,
                outcome="ok_no_usage",
            )
        else:
            self.tracker.record_call(
                prompt_tokens=int(resp.input_tokens),
                completion_tokens=int(resp.output_tokens),
                thinking_tokens=int(resp.thinking_tokens or 0),
                estimated=False,
                outcome="ok",
            )
        return resp
