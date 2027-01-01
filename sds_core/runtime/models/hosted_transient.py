"""Transient network and server error handling for the hosted adapter (pure helpers, no I/O)."""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
from collections.abc import Callable
from typing import Any

from .hosted_http import _parse_reset_seconds

# (retry_number, max_retries, reason, wait_seconds)
TransientRetryHook = Callable[[int, int, str, float], None]

TRANSIENT_RETRY_STEP = "transient_retry"


def transient_network_reason(exc: BaseException) -> str | None:
    """Return the error type name when exc is a dropped or refused connection worth retrying, else None.

    Timeouts and TLS certificate problems are not transient network blips and return None.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return None
    cause: BaseException = exc
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        cause = exc.reason
    if isinstance(cause, (TimeoutError, ssl.SSLCertVerificationError)):
        return None
    if not isinstance(cause, (OSError, http.client.HTTPException)):
        return None
    if cause is exc:
        return type(exc).__name__
    return f"{type(exc).__name__}:{type(cause).__name__}"


def transient_wait_seconds(
    cfg: dict[str, Any],
    retry_n: int,
    *,
    status_code: int | None,
    retry_after_header: str | None,
    max_wait_seconds: float,
) -> float:
    """Wait before transient retry number retry_n (1-based): settings backoff, or Retry-After when allowed.

    The result never exceeds cap_seconds or the adapter's max wait.
    """
    waits: tuple[float, ...] = cfg["wait_seconds"]
    wait = waits[min(retry_n, len(waits)) - 1]
    if status_code in cfg["retry_after_status_codes"] and retry_after_header:
        wait = _parse_reset_seconds(retry_after_header, default=wait)
    return max(0.0, min(wait, float(cfg["cap_seconds"]), float(max_wait_seconds)))


def attach_transient_retry_trace(
    model: Any,
    tracer: Any,
    *,
    run_id: str,
    file_hash: str,
    sds_pages: str,
    emit: Callable[[str], None] | None = None,
) -> None:
    """Make a hosted model write one trace row (and optional progress line) per transient retry.

    Does nothing for models without the hook (local and fake models).
    """
    if not hasattr(model, "transient_retry_hook"):
        return

    def _hook(retry_n: int, max_r: int, reason: str, wait_s: float) -> None:
        if emit is not None:
            emit(f"step={TRANSIENT_RETRY_STEP} | {reason} | waiting {wait_s:.1f}s (retry {retry_n}/{max_r})")
        if tracer is not None:
            tracer.log(
                run_id=run_id,
                file_hash=file_hash,
                sds_pages=sds_pages,
                step=TRANSIENT_RETRY_STEP,
                arguments_summary=json.dumps(
                    {
                        "transient_retry": retry_n,
                        "transient_max_retries": max_r,
                        "transient_error_type": reason,
                        "transient_wait_seconds": wait_s,
                    }
                ),
                model=model.model_name,
                outcome="waiting",
            )

    model.transient_retry_hook = _hook
