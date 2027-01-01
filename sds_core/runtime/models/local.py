"""Local Ollama adapter and its host and settings checks."""

from __future__ import annotations

import json
import os
import queue
import socket
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .base import (
    _DEFAULT_ENV_PATH,
    ModelResponse,
    ModelTimeoutError,
    TimeoutSettings,
    _logger,
    _read_dotenv_values,
    load_timeout_settings,
)

_ALLOWED_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def validate_local_host_url(host_url: str) -> str:
    """Ensure host_url points strictly to localhost, 127.0.0.1, or [::1]."""
    cleaned = host_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme for local model host: {parsed.scheme!r}")
    hostname = (parsed.hostname or "").lower()
    if hostname not in _ALLOWED_LOCAL_HOSTS:
        raise ValueError(f"Refusing non-local model host: {hostname!r}")
    return cleaned


def load_local_model_settings(env_path: Path | None = None) -> tuple[str, str, int]:
    """Load LOCAL_MODEL_NAME, LOCAL_MODEL_HOST, LOCAL_MODEL_CTX from env or .env."""
    keys = ("LOCAL_MODEL_NAME", "LOCAL_MODEL_HOST", "LOCAL_MODEL_CTX")
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, keys)

    model_name = os.environ.get("LOCAL_MODEL_NAME") or dotenv.get("LOCAL_MODEL_NAME", "")
    host_url = os.environ.get("LOCAL_MODEL_HOST") or dotenv.get("LOCAL_MODEL_HOST", "")
    ctx_raw = os.environ.get("LOCAL_MODEL_CTX") or dotenv.get("LOCAL_MODEL_CTX", "")

    if not model_name.strip():
        raise ValueError("LOCAL_MODEL_NAME is not set")
    if not host_url.strip():
        raise ValueError("LOCAL_MODEL_HOST is not set")
    if not ctx_raw.strip():
        raise ValueError("LOCAL_MODEL_CTX is not set")

    ctx_size = int(ctx_raw)
    if ctx_size <= 0:
        raise ValueError("LOCAL_MODEL_CTX must be a positive integer")
    validated_host = validate_local_host_url(host_url)
    return model_name.strip(), validated_host, ctx_size


