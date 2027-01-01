"""Hosted OpenAI-compatible adapter (HostedOpenAIModel)."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ...reference import load_hosted_timeout_settings, load_transient_retry_settings
from ..spend.monthly_ledger import (
    check_monthly_limit_before_call,
    record_hosted_call,
    resolve_monthly_ledger_path,
)
from .base import ModelResponse, ModelTimeoutError, _logger
from .hosted_http import (
    _DEFAULT_UNREADABLE_RESET_SECONDS,
    HostedHttpError,
    HostedInvalidJsonError,
    HostedWaitTooLongError,
    RateLimitTooLargeError,
    _extract_error_message_for_probe,
    _extract_failed_generation,
    _extract_limit_info,
    _NoRedirectHandler,
    _parse_reset_seconds,
)
from .hosted_settings import (
    _DEFAULT_HOSTED_MAX_COMPLETION_TOKENS,
    _DEFAULT_HOSTED_MAX_RETRIES,
    _DEFAULT_HOSTED_MAX_WAIT_SECONDS,
    get_model_generation_settings,
    get_profile_probe_max_tokens,
    load_allow_backup_key_switch,
    load_groq_backup_api_key,
    load_hosted_max_completion_tokens,
    load_hosted_model_settings,
    resolve_hosted_profile,
    to_hosted_reply_schema,
    validate_hosted_base_url,
)
from .hosted_transient import (
    TransientRetryHook,
    transient_network_reason,
    transient_wait_seconds,
)

_STOP_POLL_SECONDS = 0.5


def _json_body(resp: Any) -> Any:
    """Decode a 200 response; a body that is not JSON is a service error, not a raw decoding error."""
    try:
        return json.loads(resp.read().decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HostedHttpError("Hosted service returned a body that is not JSON", status_code=200) from None


def _cached_tokens(usage: dict[str, Any]) -> int:
    """Input tokens the provider says it served from its cache; 0 when it reports none.

    The OpenAI-compatible reply names them usage.prompt_tokens_details.cached_tokens.
    """
    return int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)


class HostedOpenAIModel:
    """Provider-neutral hosted adapter for OpenAI-compatible /models and /chat/completions."""

    is_hosted: bool = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        context_size: int | None = None,
        timeout_seconds: float | None = None,
        max_retries: int = _DEFAULT_HOSTED_MAX_RETRIES,
        max_wait_seconds: float = _DEFAULT_HOSTED_MAX_WAIT_SECONDS,
        reserved_reply_tokens: int = 1024,
        max_completion_tokens: int | None = _DEFAULT_HOSTED_MAX_COMPLETION_TOKENS,
        profile: str = "groq",
        backup_api_key: str | None = None,
        allow_backup_key_switch: bool = False,
        allow_test_host: bool = False,
        ledger_path: Path | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("HOSTED_API_KEY is not set")
        if not base_url or not base_url.strip():
            raise ValueError("HOSTED_BASE_URL is not set")
        self._api_key = api_key.strip()
        self.model_name = model_name.strip()
        self.profile = profile.strip().lower() if profile else "groq"
        clean_backup = backup_api_key.strip() if backup_api_key and backup_api_key.strip() else None
        self._backup_api_key: str | None = clean_backup if self.profile in ("groq", "groq_gptoss") else None
        self._allow_backup_key_switch: bool = bool(allow_backup_key_switch)
        self._backup_switch_reason: str | None = None
        self._backup_switch_http_start: int | None = None
        self.api_key_label: str = "free" if self.profile in ("groq", "groq_gptoss") else "primary"
        self.host_url = base_url.strip().rstrip("/") if allow_test_host else validate_hosted_base_url(base_url)
        self.context_size = context_size
        self._explicit_timeout = timeout_seconds is not None
        self.timeout_seconds = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else float(load_hosted_timeout_settings()["base_seconds"])
        )
        self.max_retries = int(max_retries)
        self.http_requests = 0
        self.http_errors = 0
        self.retries = 0
        self.timeouts = 0
        self.transient_retries = 0
        self._cooldown: tuple[float, int | None] = (0.0, None)  # rate-limit wait: (until, thread told to wait)
        self.transient_retry_hook: TransientRetryHook | None = None
        self.stop_check: Callable[[], bool] | None = None
        self.max_wait_seconds = float(max_wait_seconds)
        self.reserved_reply_tokens = reserved_reply_tokens
        self.max_completion_tokens = max_completion_tokens
        self.supports_json_schema: bool | None = None
        self.reply_format_mode: str = "json_schema"
        self.available_models: list[str] = []
        self.tpm_limit: int | None = None
        self.rpm_limit: int | None = None
        self.ledger_path = resolve_monthly_ledger_path(ledger_path, allow_test_host=allow_test_host)
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    @classmethod
    def from_env(
        cls,
        *,
        profile: str | None = None,
        env_path: Path | None = None,
        timeout_seconds: float | None = None,
    ) -> HostedOpenAIModel:
        """Create a HostedOpenAIModel from environment variables or .env."""
        selected_profile = resolve_hosted_profile(profile, env_path)
        base_url, api_key, model_name, ctx_size, resolved_timeout, max_retries, max_wait = load_hosted_model_settings(
            env_path,
            profile=selected_profile,
            timeout_seconds=timeout_seconds,
        )
        backup_key = load_groq_backup_api_key(env_path) if selected_profile in ("groq", "groq_gptoss") else None
        return cls(
            base_url=base_url,
            api_key=api_key,
            model_name=model_name,
            context_size=ctx_size,
            timeout_seconds=resolved_timeout,
            max_retries=max_retries,
            max_wait_seconds=max_wait,
            max_completion_tokens=load_hosted_max_completion_tokens(env_path, profile=selected_profile),
            profile=selected_profile,
            backup_api_key=backup_key,
            allow_backup_key_switch=load_allow_backup_key_switch(env_path),
        )

    def resolve_timeout_seconds(self, messages: list[dict[str, Any]]) -> float:
        """Compute request timeout from message size (or return explicit --timeout / HOSTED_TIMEOUT_SECONDS)."""
        if self._explicit_timeout:
            return self.timeout_seconds
        cfg = load_hosted_timeout_settings()
        total_chars = sum(
            len(m.get("content") or "") if isinstance(m.get("content"), str) else len(json.dumps(m.get("content")))
            for m in messages
        )
        computed = cfg["base_seconds"] + (total_chars / 1000.0) * cfg["seconds_per_1k_chars"]
        return min(cfg["max_seconds"], computed)

    def resolve_retry_timeout_seconds(self, previous_timeout: float) -> float:
        """Return a longer timeout for the single retry after a hosted timeout."""
        cfg = load_hosted_timeout_settings()
        return min(cfg["retry_max_seconds"], max(previous_timeout, previous_timeout * cfg["retry_multiplier"]))

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": "hazsheet/1.0",
        }

    def _open_http(self, req: urllib.request.Request, *, timeout: float) -> Any:
        """Execute one HTTP request while counting requests, HTTP errors, and timeouts."""
        self.http_requests += 1
        try:
            return self._opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            self._count_failure(exc)
            raise
        except TimeoutError as exc:
            self._count_failure(exc, timed_out=True)
            raise
        except urllib.error.URLError as exc:
            timed_out = isinstance(exc.reason, TimeoutError) or "timed out" in str(exc).lower()
            self._count_failure(exc, timed_out=timed_out)
            raise

    def _count_failure(self, exc: BaseException, *, timed_out: bool = False) -> None:
        """Count a failed request once, however many handlers see the same exception."""
        if getattr(exc, "counted_failure", False):
            return
        exc.counted_failure = True  # type: ignore[attr-defined]
        self.http_errors += 1
        if timed_out:
            self.timeouts += 1

    def _wait(self, seconds: float) -> None:
        """Sleep before a retry; a Stop request ends the wait and the run cleanly."""
        if self.stop_check is None:
            time.sleep(seconds)
            return
        remaining = seconds
        while remaining > 0:
            if self.stop_check():
                raise HostedWaitTooLongError(
                    status_code=429,
                    limit_type="stopped",
                    wait_seconds=remaining,
                    max_wait_seconds=self.max_wait_seconds,
                    message="Stopped by request while waiting for the hosted service",
                )
            time.sleep(min(remaining, _STOP_POLL_SECONDS))
            remaining -= _STOP_POLL_SECONDS

    def _hold_for_rate_limit(self) -> None:
        """Before sending, sit out a rate-limit wait another file's call was told to make."""
        until, owner = self._cooldown
        if owner is not None and owner != threading.get_ident():
            remaining = until - time.monotonic()
            if remaining > 0:
                self._wait(remaining)

    def _retry_transient(
        self,
        used: int,
        reason: str,
        *,
        status_code: int | None = None,
        retry_after_header: str | None = None,
    ) -> bool:
        """Wait and return True when another transient retry is allowed; False when retries are used up."""
        cfg = load_transient_retry_settings()
        if used >= cfg["max_retries"]:
            return False
        retry_n = used + 1
        wait_s = transient_wait_seconds(
            cfg,
            retry_n,
            status_code=status_code,
            retry_after_header=retry_after_header,
            max_wait_seconds=self.max_wait_seconds,
        )
        self.transient_retries += 1
        _logger.warning(
            "Hosted transient error (%s); retry %d/%d in %.1fs", reason, retry_n, cfg["max_retries"], wait_s
        )
        if self.transient_retry_hook is not None:
            self.transient_retry_hook(retry_n, cfg["max_retries"], reason, wait_s)
        self._wait(wait_s)
        return True

    def _retry_preflight(self, used: int, exc: BaseException) -> bool:
        """Retry the model check on a dropped connection or a transient server status (never 401, 403 or a timeout)."""
        if isinstance(exc, urllib.error.HTTPError):
            code = int(exc.code)
            if code not in load_transient_retry_settings()["status_codes"]:
                return False
            retrying = self._retry_transient(
                used,
                f"HTTP {code}",
                status_code=code,
                retry_after_header=exc.headers.get("retry-after") if exc.headers else None,
            )
            if retrying:
                exc.close()
            return retrying
        reason = transient_network_reason(exc)
        return reason is not None and self._retry_transient(used, reason)

    def _update_rate_limits_from_headers(self, headers: Any) -> None:
        if headers is None:
            return
        tpm_raw = headers.get("x-ratelimit-limit-tokens")
        rpm_raw = headers.get("x-ratelimit-limit-requests")
        if tpm_raw:
            try:
                self.tpm_limit = int(tpm_raw)
            except ValueError:
                pass
        if rpm_raw:
            try:
                self.rpm_limit = int(rpm_raw)
            except ValueError:
                pass

    @property
    def backup_key_used(self) -> dict[str, Any] | None:
        """Return backup key switch metadata if switched during this run, else None."""
        if self._backup_switch_reason is None or self._backup_switch_http_start is None:
            return None
        return {
            "reason": self._backup_switch_reason,
            "calls_after_switch": max(0, self.http_requests - self._backup_switch_http_start),
        }

    def _try_switch_to_backup_key(self, reason: str) -> bool:
        """Switch once to GROQ_BACKUP_API_KEY on groq/groq_gptoss when opted in; never switch on gemini."""
        if self.profile not in ("groq", "groq_gptoss"):
            return False
        if not self._allow_backup_key_switch:
            return False
        if self.api_key_label != "free" or not self._backup_api_key:
            return False
        self._api_key = self._backup_api_key
        self.api_key_label = "paid"
        self._backup_switch_reason = reason
        self._backup_switch_http_start = self.http_requests
        _logger.warning(
            "Switching Groq API key to GROQ_BACKUP_API_KEY (reason=%s, http_requests=%d)",
            reason,
            self.http_requests,
        )
        return True

    def _sanitize_error_text(self, text: str) -> str:
        out = text
        for secret in (self._api_key, self._backup_api_key):
            if secret and secret in out:
                out = out.replace(secret, "[REDACTED]")
        return out

    def check_ready(
        self,
        timeout_seconds: float | None = None,
        *,
        response_schema: dict[str, Any] | None = None,
    ) -> None:
        """Query /models and run one tiny made-up json_schema probe before sending any file text."""
        endpoint = f"{self.host_url}/models"
        t_out = timeout_seconds if timeout_seconds is not None else min(15.0, self.timeout_seconds)
        check_transient_used = 0
        while True:
            req = urllib.request.Request(endpoint, headers=self._headers(), method="GET")
            try:
                with self._open_http(req, timeout=t_out) as resp:
                    self._update_rate_limits_from_headers(resp.headers)
                    data = _json_body(resp)
                break
            except HostedHttpError:
                raise
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    if self._try_switch_to_backup_key(f"http_{int(exc.code)}"):
                        continue
                    raise HostedHttpError(
                        f"Hosted authentication failed (HTTP {exc.code}): check HOSTED_API_KEY",
                        status_code=int(exc.code),
                    ) from None
                if self._retry_preflight(check_transient_used, exc):
                    check_transient_used += 1
                    continue
                raise HostedHttpError(
                    f"Hosted model check failed (HTTP {exc.code})",
                    status_code=int(exc.code),
                ) from None
            except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
                if self._retry_preflight(check_transient_used, exc):
                    check_transient_used += 1
                    continue
                raise RuntimeError(f"Hosted endpoint unreachable ({type(exc).__name__})") from exc

        models_list = data.get("data") or []
        self.available_models = [str(m.get("id")) for m in models_list if m.get("id")]
        target_norm = self.model_name.removeprefix("models/")
        matched = next(
            (
                m
                for m in models_list
                if (
                    str(m.get("id")).removeprefix("models/")
                )
                == target_norm
            ),
            None,
        )
        if matched is None:
            raise RuntimeError(
                f"Configured hosted model {self.model_name!r} is not offered by account "
                f"(available: {self.available_models})"
            )

        if self.context_size is None and matched.get("context_window") is not None:
            self.context_size = int(matched["context_window"])
        if self.tpm_limit is None and matched.get("tpm") is not None:
            self.tpm_limit = int(matched["tpm"])

        if "supports_json_schema" in matched:
            self.supports_json_schema = bool(matched["supports_json_schema"])
        elif isinstance(matched.get("supported_parameters"), list):
            params = {str(p).lower() for p in matched["supported_parameters"]}
            self.supports_json_schema = bool(params & {"json_schema", "structured_outputs", "response_format_json_schema"})
        elif self.supports_json_schema is None:
            self.supports_json_schema = True

        if self.supports_json_schema is False:
            raise RuntimeError(
                f"Hosted model {self.model_name!r} does not support JSON schema (json_schema); refusing silent fallback"
            )

        probe_schema = (
            to_hosted_reply_schema(response_schema)
            if response_schema is not None
            else {
                "type": "object",
                "additionalProperties": False,
                "required": ["ok"],
                "properties": {"ok": {"type": "boolean"}},
            }
        )
        probe_max_tokens = get_profile_probe_max_tokens(self.profile)
        probe_payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": "Return a minimal valid JSON object matching the schema."},
                {"role": "user", "content": "Product: Demo\nManufacturer: Demo Co\nPage 1"},
            ],
            "temperature": 0,
            "max_tokens": probe_max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "sds_record",
                    "strict": True,
                    "schema": probe_schema,
                },
            },
        }
        probe_retries = 0
        probe_schema_retries = 0
        probe_transient_used = 0
        while True:
            probe_est_in, probe_est_out = check_monthly_limit_before_call(
                ledger_path=self.ledger_path,
                model_name=self.model_name,
                messages=probe_payload["messages"],
                max_tokens=probe_max_tokens,
                limit_usd=getattr(self, "monthly_limit_usd", None),
            )
            probe_req = urllib.request.Request(
                f"{self.host_url}/chat/completions",
                data=json.dumps(probe_payload).encode("utf-8"),
                headers=self._headers(),
                method="POST",
            )
            try:
                with self._open_http(probe_req, timeout=t_out) as resp:
                    self._update_rate_limits_from_headers(resp.headers)
                    try:
                        probe_raw = _json_body(resp)
                    except HostedHttpError:
                        record_hosted_call(
                            ledger_path=self.ledger_path,
                            model_name=self.model_name,
                            prompt_tokens=probe_est_in,
                            completion_tokens=probe_est_out,
                            thinking_tokens=0,
                            estimated=True,
                            outcome="bad_body",
                        )
                        raise
                probe_usage = probe_raw.get("usage") or {}
                if probe_usage and ("prompt_tokens" in probe_usage or "completion_tokens" in probe_usage):
                    p_pt = int(probe_usage.get("prompt_tokens") or 0)
                    p_ct = int(probe_usage.get("completion_tokens") or 0)
                    p_tt = int(probe_usage.get("total_tokens") or (p_pt + p_ct))
                    record_hosted_call(
                        ledger_path=self.ledger_path,
                        model_name=self.model_name,
                        prompt_tokens=p_pt,
                        completion_tokens=p_ct,
                        thinking_tokens=max(0, p_tt - p_pt - p_ct),
                        cached_tokens=_cached_tokens(probe_usage),
                        estimated=False,
                        outcome="ok",
                    )
                else:
                    record_hosted_call(
                        ledger_path=self.ledger_path,
                        model_name=self.model_name,
                        prompt_tokens=probe_est_in,
                        completion_tokens=probe_est_out,
                        thinking_tokens=0,
                        estimated=True,
                        outcome="ok_no_usage",
                    )
                break
            except HostedHttpError:
                raise
            except urllib.error.HTTPError as exc:
                is_4xx = 400 <= int(exc.code) < 500
                record_hosted_call(
                    ledger_path=self.ledger_path,
                    model_name=self.model_name,
                    prompt_tokens=0 if is_4xx else probe_est_in,
                    completion_tokens=0 if is_4xx else probe_est_out,
                    thinking_tokens=0,
                    estimated=not is_4xx,
                    outcome=f"http_{int(exc.code)}" if is_4xx else "error",
                )
                self._update_rate_limits_from_headers(exc.headers)
                err_body = ""
                try:
                    err_body = self._sanitize_error_text(exc.read().decode("utf-8", errors="replace"))
                except (OSError, UnicodeError, ValueError) as read_exc:
                    _logger.debug("Failed to read HTTP %s error body: %s", exc.code, read_exc)
                if exc.code in (401, 403):
                    if self._try_switch_to_backup_key(f"http_{int(exc.code)}"):
                        continue
                    raise HostedHttpError(
                        f"Hosted authentication failed (HTTP {exc.code}): check HOSTED_API_KEY",
                        status_code=int(exc.code),
                    ) from None
                if exc.code == 429:
                    limit_type, _, _ = _extract_limit_info(err_body, exc.headers)
                    if limit_type in ("TPD", "RPD") and self._try_switch_to_backup_key(str(limit_type)):
                        continue
                if exc.code == 429 and probe_retries < self.max_retries:
                    raw_reset = (
                        (exc.headers.get("retry-after") if exc.headers else None)
                        or (exc.headers.get("x-ratelimit-reset-tokens") if exc.headers else None)
                        or (exc.headers.get("x-ratelimit-reset-requests") if exc.headers else None)
                    )
                    wait_s = _parse_reset_seconds(raw_reset, default=_DEFAULT_UNREADABLE_RESET_SECONDS)
                    if wait_s <= self.max_wait_seconds:
                        probe_retries += 1
                        self.retries += 1
                        self._wait(wait_s)
                        continue
                if self._retry_preflight(probe_transient_used, exc):
                    probe_transient_used += 1
                    continue
                svc_msg = _extract_error_message_for_probe(err_body)
                low_body = err_body.lower()
                if (
                    exc.code == 400
                    and probe_schema_retries < 1
                    and (
                        "failed to generate json" in low_body
                        or "json_validate_failed" in low_body
                        or "failed_generation" in low_body
                    )
                ):
                    probe_schema_retries += 1
                    self.retries += 1
                    continue
                detail = f": {svc_msg}" if svc_msg else ""
                raise HostedHttpError(
                    f"Hosted model {self.model_name!r} rejected JSON schema in preflight (HTTP {exc.code}){detail}",
                    status_code=int(exc.code),
                ) from None
            except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
                record_hosted_call(
                    ledger_path=self.ledger_path,
                    model_name=self.model_name,
                    prompt_tokens=probe_est_in,
                    completion_tokens=probe_est_out,
                    thinking_tokens=0,
                    estimated=True,
                    outcome="error",
                )
                if self._retry_preflight(probe_transient_used, exc):
                    probe_transient_used += 1
                    continue
                raise RuntimeError(f"Hosted schema probe failed ({type(exc).__name__})") from exc

        self.supports_json_schema = True
        self.reply_format_mode = "json_schema"

    def generate(
        self,
        messages: list[dict[str, str]],
        response_schema: dict[str, Any] | None = None,
        *,
        estimated_input_tokens: int | None = None,
        on_rate_limit_wait: Callable[[float, int, int], None] | None = None,
        generation_overrides: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
    ) -> ModelResponse:
        # Always send the request and read the service's answer; never block on local estimate vs TPM.
        _ = estimated_input_tokens
        if response_schema is None or self.supports_json_schema is False:
            raise RuntimeError(
                f"Hosted model {self.model_name!r} requires JSON schema support (no silent fallback to json_object)"
            )
        has_images = any(
            isinstance(m.get("content"), list)
            and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
            for m in messages
        )
        if has_images and self.profile != "gemini":
            raise ValueError(f"Image input is only supported on the 'gemini' profile, not {self.profile!r}")
        endpoint = f"{self.host_url}/chat/completions"
        hosted_schema = to_hosted_reply_schema(response_schema)
        effective_settings = get_model_generation_settings(self.model_name, profile=self.profile, attempt=1)
        if generation_overrides:
            effective_settings.update(generation_overrides)
        retries_used = 0
        transient_used = 0
        used_timeout = float(timeout_seconds) if timeout_seconds is not None else self.resolve_timeout_seconds(messages)
        start = time.perf_counter()

        while True:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": "sds_record",
                    "strict": True,
                    "schema": hosted_schema,
                },
            }

            payload = {
                "model": self.model_name,
                "messages": messages,
                "response_format": response_format,
            }
            payload.update(effective_settings)
            if self.max_completion_tokens is not None and "max_completion_tokens" not in payload:
                payload["max_completion_tokens"] = self.max_completion_tokens
            est_in, est_out = check_monthly_limit_before_call(
                ledger_path=self.ledger_path,
                model_name=self.model_name,
                messages=messages,
                max_tokens=payload.get("max_completion_tokens"),
                limit_usd=getattr(self, "monthly_limit_usd", None),
            )
            self._hold_for_rate_limit()
            sent_key = self._api_key
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=self._headers(),
                method="POST",
            )
            try:
                with self._open_http(req, timeout=used_timeout) as resp:
                    self._update_rate_limits_from_headers(resp.headers)
                    try:
                        raw = _json_body(resp)
                    except HostedHttpError:
                        self.http_errors += 1
                        record_hosted_call(
                            ledger_path=self.ledger_path,
                            model_name=self.model_name,
                            prompt_tokens=est_in,
                            completion_tokens=est_out,
                            thinking_tokens=0,
                            estimated=True,
                            outcome="bad_body",
                        )
                        raise
                break
            except TimeoutError as exc:
                self._count_failure(exc, timed_out=True)
                record_hosted_call(
                    ledger_path=self.ledger_path,
                    model_name=self.model_name,
                    prompt_tokens=est_in,
                    completion_tokens=est_out,
                    thinking_tokens=0,
                    estimated=True,
                    outcome="timeout",
                )
                raise ModelTimeoutError(
                    limit_kind="hosted_timeout",
                    limit_seconds=used_timeout,
                    partial_text="",
                    output_tokens=0,
                    elapsed_seconds=time.perf_counter() - start,
                ) from None
            except HostedHttpError:
                raise
            except urllib.error.HTTPError as exc:
                is_4xx = 400 <= int(exc.code) < 500
                record_hosted_call(
                    ledger_path=self.ledger_path,
                    model_name=self.model_name,
                    prompt_tokens=0 if is_4xx else est_in,
                    completion_tokens=0 if is_4xx else est_out,
                    thinking_tokens=0,
                    estimated=not is_4xx,
                    outcome=f"http_{int(exc.code)}" if is_4xx else "error",
                )
                self._update_rate_limits_from_headers(exc.headers)
                err_body = ""
                try:
                    err_body = self._sanitize_error_text(exc.read().decode("utf-8", errors="replace"))
                except (OSError, UnicodeError, ValueError) as read_exc:
                    _logger.debug("Failed to read HTTP %s error body: %s", exc.code, read_exc)

                if exc.code in (401, 403):
                    if self._api_key != sent_key or self._try_switch_to_backup_key(f"http_{int(exc.code)}"):
                        continue
                    raise HostedHttpError(
                        f"Hosted authentication failed (HTTP {exc.code}): check HOSTED_API_KEY",
                        status_code=int(exc.code),
                        response_body=err_body,
                    ) from None
                if exc.code == 413:
                    limit_type, limit_val, req_val = _extract_limit_info(err_body, exc.headers)
                    nums = f", limit={limit_val}, requested={req_val}" if (limit_val is not None or req_val is not None) else ""
                    raise RateLimitTooLargeError(
                        f"Request too large for hosted service (HTTP 413, {limit_type}{nums})",
                        status_code=413,
                        limit_type=limit_type,
                        limit=limit_val,
                        requested=req_val,
                        response_body=err_body,
                    ) from None
                if exc.code == 400:
                    low = err_body.lower()
                    if "json_validate_failed" in low or "failed_generation" in low or "failed to generate json" in low:
                        raise HostedInvalidJsonError(
                            status_code=400,
                            failed_text=_extract_failed_generation(err_body),
                            response_body=err_body,
                        ) from None
                    raise HostedHttpError(
                        "Hosted request rejected (HTTP 400)",
                        status_code=400,
                        response_body=err_body,
                    ) from None
                if exc.code == 429:
                    low = err_body.lower()
                    limit_type, limit_val, req_val = _extract_limit_info(err_body, exc.headers)
                    if (
                        "context length" in low
                        or "context window" in low
                        or "maximum context" in low
                        or "reduce the length of the messages" in low
                    ):
                        nums = f", limit={limit_val}, requested={req_val}" if (limit_val is not None or req_val is not None) else ""
                        raise RateLimitTooLargeError(
                            f"Request too large for model context (HTTP 429, {limit_type}{nums})",
                            status_code=429,
                            limit_type=limit_type,
                            limit=limit_val,
                            requested=req_val,
                            response_body=err_body,
                        ) from None

                    raw_reset = (
                        (exc.headers.get("retry-after") if exc.headers else None)
                        or (exc.headers.get("x-ratelimit-reset-tokens") if exc.headers else None)
                        or (exc.headers.get("x-ratelimit-reset-requests") if exc.headers else None)
                    )
                    retry_after = _parse_reset_seconds(raw_reset, default=_DEFAULT_UNREADABLE_RESET_SECONDS)
                    if limit_type in ("TPD", "RPD") and (
                        self._api_key != sent_key or self._try_switch_to_backup_key(str(limit_type))
                    ):
                        continue
                    if retry_after > self.max_wait_seconds:
                        raise HostedWaitTooLongError(
                            status_code=429,
                            limit_type=limit_type,
                            wait_seconds=retry_after,
                            max_wait_seconds=self.max_wait_seconds,
                            response_body=err_body,
                        ) from None
                    if limit_type in ("TPD", "RPD"):
                        raise HostedWaitTooLongError(
                            status_code=429,
                            limit_type=limit_type,
                            wait_seconds=retry_after,
                            max_wait_seconds=self.max_wait_seconds,
                            response_body=err_body,
                            message=f"Hosted daily rate limit ({limit_type}, HTTP 429) reached",
                        ) from None
                    if retries_used >= self.max_retries:
                        raise HostedHttpError(
                            f"Hosted rate limit exhausted (HTTP 429, {limit_type}) after {self.max_retries} retries",
                            status_code=429,
                            response_body=err_body,
                        ) from None
                    retries_used += 1
                    self.retries += 1
                    if on_rate_limit_wait is not None:
                        on_rate_limit_wait(retry_after, retries_used, self.max_retries)
                    self._cooldown = (time.monotonic() + retry_after, threading.get_ident())
                    self._wait(retry_after)
                    continue
                if exc.code in load_transient_retry_settings()["status_codes"] and self._retry_transient(
                    transient_used,
                    f"HTTP {exc.code}",
                    status_code=int(exc.code),
                    retry_after_header=exc.headers.get("retry-after") if exc.headers else None,
                ):
                    transient_used += 1
                    continue
                raise HostedHttpError(
                    f"Hosted request failed (HTTP {exc.code})",
                    status_code=int(exc.code),
                    response_body=err_body,
                ) from None
            except urllib.error.URLError as exc:
                if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                    self._count_failure(exc, timed_out=True)
                    record_hosted_call(
                        ledger_path=self.ledger_path,
                        model_name=self.model_name,
                        prompt_tokens=est_in,
                        completion_tokens=est_out,
                        thinking_tokens=0,
                        estimated=True,
                        outcome="timeout",
                    )
                    raise ModelTimeoutError(
                        limit_kind="hosted_timeout",
                        limit_seconds=used_timeout,
                        partial_text="",
                        output_tokens=0,
                        elapsed_seconds=time.perf_counter() - start,
                    ) from None
                record_hosted_call(
                    ledger_path=self.ledger_path,
                    model_name=self.model_name,
                    prompt_tokens=est_in,
                    completion_tokens=est_out,
                    thinking_tokens=0,
                    estimated=True,
                    outcome="error",
                )
                reason = transient_network_reason(exc)
                if reason is not None and self._retry_transient(transient_used, reason):
                    transient_used += 1
                    continue
                raise
            except (OSError, http.client.HTTPException) as exc:
                record_hosted_call(
                    ledger_path=self.ledger_path,
                    model_name=self.model_name,
                    prompt_tokens=est_in,
                    completion_tokens=est_out,
                    thinking_tokens=0,
                    estimated=True,
                    outcome="error",
                )
                # Connection dropped while sending or reading (not wrapped by urllib).
                reason = transient_network_reason(exc)
                if reason is None:
                    raise
                self._count_failure(exc)
                if self._retry_transient(transient_used, reason):
                    transient_used += 1
                    continue
                raise

        elapsed = time.perf_counter() - start
        choices = raw.get("choices") or []
        first = choices[0] if choices else {}
        message = first.get("message") or {}
        text = str(message.get("content") or "")
        finish_reason = str(first.get("finish_reason") or "")
        usage = raw.get("usage") or {}
        has_usage_keys = bool(usage) and ("prompt_tokens" in usage or "completion_tokens" in usage)
        raw_pt = int(usage.get("prompt_tokens") or 0) if has_usage_keys else 0
        raw_ct = int(usage.get("completion_tokens") or 0) if has_usage_keys else 0
        zero_with_text = has_usage_keys and raw_pt == 0 and raw_ct == 0 and bool(text.strip())
        if has_usage_keys and not zero_with_text:
            pt = raw_pt
            ct = raw_ct
            tt = int(usage.get("total_tokens") or (pt + ct))
            thinking = max(0, tt - pt - ct)
            resp_in: int | None = pt
            resp_out: int | None = ct
            record_hosted_call(
                ledger_path=self.ledger_path,
                model_name=self.model_name,
                prompt_tokens=pt,
                completion_tokens=ct,
                thinking_tokens=thinking,
                cached_tokens=_cached_tokens(usage),
                estimated=False,
                outcome="ok",
            )
        else:
            pt = 0
            ct = 0
            tt = 0
            thinking = 0
            resp_in = None if zero_with_text else 0
            resp_out = None if zero_with_text else 0
            record_hosted_call(
                ledger_path=self.ledger_path,
                model_name=self.model_name,
                prompt_tokens=est_in,
                completion_tokens=est_out,
                thinking_tokens=0,
                estimated=True,
                outcome="ok_no_usage",
            )
        return ModelResponse(
            text=text,
            model_name=str(raw.get("model") or self.model_name),
            input_tokens=resp_in,
            output_tokens=resp_out,
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=tt,
            thinking_tokens=thinking,
            elapsed_seconds=elapsed,
            truncated=(finish_reason == "length"),
            cached_tokens=_cached_tokens(usage),
        )
