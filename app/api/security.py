"""Security helpers: loopback host checks, Host/Origin validation, and deny-by-default session auth."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from starlette.requests import cookie_parser

from sds_core.http_security import (
    is_allowed_host_header,
    is_allowed_origin,
    is_loopback_host,
)
from sds_core.runtime.store.app_accounts import ROLE_ADMIN

from .public import VISITOR_PREFIX, client_address, visitor_may
from .settings import AppSettings
from .store import AppStore

_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
__all__ = [
    "OPEN_ROUTES",
    "BodyTooLargeError",
    "current_user_id",
    "enforce_security",
    "is_allowed_host_header",
    "is_allowed_origin",
    "is_loopback_host",
    "refuse_uncapped_unless_admin",
]
_BATCH_FILES_PATH_RE = re.compile(r"^/api/batches/([^/]+)/files$")
_BATCH_LIST_PATH_RE = re.compile(r"^/api/batches/([^/]+)/list$")
_BATCH_ZIP_PATH_RE = re.compile(r"^/api/batches/([^/]+)/zip$")
OPEN_ROUTES: frozenset[tuple[str, str]] = frozenset({
    ("GET", "/api/health"),
    ("POST", "/api/session"),
    ("GET", "/api/public"),
    ("POST", "/api/session/visitor"),
})


class BodyTooLargeError(Exception):
    """Raised when a streaming request body exceeds the route's byte limit."""


async def enforce_security(request: Request, call_next: object) -> JSONResponse:
    """Enforce Host/Origin rules and deny-by-default session auth on all non-open routes."""
    settings: AppSettings = request.app.state.settings
    store: AppStore = request.app.state.store

    path = request.url.path
    if path == "/api" or path.startswith("/api/"):  # static web files are not counted
        wait = request.app.state.rate_limiter.check(request_address(request))
        if wait is not None:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": f"Too many requests; wait {wait} seconds and try again."},
                headers={"Retry-After": str(wait)},
            )

    public_host = settings.public_host
    host = (request.headers.get("host") or "").strip().lower()
    on_public_host = bool(public_host) and host == public_host
    if not on_public_host and not is_allowed_host_header(host, settings.port):
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": "Invalid Host header"})

    origin = request.headers.get("origin")
    from_public_page = on_public_host and (origin or "").lower() == f"https://{public_host}"
    if request.method in _STATE_CHANGING_METHODS and not from_public_page and not is_allowed_origin(
        origin, settings.port, dev_origin=settings.dev_origin
    ):
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": "Invalid Origin"})

    is_static_web_get = (
        request.method in ("GET", "HEAD")
        and path != "/api"
        and not path.startswith("/api/")
        and path not in ("/docs", "/redoc", "/openapi.json")
    )
    if not is_static_web_get and (request.method, path) not in OPEN_ROUTES:
        token = request.cookies.get(settings.cookie_name) or ""
        user_id = store.validate_session(token, idle_minutes=settings.session_idle_minutes)
        if user_id is None:
            return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": "Not authenticated"})
        if public_host and not (user_id.startswith(VISITOR_PREFIX) and visitor_may(request.method, path)):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN, content={"detail": "Not available on the public site."}
            )
        request.state.user_id = user_id

    return await call_next(request)  # type: ignore[misc, return-value]


def request_address(request: Request) -> str:
    """The caller's address: the proxy's last entry in public mode, else the connection's."""
    peer = request.client.host if request.client and request.client.host else "local"
    if not request.app.state.settings.public_host:
        return peer
    return client_address(request.headers.get("x-forwarded-for"), peer)


def current_user_id(request: Request) -> str:
    """Return authenticated user_id for the current request, or raise 401."""
    user_id = getattr(request.state, "user_id", None)
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    return user_id


def refuse_uncapped_unless_admin(request: Request, user_id: str, no_cap: bool) -> None:
    """Only an active Admin may start paid work that has no spending cap."""
    if not no_cap:
        return
    account = request.app.state.store.get_account(user_id)
    if account is None or account["role"] != ROLE_ADMIN or not account["active"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only an Admin can run without a spending limit. Enter a limit.",
        )


