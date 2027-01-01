"""The A2A v1.0.0 server object: settings, the HTTP server, start and stop."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..runtime.app_settings import load_app_settings
from ..runtime.model import ModelClient
from ..runtime.store.app_store import AppStore
from .http_handler import make_handler_class
from .rate_limit import RateLimiter
from .request_checks import check_bearer_token
from .rpc_service import RpcService
from .settings import (
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    load_a2a_token,
    load_max_body_bytes,
    load_max_files_per_request,
    load_max_requests_per_minute,
)
from .tasks import TaskRegistry


class A2AServer:
    """Threaded A2A v1.0.0 HTTP/JSON-RPC server for SDS extraction."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        input_dir: str | Path,
        runs_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
        app_store: AppStore | None = None,
        owner_user_id: str | None = None,
        token: str | None = None,
        insecure_localhost: bool = False,
        model_factory: Callable[[], ModelClient] | None = None,
        max_files_per_request: int | None = None,
        max_body_bytes: int | None = None,
        request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        public_url: str | None = None,
        max_requests_per_minute: int | None = None,
    ) -> None:
        if runs_dir is None and data_dir is None:
            data_dir = load_app_settings().data_dir
        resolved_token = _resolve_token(token, host, insecure_localhost)
        self.host = "127.0.0.1" if insecure_localhost else host
        self.input_dir = Path(input_dir)
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.runs_dir = Path(runs_dir) if runs_dir is not None else (self.data_dir / "runs")  # type: ignore[operator]
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._owns_app_store = app_store is None and self.data_dir is not None
        self.app_store: AppStore | None = (
            app_store
            if app_store is not None
            else (AppStore(self.data_dir / "app.sqlite") if self.data_dir is not None else None)
        )
        self.owner_user_id = (
            owner_user_id.strip()
            if isinstance(owner_user_id, str) and owner_user_id.strip()
            else (os.environ.get("SDS_A2A_OWNER", "").strip() or load_app_settings().default_user_id)
        )
        self._token = resolved_token
        self.require_auth = bool(resolved_token)
        self.token_label = "SDS_A2A_TOKEN" if self.require_auth else "insecure_localhost"
        if model_factory is None:
            raise ValueError("model_factory is required")
        self.model_factory = model_factory
        self.max_files_per_request = (
            max_files_per_request if max_files_per_request is not None else load_max_files_per_request()
        )
        self.max_body_bytes = max_body_bytes if max_body_bytes is not None else load_max_body_bytes()
        self.request_timeout_seconds = float(request_timeout_seconds)
        self.public_url = public_url.rstrip("/") if isinstance(public_url, str) and public_url.strip() else None

        self.rate_limiter = RateLimiter(
            max_requests_per_minute if max_requests_per_minute is not None else load_max_requests_per_minute()
        )

        self.registry = TaskRegistry()
        self._service = RpcService(self)
        self._httpd = ThreadingHTTPServer((self.host, port), make_handler_class(self))
        self.port = int(self._httpd.server_address[1])
        self._serve_thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def verify_bearer(self, auth_header: str) -> None:
        """Raise the 401 error unless auth_header is 'Bearer <this server's token>'."""
        check_bearer_token(auth_header, self._token)

    def dispatch_rpc(self, method: str, params: Any, req_id: Any) -> dict[str, Any]:
        """Run one JSON-RPC method."""
        return self._service.dispatch(method, params, req_id)

    def start(self) -> None:
        """Start serving in a background daemon thread."""
        if self._serve_thread is not None:
            return
        self._serve_thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._serve_thread.start()

    def stop(self, wait_tasks_seconds: float = 5.0) -> None:
        """Stop the HTTP server, wait briefly for active task threads, and close owned AppStore."""
        if self._serve_thread is not None:
            self._httpd.shutdown()
            self._serve_thread.join(timeout=2.0)
            self._serve_thread = None
        self._httpd.server_close()
        self.registry.join_threads(wait_tasks_seconds)
        if self._owns_app_store and self.app_store is not None:
            self.app_store.close()


def _resolve_token(token: str | None, host: str, insecure_localhost: bool) -> str:
    """Return the bearer token (given or from SDS_A2A_TOKEN); refuse a server with no token unless insecure localhost."""
    resolved_token = (token if token is not None else load_a2a_token()).strip()
    if not resolved_token and not insecure_localhost:
        raise ValueError(
            "SDS_A2A_TOKEN is not set. Set SDS_A2A_TOKEN in .env/environment or pass --insecure-localhost."
        )
    if insecure_localhost and host not in ("127.0.0.1", "localhost"):
        raise ValueError("--insecure-localhost requires binding to 127.0.0.1 or localhost only.")
    return resolved_token