class OllamaLocalModel:
    """Local Ollama adapter using streamed /api/chat with speed-based timeouts."""

    def __init__(
        self,
        *,
        model_name: str,
        host_url: str,
        context_size: int,
        timeout_seconds: float | None = None,
        timeout_settings: TimeoutSettings | None = None,
        reserved_reply_tokens: int = 1024,
    ) -> None:
        self.model_name = model_name
        self.host_url = validate_local_host_url(host_url)
        self.context_size = context_size
        base_settings = timeout_settings or TimeoutSettings()
        if timeout_seconds is not None:
            self.timeout_settings = TimeoutSettings(
                read_tps=base_settings.read_tps,
                write_tps=base_settings.write_tps,
                first_output_base_seconds=base_settings.first_output_base_seconds,
                stall_timeout_seconds=base_settings.stall_timeout_seconds,
                total_timeout_override=float(timeout_seconds),
            )
        else:
            self.timeout_settings = base_settings
        self.timeout_seconds = self.timeout_settings.total_timeout_override
        self.reserved_reply_tokens = reserved_reply_tokens

    @classmethod
    def from_env(
        cls,
        *,
        env_path: Path | None = None,
        timeout_seconds: float | None = None,
    ) -> OllamaLocalModel:
        """Create an OllamaLocalModel from environment variables or .env."""
        name, host, ctx = load_local_model_settings(env_path)
        t_settings = load_timeout_settings(env_path, total_timeout_override=timeout_seconds)
        return cls(
            model_name=name,
            host_url=host,
            context_size=ctx,
            timeout_seconds=timeout_seconds,
            timeout_settings=t_settings,
        )

    def check_ready(self, timeout_seconds: float = 10.0) -> None:
        """Check that the local Ollama host responds and the configured model is installed."""
        endpoint = f"{self.host_url}/api/tags"
        req = urllib.request.Request(endpoint, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Local model host unreachable ({type(exc).__name__})") from exc

        installed = {str(m.get("name", "")) for m in data.get("models", [])}
        if self.model_name not in installed and f"{self.model_name}:latest" not in installed:
            raise RuntimeError(f"Configured model is not installed in Ollama: {self.model_name}")

    def generate(
        self,
        messages: list[dict[str, str]],
        response_schema: dict[str, Any] | None = None,
        *,
        estimated_input_tokens: int | None = None,
        on_token: Callable[[int], None] | None = None,
    ) -> ModelResponse:
        endpoint = f"{self.host_url}/api/chat"
        est_in = (
            estimated_input_tokens
            if estimated_input_tokens is not None
            else max(1, sum(len(m.get("content", "")) for m in messages) // 3)
        )
        first_limit = self.timeout_settings.first_output_limit(est_in)
        stall_limit = self.timeout_settings.stall_timeout_seconds
        total_limit = self.timeout_settings.total_limit(est_in)

        payload = {
            "model": self.model_name,
            "messages": messages,
            "stream": True,
            "format": response_schema if response_schema is not None else "json",
            "options": {
                "num_ctx": self.context_size,
                "temperature": 0,
            },
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        start = time.perf_counter()
        connect_timeout = total_limit
        chunk_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        active_resp: list[Any] = [None]

        def _reader() -> None:
            try:
                resp = urllib.request.urlopen(req, timeout=connect_timeout)
                active_resp[0] = resp
                while True:
                    raw_line = resp.readline()
                    if not raw_line:
                        chunk_queue.put(("eof", None))
                        break
                    text_line = raw_line.decode("utf-8", errors="replace").strip()
                    if not text_line:
                        continue
                    chunk_queue.put(("chunk", json.loads(text_line)))
            except Exception as exc:  # noqa: BLE001
                chunk_queue.put(("error", exc))

        reader_thread = threading.Thread(target=_reader, daemon=True)
        reader_thread.start()

        chunks: list[str] = []
        token_count = 0
        got_first_output = False
        got_done = False
        last_output_time = start
        final_raw: dict[str, Any] = {}

        try:
            while True:
                now = time.perf_counter()
                elapsed = now - start
                if elapsed > total_limit:
                    raise ModelTimeoutError(
                        limit_kind="total",
                        limit_seconds=total_limit,
                        partial_text="".join(chunks),
                        output_tokens=token_count,
                        elapsed_seconds=elapsed,
                    )
                if not got_first_output and elapsed > first_limit:
                    raise ModelTimeoutError(
                        limit_kind="first_output",
                        limit_seconds=first_limit,
                        partial_text="".join(chunks),
                        output_tokens=token_count,
                        elapsed_seconds=elapsed,
                    )
                if got_first_output and (now - last_output_time) > stall_limit:
                    raise ModelTimeoutError(
                        limit_kind="stall",
                        limit_seconds=stall_limit,
                        partial_text="".join(chunks),
                        output_tokens=token_count,
                        elapsed_seconds=elapsed,
                    )

                try:
                    kind, data = chunk_queue.get(timeout=0.1)
                except queue.Empty:
                    continue

                if kind == "eof":
                    break
                if kind == "error":
                    if isinstance(data, urllib.error.URLError) and isinstance(data.reason, (TimeoutError, socket.timeout)):
                        data = data.reason
                    if isinstance(data, (TimeoutError, socket.timeout)):
                        now_err = time.perf_counter()
                        el_err = now_err - start
                        if not got_first_output and el_err >= first_limit - 0.05:
                            raise ModelTimeoutError(
                                limit_kind="first_output",
                                limit_seconds=first_limit,
                                partial_text="".join(chunks),
                                output_tokens=token_count,
                                elapsed_seconds=el_err,
                            ) from data
                        if got_first_output and (now_err - last_output_time) >= stall_limit - 0.05:
                            raise ModelTimeoutError(
                                limit_kind="stall",
                                limit_seconds=stall_limit,
                                partial_text="".join(chunks),
                                output_tokens=token_count,
                                elapsed_seconds=el_err,
                            ) from data
                        raise ModelTimeoutError(
                            limit_kind="total",
                            limit_seconds=total_limit,
                            partial_text="".join(chunks),
                            output_tokens=token_count,
                            elapsed_seconds=el_err,
                        ) from data
                    raise data
                if kind == "chunk":
                    raw_obj = data
                    if raw_obj.get("error"):
                        raise RuntimeError("Local model reported an error while streaming")
                    message = raw_obj.get("message") or {}
                    piece = str(message.get("content", ""))
                    if piece:
                        chunks.append(piece)
                        token_count += 1
                        got_first_output = True
                        last_output_time = time.perf_counter()
                        if on_token is not None:
                            on_token(token_count)
                    if raw_obj.get("done"):
                        got_done = True
                        final_raw = raw_obj
                        break
        finally:
            resp_obj = active_resp[0]
            if resp_obj is not None:
                try:
                    sock = getattr(getattr(getattr(resp_obj, "fp", None), "raw", None), "_sock", None)
                    if sock is not None:
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        try:
                            sock.close()
                        except OSError:
                            pass
                except (OSError, AttributeError) as exc:
                    _logger.debug("Ignoring socket shutdown failure during stream close: %s", exc)
                threading.Thread(target=resp_obj.close, daemon=True).start()

        elapsed = time.perf_counter() - start
        text = "".join(chunks)
        done_reason = str(final_raw.get("done_reason") or "")
        prompt_ns = final_raw.get("prompt_eval_duration")
        eval_ns = final_raw.get("eval_duration")
        prompt_eval_seconds = round(float(prompt_ns) / 1_000_000_000, 6) if prompt_ns is not None else None
        eval_seconds = round(float(eval_ns) / 1_000_000_000, 6) if eval_ns is not None else None
        return ModelResponse(
            text=text,
            model_name=str(final_raw.get("model") or self.model_name),
            input_tokens=int(final_raw.get("prompt_eval_count") or 0),
            output_tokens=int(final_raw.get("eval_count") or token_count),
            elapsed_seconds=elapsed,
            prompt_eval_seconds=prompt_eval_seconds,
            eval_seconds=eval_seconds,
            truncated=(done_reason == "length") or (not got_done),
        )
