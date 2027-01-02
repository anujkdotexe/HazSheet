"""The app on Vercel. Any instance can answer any request.

Each visitor has a workspace (app/cloud/workspace.py) named by a random cookie, and the ordinary app is built over
that folder. Nothing runs after a response is sent: starting a run only records it, and the browser then calls
POST /api/runs/{id}/drive, which does the run inside that request while saving progress for the other requests.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import secrets
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import replace
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

from app.api.app import create_app
from app.api.public import PublicSettings, load_public_settings
from app.api.settings import AppSettings, load_app_settings

from .redis import RedisUnavailableError, SpendMeter, redis_settings
from .workspace import WorkspaceStore

_COOKIE = "hz_workspace"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")
_DRIVE_RE = re.compile(r"^/api/runs/([A-Za-z0-9_-]+)/drive$")
_STOP_RE = re.compile(r"^/api/runs/([A-Za-z0-9_-]+)/stop$")
_RUN_SECONDS = 270  # the run is asked to stop here, inside the function's 300 second limit
_LEASE_SECONDS = 300
_SAVE_EVERY_SECONDS = 2.0
_MAX_CACHED = 20


class CloudSite:
    def __init__(
        self,
        store: WorkspaceStore,
        public: PublicSettings,
        *,
        root: Path,
        settings: AppSettings | None = None,
        app_options: dict[str, Any] | None = None,
    ) -> None:
        self._store = store
        self._public = public
        self._root = root
        self._settings = settings or load_app_settings()
        self._options = app_options or {}
        limit = os.environ.get("SDS_MONTHLY_LIMIT_USD")
        self._spend = SpendMeter(float(limit) if limit else public.monthly_limit_usd)
        self._apps: dict[str, tuple[int, Any]] = {}  # workspace: (version the folder holds, app)
        self._locks: dict[str, asyncio.Lock] = {}
        self._driving: set[str] = set()

    async def __call__(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                await send({"type": message["type"] + ".complete"})
                if message["type"] == "lifespan.shutdown":
                    return
        if scope["type"] != "http":
            return
        try:
            await self._handle(scope, receive, send)
        except RedisUnavailableError:
            await _json(send, 503, {"detail": "The demo cannot check its limits just now. Please try again soon."})

    async def _handle(self, scope: dict[str, Any], receive: Callable, send: Callable) -> None:
        method, path = scope["method"], scope["path"]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if path == "/api/cron/purge":
            await self._purge(headers, send)
            return
        cookie = SimpleCookie(headers.get("cookie", "")).get(_COOKIE)
        workspace = cookie.value if cookie and _ID_RE.match(cookie.value) else None
        state = await asyncio.to_thread(self._store.state, workspace) if workspace else None

        if method == "POST" and path == "/api/session/visitor":
            await self._new_visit(scope, receive, send)
        elif workspace is None or state is None or not path.startswith("/api/"):
            await self._app("blank", 0)(scope, receive, send)  # pages, public information, and "not signed in"
        elif method in ("GET", "HEAD"):
            await self._read(workspace, state, scope, receive, send)
        elif _DRIVE_RE.match(path):
            await self._drive(workspace, scope, receive, send)
        elif state["running"] and _STOP_RE.match(path):
            await asyncio.to_thread(self._store.request_stop, workspace)
            await _json(send, 200, {"run_id": _STOP_RE.match(path)[1], "stop_requested": True, "status": "running"})
        elif state["running"]:
            await _json(send, 409, {"detail": "A run is in progress. Wait for it to finish or stop it."})
        else:
            await self._change(workspace, scope, receive, send)

    def _lock(self, workspace: str) -> asyncio.Lock:
        return self._locks.setdefault(workspace, asyncio.Lock())

    def _app(self, workspace: str, version: int) -> Any:
        cached = self._apps.get(workspace)
        if cached and cached[0] == version:
            return cached[1]
        folder = self._root / workspace
        app = create_app(
            replace(self._settings, data_dir=folder, session_idle_minutes=self._public.data_ttl_minutes),
            public=self._public, **self._options,
        )
        manager = app.state.run_manager
        manager.deferred = True
        manager.spend = self._spend
        manager.quota.require_shared = True
        self._apps[workspace] = (version, app)
        return app

    def _forget(self, workspace: str) -> None:
        cached = self._apps.pop(workspace, None)
        if cached:
            cached[1].state.store.close()

    async def _current(self, workspace: str, state: dict[str, Any]) -> Any:
        """The app over an up to date folder. Call with the workspace's lock held."""
        cached = self._apps.get(workspace)
        if workspace not in self._driving and (cached is None or cached[0] != state["version"]):
            self._forget(workspace)
            while len(self._apps) >= _MAX_CACHED:
                oldest = next((name for name in self._apps if name not in self._driving), None)
                if oldest is None:
                    break
                self._forget(oldest)
                shutil.rmtree(self._root / oldest, ignore_errors=True)
            await asyncio.to_thread(self._store.load, workspace, self._root / workspace)
        app = self._app(workspace, self._apps.get(workspace, (state["version"], None))[0])
        if state["abandoned"]:  # the request that was doing the run ended without finishing it
            app.state.store.mark_running_runs_interrupted()
            await self._save(workspace)
            await asyncio.to_thread(self._store.release, workspace)
        return app

    async def _save(self, workspace: str) -> None:
        version = await asyncio.to_thread(self._store.save, workspace, self._root / workspace)
        cached = self._apps.get(workspace)
        if cached:
            self._apps[workspace] = (version, cached[1])

    async def _read(self, workspace: str, state: dict[str, Any], scope: Any, receive: Any, send: Any) -> None:
        async with self._lock(workspace):
            app = await self._current(workspace, state)
            await app(scope, receive, send)

    async def _change(self, workspace: str, scope: Any, receive: Any, send: Any) -> None:
        async with self._lock(workspace):
            # hold the run's place while changing, so another instance cannot change the same files
            if not await asyncio.to_thread(self._store.claim, workspace, 60):
                await _json(send, 409, {"detail": "Another change is being saved. Try again."})
                return
            held = _Held(send)
            try:
                state = await asyncio.to_thread(self._store.state, workspace)
                app = await self._current(workspace, {**state, "abandoned": False})
                await app(scope, receive, held.send)
                await self._save(workspace)
            finally:
                await asyncio.to_thread(self._store.release, workspace)
        await held.flush()  # answer only once the change is saved, so the next request sees it

    async def _new_visit(self, scope: Any, receive: Any, send: Any) -> None:
        await asyncio.to_thread(self._store.purge_expired)
        workspace = secrets.token_urlsafe(24)
        app = self._app(workspace, 0)
        held = _Held(send)
        await app(scope, receive, held.send)
        if held.status == 200:
            await asyncio.to_thread(self._store.create, workspace, self._public.data_ttl_minutes * 60)
            await self._save(workspace)
            held.add_cookie(f"{_COOKIE}={workspace}; HttpOnly; Path=/; SameSite=strict; Secure")
        else:
            self._forget(workspace)
            shutil.rmtree(self._root / workspace, ignore_errors=True)
        await held.flush()

    async def _drive(self, workspace: str, scope: Any, receive: Any, send: Any) -> None:
        async with self._lock(workspace):
            if not await asyncio.to_thread(self._store.claim, workspace, _LEASE_SECONDS):
                await _json(send, 409, {"detail": "This run is already being done."})
                return
            try:
                state = await asyncio.to_thread(self._store.state, workspace)
                app = await self._current(workspace, {**state, "abandoned": False})
            except BaseException:
                await asyncio.to_thread(self._store.release, workspace)
                raise
            self._driving.add(workspace)
        held = _Held(send)
        run_id = _DRIVE_RE.match(scope["path"])[1]
        run_dir = self._root / workspace / "runs" / run_id
        work = asyncio.ensure_future(app(scope, receive, held.send))
        try:
            elapsed = 0.0
            while not work.done():
                await asyncio.wait({work}, timeout=_SAVE_EVERY_SECONDS)
                elapsed += _SAVE_EVERY_SECONDS
                state = await asyncio.to_thread(self._store.state, workspace)
                if run_dir.is_dir() and (elapsed >= _RUN_SECONDS or (state and state["stop_requested"])):
                    (run_dir / "STOP").write_text("stop\n", encoding="utf-8")
                if not work.done():
                    await self._save(workspace)
            await work
            await self._save(workspace)
        finally:
            self._driving.discard(workspace)
            await asyncio.to_thread(self._store.release, workspace)
        await held.flush()

    async def _purge(self, headers: dict[str, str], send: Any) -> None:
        secret = os.environ.get("CRON_SECRET", "")
        if not secret or not hmac.compare_digest(headers.get("authorization", ""), f"Bearer {secret}"):
            await _json(send, 404, {"detail": "Not found"})
            return
        await _json(send, 200, {"purged": await asyncio.to_thread(self._store.purge_expired)})


