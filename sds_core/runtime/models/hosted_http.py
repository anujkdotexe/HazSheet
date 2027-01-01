"""Hosted-model HTTP errors, no-redirect handler, and rate-limit and error-body parsing."""

from __future__ import annotations

import json
import re
import urllib.request
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from agent_core.model import InvalidReplyError

_DEFAULT_UNREADABLE_RESET_SECONDS = 60.0


_RESET_DURATION_RE = re.compile(
    r"^\s*(?:(\d+(?:\.\d+)?)d)?\s*(?:(\d+(?:\.\d+)?)h)?\s*(?:(\d+(?:\.\d+)?)m(?!s))?\s*(?:(\d+(?:\.\d+)?)s)?\s*$",
    re.IGNORECASE,
)
_LIMIT_NUMS_RE = re.compile(r"limit\s*[:=]?\s*(\d+).*?requested\s*[:=]?\s*(\d+)", re.IGNORECASE)


class RateLimitTooLargeError(ValueError):
    """Raised when the hosted service reports a request exceeds its size/token limit."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        limit_type: str = "TPM",
        limit: int | None = None,
        requested: int | None = None,
        response_body: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.limit_type = limit_type
        self.limit = limit
        self.requested = requested
        self.response_body = response_body
        super().__init__(message)


class HostedWaitTooLongError(RuntimeError):
    """Raised when a hosted rate-limit retry-after exceeds HOSTED_MAX_WAIT_SECONDS."""

    def __init__(
        self,
        *,
        status_code: int,
        limit_type: str,
        wait_seconds: float,
        max_wait_seconds: float,
        response_body: str | None = None,
        message: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.limit_type = limit_type
        self.wait_seconds = wait_seconds
        self.max_wait_seconds = max_wait_seconds
        self.response_body = response_body
        super().__init__(
            message
            or (
                f"Hosted rate limit ({limit_type}, HTTP {status_code}): retry after {wait_seconds:.1f}s "
                f"exceeds max wait {max_wait_seconds:.1f}s"
            )
        )


class HostedInvalidJsonError(InvalidReplyError):
    """Raised when the hosted service reports JSON generation failed (HTTP 400)."""

    def __init__(self, *, status_code: int, failed_text: str, response_body: str | None = None) -> None:
        self.status_code = status_code
        self.failed_text = failed_text
        self.response_body = response_body
        super().__init__(f"Hosted JSON generation failed (HTTP {status_code})")


class HostedHttpError(RuntimeError):
    """Raised on non-retryable hosted HTTP errors without exposing response body in the message."""

    def __init__(self, message: str, *, status_code: int, response_body: str | None = None) -> None:
        self.status_code = status_code
        self.response_body = response_body
        super().__init__(message)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects from hosted endpoints."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        raise HostedHttpError(
            f"Refusing HTTP redirect (HTTP {code}) from hosted endpoint",
            status_code=int(code),
        )


def _parse_reset_seconds(
    raw_val: str | None,
    default: float = _DEFAULT_UNREADABLE_RESET_SECONDS,
    *,
    now: datetime | None = None,
) -> float:
    """Parse seconds, '1d2h', '1m26.4s', '500ms', or HTTP-date; unreadable -> safe default."""
    if raw_val is None or not raw_val.strip():
        return default
    text = raw_val.strip().lower()
    try:
        return max(0.05, float(text))
    except ValueError:
        pass
    if text.endswith("ms"):
        try:
            return max(0.05, float(text[:-2].strip()) / 1000.0)
        except ValueError:
            return default
    m = _RESET_DURATION_RE.match(text)
    if m is not None and any(g is not None for g in m.groups()):
        days = float(m.group(1) or 0.0)
        hours = float(m.group(2) or 0.0)
        minutes = float(m.group(3) or 0.0)
        seconds = float(m.group(4) or 0.0)
        total = days * 86400.0 + hours * 3600.0 + minutes * 60.0 + seconds
        if total > 0:
            return max(0.05, total)
    try:
        dt = parsedate_to_datetime(raw_val.strip())
    except (TypeError, ValueError, IndexError):
        return default
    if dt is not None:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        ref = now or datetime.now(UTC)
        return max(0.05, (dt - ref).total_seconds())
    return default


# Whole words only: a daily code can switch to a paid backup key.
_DAILY_TOKENS_RE = re.compile(r"\btokens per day\b|\btpd\b|\bdaily (?:token )?(?:limit|quota)\b")
_DAILY_REQUESTS_RE = re.compile(r"\brequests per day\b|\brpd\b")


def _whole_code(text: str, code: str) -> bool:
    return re.search(rf"\b{code}\b", text) is not None


def _extract_limit_info(err_body: str, headers: Any) -> tuple[str, int | None, int | None]:
    """Extract safe (limit_type, limit, requested) without returning raw body text."""
    low = err_body.lower()
    if _DAILY_TOKENS_RE.search(low):
        limit_type = "TPD"
    elif _DAILY_REQUESTS_RE.search(low):
        limit_type = "RPD"
    elif "output tokens per minute" in low or _whole_code(low, "otpm"):
        limit_type = "OTPM"
    elif "tokens per minute" in low or _whole_code(low, "tpm"):
        limit_type = "TPM"
    elif "requests per minute" in low or _whole_code(low, "rpm"):
        limit_type = "RPM"
    elif headers and headers.get("x-ratelimit-reset-tokens"):
        limit_type = "TPM"
    elif headers and headers.get("x-ratelimit-reset-requests"):
        limit_type = "RPM"
    else:
        limit_type = "rate_limit"

    m = _LIMIT_NUMS_RE.search(err_body)
    if m is not None:
        return limit_type, int(m.group(1)), int(m.group(2))
    return limit_type, None, None


def _extract_failed_generation(err_body: str) -> str:
    """Return failed_generation field if JSON error provides it, else raw error body."""
    try:
        parsed = json.loads(err_body)
        err_obj = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err_obj, dict) and isinstance(err_obj.get("failed_generation"), str):
            return err_obj["failed_generation"]
    except (json.JSONDecodeError, TypeError):
        pass
    return err_body


def _extract_error_message_for_probe(err_body: str) -> str:
    """Extract only the short service error message from a tiny made-up preflight probe."""
    try:
        parsed = json.loads(err_body)
        err_obj = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err_obj, dict) and isinstance(err_obj.get("message"), str):
            return err_obj["message"][:240]
    except (json.JSONDecodeError, TypeError):
        pass
    return ""
