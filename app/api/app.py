"""FastAPI application factory and authentication routes for the local web UI."""

from __future__ import annotations

import asyncio
import hmac
import logging
import mimetypes
import re
import secrets
import sys
import time
from collections.abc import Callable

mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/woff", ".woff")
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.routing import Route

from sds_core.a2a.rate_limit import RateLimiter
from sds_core.matching.archive import MockArchive
from sds_core.runtime.model import ModelClient
from sds_core.runtime.store.app_accounts import (
    ACTION_SIGN_IN,
    ACTION_SIGN_IN_FAILED,
    ROLE_USER,
)

from .lock import DataDirLock
from .meta import router as meta_router
from .public import PublicSettings, Quota, load_public_settings, new_visitor, purge_visitors, tighten
from .routes_account import router as account_router
from .routes_admin import router as admin_router
from .routes_batches import router as batches_router
from .routes_lessons import router as lessons_router
from .routes_matching import router as matching_router
from .routes_review import router as review_router
from .routes_runs import router as runs_router
from .routes_settings import router as settings_router
from .runs import RunManager
from .samples import load_samples
from .security import (
    BodySizeLimitMiddleware,
    BodyTooLargeError,
    current_user_id,
    enforce_security,
    request_address,
)
from .settings import AppSettings, load_app_settings
from .store import AppStore
from .uploads import sweep_stale_batch_temp_files

_logger = logging.getLogger(__name__)
_RUN_POLL_PATH_RE = re.compile(r"^/api/runs(?:/[^/]+(?:/progress)?)?$")
# Per client address. Generous: the web pages poll and load page images on their own.
DEFAULT_REQUESTS_PER_MINUTE = 600
DEFAULT_BODY_READ_TIMEOUT_SECONDS = 120.0

_WEB_SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data: blob:; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "worker-src 'self' blob:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}

_INDEX_HTML_HEADERS: dict[str, str] = {
    **_WEB_SECURITY_HEADERS,
    "Cache-Control": "no-store, no-cache, must-revalidate",
}


class SignInPayload(BaseModel):
    """Sign-in request body."""

    password: str = Field(min_length=1, max_length=256)
    user_id: str | None = Field(default=None, min_length=1, max_length=128)


def _loop_exception_handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """Suppress client-drop socket reset tracebacks while forwarding all other loop errors."""
    if isinstance(context.get("exception"), (ConnectionResetError, BrokenPipeError)):
        return
    loop.default_exception_handler(context)


def _invalid_request_detail(exc: RequestValidationError) -> str:
    """Which fields are wrong and why, without repeating anything that was sent."""
    problems = []
    for error in exc.errors()[:3]:
        if error.get("type") == "json_invalid":
            problems.append("the body is not valid JSON")
            continue
        where = [str(part) for part in error.get("loc") or ()]
        field = ".".join(where[1:] or where)[:60]
        problems.append(f"{field}: {error.get('msg', 'not accepted')}")
    return f"Invalid request. {'; '.join(problems)}"


def _session_info(store: AppStore, user_id: str) -> dict[str, str]:
    account = store.get_account(user_id)
    return {"user_id": user_id, "role": account["role"] if account else ROLE_USER}


def _log_sign_in(store: AppStore, typed_name: str, outcome: str) -> None:
    """Record a sign-in or a failed one. An unknown name is not stored: it may be a password typed by mistake."""
    account = store.get_account(typed_name)
    name = typed_name if account else "unknown name"
    if outcome == "ok":
        store.log_activity(name, ACTION_SIGN_IN)
        return
    if outcome == "locked_out":
        reason = "too many attempts"
    elif account and not account["active"]:
        reason = "not accepted (account disabled)"
    else:
        reason = "not accepted"
    store.log_activity(name, ACTION_SIGN_IN_FAILED, detail=reason)