class _Held:
    """A response kept back until the workspace is saved."""

    def __init__(self, send: Callable) -> None:
        self._send = send
        self._messages: list[dict[str, Any]] = []
        self.status = 0

    async def send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
        self._messages.append(message)

    def add_cookie(self, value: str) -> None:
        start = self._messages[0]
        start["headers"] = [*start.get("headers", []), (b"set-cookie", value.encode("latin-1"))]

    async def flush(self) -> None:
        for message in self._messages:
            await self._send(message)


async def _json(send: Callable, status: int, body: dict[str, Any]) -> None:
    data = json.dumps(body).encode()
    await send({
        "type": "http.response.start",
        "status": status,
        "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")],
    })
    await send({"type": "http.response.body", "body": data})


def build_site() -> CloudSite:
    """The site from the environment, refusing to start without the stores that hold its limits and data."""
    public = load_public_settings()
    url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    missing = [
        name
        for name, present in (
            ("HAZSHEET_PUBLIC=1 and HAZSHEET_PUBLIC_HOST", public is not None),
            ("DATABASE_URL", bool(url)),
            ("KV_REST_API_URL and KV_REST_API_TOKEN", redis_settings() is not None),
        )
        if not present
    ]
    if missing:
        raise RuntimeError(f"Set these before starting: {', '.join(missing)}.")
    root = Path(tempfile.gettempdir()) / "hazsheet"
    # the only writable place; the monthly cap that holds is in Redis, this file is per instance
    os.environ.setdefault("SDS_MONTHLY_LEDGER_PATH", str(root / "monthly_spend.jsonl"))
    return CloudSite(WorkspaceStore.postgres(url), public, root=root)