def _extract_cookie(headers: list[tuple[bytes, bytes]], cookie_name: str) -> str:
    for key, val in headers:
        if key.lower() == b"cookie":
            parsed = cookie_parser(val.decode("latin-1"))
            if cookie_name in parsed:
                return parsed[cookie_name]
    return ""


def _resolve_body_limit(
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
    settings: AppSettings,
    store: AppStore,
) -> int:
    token = _extract_cookie(headers, settings.cookie_name)
    user_id = store.peek_session_user(token) if token else None

    files_match = _BATCH_FILES_PATH_RE.match(path) if method == "POST" else None
    if files_match is not None and user_id is not None:
        totals = store.batch_totals(files_match.group(1), user_id)
        if totals is not None:
            remaining = max(0, settings.max_batch_bytes - totals[1])
            return remaining + settings.multipart_overhead_bytes

    list_match = _BATCH_LIST_PATH_RE.match(path) if method in ("POST", "PUT") else None
    if list_match is not None and user_id is not None and store.batch_totals(list_match.group(1), user_id) is not None:
        return settings.max_list_file_bytes + settings.multipart_overhead_bytes

    zip_match = _BATCH_ZIP_PATH_RE.match(path) if method == "POST" else None
    if zip_match is not None and user_id is not None and store.batch_totals(zip_match.group(1), user_id) is not None:
        return settings.max_zip_file_bytes + settings.multipart_overhead_bytes

    return settings.default_body_limit_bytes


async def _send_json_response(send: Callable[[dict[str, Any]], Awaitable[None]], status_code: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class BodySizeLimitMiddleware:
    """ASGI middleware enforcing per-route request body size limits before body consumption."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        asgi_app = scope.get("app")
        settings: AppSettings = asgi_app.state.settings
        store: AppStore = asgi_app.state.store
        headers: list[tuple[bytes, bytes]] = list(scope.get("headers") or ())
        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "")
        limit = _resolve_body_limit(method, path, headers, settings, store)

        for key, val in headers:
            if key.lower() == b"content-length":
                try:
                    content_length = int(val.decode("ascii").strip())
                except ValueError:
                    await _send_json_response(send, status.HTTP_400_BAD_REQUEST, "Invalid Content-Length header")
                    return
                if content_length < 0:
                    await _send_json_response(send, status.HTTP_400_BAD_REQUEST, "Invalid Content-Length header")
                    return
                if content_length > limit:
                    await _send_json_response(send, status.HTTP_413_CONTENT_TOO_LARGE, "Request body too large")
                    return

        bytes_seen = 0
        deadline: float | None = None
        body_complete = False
        body_timed_out = False
        body_limit_exceeded = False
        response_started = False

        async def limited_receive() -> dict[str, Any]:
            nonlocal bytes_seen, body_limit_exceeded, deadline, body_complete, body_timed_out
            if body_complete:  # after the body, receive only waits for the client to disconnect
                return await receive()
            if deadline is None:
                deadline = time.monotonic() + asgi_app.state.body_read_timeout_seconds
            try:
                message = await asyncio.wait_for(receive(), max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                body_timed_out = True
                raise BodyTooLargeError("Request body not received in time") from None
            if message.get("type") == "http.request":
                body_complete = not message.get("more_body", False)
                chunk = message.get("body") or b""
                bytes_seen += len(chunk)
                if bytes_seen > limit:
                    body_limit_exceeded = True
                    raise BodyTooLargeError("Request body too large")
            return message

        async def tracked_send(message: dict[str, Any]) -> None:
            nonlocal response_started
            if body_limit_exceeded or body_timed_out:
                return
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except BodyTooLargeError:
            pass
        if body_limit_exceeded and not response_started:
            await _send_json_response(send, status.HTTP_413_CONTENT_TOO_LARGE, "Request body too large")
        elif body_timed_out and not response_started:
            await _send_json_response(send, status.HTTP_408_REQUEST_TIMEOUT, "Request body not received in time")