def create_app(
    settings: AppSettings | None = None,
    *,
    clock: Callable[[], float] | None = None,
    model_factory: Callable[[], ModelClient] | None = None,
    requests_per_minute: int = DEFAULT_REQUESTS_PER_MINUTE,
    body_read_timeout_seconds: float = DEFAULT_BODY_READ_TIMEOUT_SECONDS,
    public: PublicSettings | None = None,
    own_key_model_factory: Callable[[str, Any], ModelClient] | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application."""
    cfg = settings if settings is not None else load_app_settings()
    public = public if public is not None else load_public_settings()
    if public is not None:
        cfg = tighten(cfg, public)
    sweep_stale_batch_temp_files(cfg.data_dir / "batches")
    store = AppStore(cfg.data_dir / "app.sqlite", clock=clock)
    store.promote_owner_if_no_admin(cfg.default_user_id)
    run_manager = RunManager(
        settings=cfg, store=store, model_factory=model_factory, public=public,
        own_key_model_factory=own_key_model_factory,
    )
    quota = Quota(cfg.data_dir / "public_quota.json")
    run_manager.quota = quota
    name_key = secrets.token_bytes(32)  # hides typed names in the failure counts; a restart clears short lockouts

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> Any:
        asyncio.get_running_loop().set_exception_handler(_loop_exception_handler)
        data_lock = DataDirLock(cfg.data_dir)
        is_first_owner = data_lock.acquire()
        try:
            if is_first_owner:
                store.mark_running_runs_interrupted()
            sweeper = asyncio.create_task(_sweep_visitors(_app)) if public is not None else None
            yield
            if sweeper is not None:
                sweeper.cancel()
        finally:
            store.close()
            data_lock.release()

    async def _sweep_visitors(running: FastAPI) -> None:
        while True:
            await asyncio.to_thread(purge_visitors, running.state, public.data_ttl_minutes)
            await asyncio.sleep(300)

    app = FastAPI(
        title="HazSheet API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    app.state.settings = cfg
    app.state.rate_limiter = RateLimiter(requests_per_minute)
    app.state.body_read_timeout_seconds = body_read_timeout_seconds
    app.state.store = store
    app.state.run_manager = run_manager
    app.state.public = public
    app.state.archive = MockArchive(cfg.data_dir / "archive.sqlite")
    app.middleware("http")(enforce_security)
    app.add_middleware(BodySizeLimitMiddleware)

    logged_polls: set[str] = set()

    @app.middleware("http")
    async def _log_request_line(request: Request, call_next: Callable[[Request], Any]) -> Response:
        started = time.monotonic()
        response: Response = await call_next(request)
        elapsed = time.monotonic() - started
        path = request.url.path
        is_poll_2xx = (
            request.method == "GET"
            and 200 <= response.status_code < 300
            and _RUN_POLL_PATH_RE.match(path) is not None
        )
        if is_poll_2xx and path in logged_polls:
            return response
        if is_poll_2xx:
            logged_polls.add(path)
        else:
            logged_polls.clear()
        sys.stdout.write(f"{request.method} {path} -> {response.status_code} ({elapsed:.2f}s)\n")
        sys.stdout.flush()
        return response

    @app.exception_handler(BodyTooLargeError)
    async def _body_too_large_handler(_request: Request, _exc: BodyTooLargeError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={"detail": "Request body too large"},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": _invalid_request_detail(exc)},
        )

    @app.exception_handler(Exception)
    async def _safe_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error"},
        )

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/session", response_model=None)
    def sign_in(payload: SignInPayload, request: Request, response: Response) -> JSONResponse | dict[str, str]:
        if public is not None:  # no password sign in on the public site, so no admin account is reachable
            return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": "Not found"})
        target_user = (payload.user_id or cfg.default_user_id).strip()
        client_host = request.client.host if request.client and request.client.host else "local"
        outcome, raw_token = store.authenticate_and_create_session(
            target_user,
            payload.password,
            limit=cfg.failed_signin_limit,
            wait_seconds=cfg.failed_signin_wait_seconds,
            idle_minutes=cfg.session_idle_minutes,
            key=f"signin:{client_host}:{hmac.new(name_key, target_user.encode(), 'sha256').hexdigest()}",
            global_key="signin:__global__",
            global_limit=cfg.failed_signin_limit * 5,
        )
        if outcome == "no_user":
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"detail": "No password configured yet. Run: python -m app.api.set_password"},
            )
        if outcome != "no_user":
            _log_sign_in(store, target_user, outcome)
        if outcome == "locked_out":
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Too many failed sign-in attempts; wait before trying again."},
            )
        if outcome != "ok" or raw_token is None:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "Invalid credentials."},
            )

        response.set_cookie(
            key=cfg.cookie_name,
            value=raw_token,
            httponly=True,
            samesite="strict",
            secure=False,
            path="/",
        )
        return _session_info(store, target_user)

    @app.get("/api/public")
    def public_info() -> dict[str, Any]:
        """What a signed-out page may know. No key, model setting or count is given out."""
        if public is None:
            return {"public": False}
        return {
            "public": True,
            "samples": [sample.public() for sample in load_samples()],
            "limits": {
                "max_files_per_run": public.max_files_per_run,
                "max_file_bytes": public.max_file_bytes,
                "max_pages_per_file": public.max_pages_per_file,
                "runs_per_visitor_per_minute": public.runs_per_visitor_per_minute,
                "runs_per_visitor_per_day": public.runs_per_visitor_per_day,
                "data_ttl_minutes": public.data_ttl_minutes,
            },
        }

    @app.post("/api/session/visitor", response_model=None)
    def start_visit(request: Request, response: Response) -> JSONResponse | dict[str, str]:
        if public is None:
            return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": "Not found"})
        if quota.take(
            "visitor", request_address(request),
            per_address=public.visitors_per_address_per_day, total=public.visitors_per_day,
        ):
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "The demo has had its visitors for today. Please come back tomorrow."},
            )
        user_id, password = new_visitor(store)
        _, raw_token = store.authenticate_and_create_session(
            user_id, password, limit=1, wait_seconds=1, idle_minutes=cfg.session_idle_minutes,
            key=f"visitor:{user_id}", global_key="visitor:__global__", global_limit=1_000_000,
        )
        response.set_cookie(
            key=cfg.cookie_name, value=raw_token or "", httponly=True, samesite="strict", secure=True, path="/",
        )
        return _session_info(store, user_id)

    @app.get("/api/session")
    def who_am_i(user_id: str = Depends(current_user_id)) -> dict[str, str]:
        return _session_info(store, user_id)

    @app.delete("/api/session")
    def sign_out(request: Request, response: Response, _user_id: str = Depends(current_user_id)) -> dict[str, bool]:
        raw_token = request.cookies.get(cfg.cookie_name) or ""
        store.delete_session(raw_token)
        response.delete_cookie(key=cfg.cookie_name, path="/", httponly=True, samesite="strict")
        return {"signed_out": True}

    app.include_router(batches_router)
    app.include_router(runs_router)
    app.include_router(settings_router)
    app.include_router(review_router)
    app.include_router(matching_router)
    app.include_router(meta_router)
    app.include_router(account_router)
    app.include_router(admin_router)
    app.include_router(lessons_router)

    dist_dir = cfg.web_dist_dir.resolve()
    index_file = dist_dir / "index.html"
    if not index_file.is_file():
        _logger.warning("Web UI build directory missing at %s; serving API only.", dist_dir)

    async def _serve_web(request: Request) -> Response:
        req_path = request.url.path
        if req_path == "/api" or req_path.startswith("/api/") or req_path in ("/docs", "/redoc", "/openapi.json"):
            return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": "Not found"})
        if not index_file.is_file():
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"detail": "Web UI not built"},
                headers=_WEB_SECURITY_HEADERS,
            )
        rel = req_path.lstrip("/")
        if rel:
            candidate = (dist_dir / rel).resolve()
            if candidate.is_relative_to(dist_dir) and candidate.is_file():
                if candidate == index_file:
                    return _index_page()
                headers = _WEB_SECURITY_HEADERS
                return FileResponse(candidate, headers=headers)
        if req_path.startswith("/assets/"):
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"detail": "Asset not found"},
                headers=_WEB_SECURITY_HEADERS,
            )
        return _index_page()

    def _index_page() -> Response:
        if public is None:
            return FileResponse(index_file, headers=_INDEX_HTML_HEADERS)
        # link previews need a full address for the share picture
        page = index_file.read_text(encoding="utf-8").replace('content="/share.png"', f'content="https://{public.host}/share.png"')
        return HTMLResponse(page, headers=_INDEX_HTML_HEADERS)

    app.router.routes.append(Route("/", _serve_web, methods=["GET", "HEAD"]))
    app.router.routes.append(Route("/{full_path:path}", _serve_web, methods=["GET", "HEAD"]))

    return app
