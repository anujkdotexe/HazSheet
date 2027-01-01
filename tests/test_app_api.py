"""Tests for app.api skeleton, configuration, sign-in, security, and set_password."""

from __future__ import annotations

import io
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.routing import APIRoute

from app.api import AppSettings, create_app
from app.api.__main__ import main as api_main
from app.api.set_password import main as set_password_main
from app.api.store import AppStore


class _FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_settings(data_dir: Path, **overrides: object) -> AppSettings:
    defaults: dict[str, object] = {
        "port": 8000,
        "data_dir": data_dir,
        "session_idle_minutes": 30,
        "failed_signin_limit": 3,
        "failed_signin_wait_seconds": 60,
        "min_password_length": 8,
    }
    defaults.update(overrides)
    return AppSettings(**defaults)  # type: ignore[arg-type]


class _AppClient:
    """Thin synchronous wrapper around httpx.AsyncClient + ASGITransport using anyio."""

    def __init__(self, app: object, *, base_url: str = "http://127.0.0.1:8000") -> None:
        self._app = app
        self._base_url = base_url
        self._cookies: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> httpx.Response:
        import anyio

        async def _run() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)  # type: ignore[arg-type]
            async with httpx.AsyncClient(
                transport=transport,
                base_url=self._base_url,
                cookies=self._cookies if cookies is None else cookies,
            ) as client:
                resp = await client.request(method, path, json=json_body, headers=headers)
                if cookies is None:
                    for k, v in resp.cookies.items():
                        self._cookies[k] = v
                    if "set-cookie" in resp.headers and "Max-Age=0" in resp.headers["set-cookie"]:
                        self._cookies.clear()
                return resp

        return anyio.run(_run)


class TestAppApi(unittest.TestCase):
    """Tests for app/api authentication, session lifecycle, security headers, and CLI."""

    def _make_app(self, settings: AppSettings, *, clock: object = None) -> object:
        app = create_app(settings, clock=clock)  # type: ignore[arg-type]
        self.addCleanup(app.state.store.close)
        return app

    def test_no_password_set_yet_refuses_signin_naming_command(self) -> None:
        td = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = self._make_app(_make_settings(td))
        client = _AppClient(app)
        health = client.request("GET", "/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"status": "ok"})

        resp = client.request("POST", "/api/session", json_body={"password": "any-password"})
        self.assertEqual(resp.status_code, 503)
        self.assertIn("python -m app.api.set_password", resp.json()["detail"])

    def test_signin_who_signout_and_token_reuse_blocked(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        clock = _FakeClock()
        with AppStore(data_dir / "app.sqlite", clock=clock) as store:
            store.set_password("owner", "correct-horse-99")

        app = self._make_app(_make_settings(data_dir), clock=clock)
        client = _AppClient(app)

        signin = client.request("POST", "/api/session", json_body={"password": "correct-horse-99"})
        self.assertEqual(signin.status_code, 200)
        self.assertEqual(signin.json(), {"user_id": "owner", "role": "admin"})
        set_cookie = signin.headers.get("set-cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("samesite=strict", set_cookie.lower())
        raw_token = signin.cookies.get("sds_session")
        assert raw_token is not None

        who = client.request("GET", "/api/session")
        self.assertEqual(who.status_code, 200)
        self.assertEqual(who.json(), {"user_id": "owner", "role": "admin"})

        # Database holds no password and no raw token
        conn = sqlite3.connect(str(data_dir / "app.sqlite"))
        rows_u = conn.execute("SELECT user_id, password_hash, salt FROM users").fetchall()
        rows_s = conn.execute("SELECT token_hash, user_id FROM sessions").fetchall()
        conn.close()
        self.assertEqual(len(rows_u), 1)
        self.assertNotIn("correct-horse-99", repr(rows_u))
        self.assertEqual(len(rows_s), 1)
        self.assertNotEqual(rows_s[0][0], raw_token)
        self.assertNotIn(raw_token, repr(rows_s))

        signout = client.request("DELETE", "/api/session")
        self.assertEqual(signout.status_code, 200)
        self.assertEqual(signout.json(), {"signed_out": True})

        # Reusing the old token after sign-out must return 401
        reuse = client.request("GET", "/api/session", cookies={"sds_session": raw_token})
        self.assertEqual(reuse.status_code, 401)

    def test_wrong_password_lockout_and_expiry_with_fake_clock(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        clock = _FakeClock()
        with AppStore(data_dir / "app.sqlite", clock=clock) as store:
            store.set_password("owner", "secret-pass-123")

        settings = _make_settings(
            data_dir,
            session_idle_minutes=10,
            failed_signin_limit=3,
            failed_signin_wait_seconds=60,
        )
        app = self._make_app(settings, clock=clock)
        client = _AppClient(app)

        r1 = client.request("POST", "/api/session", json_body={"password": "wrong"})
        r2 = client.request("POST", "/api/session", json_body={"user_id": "other", "password": "wrong"})
        # Same message whatever was wrong
        self.assertEqual(r1.status_code, 401)
        self.assertEqual(r2.status_code, 401)
        self.assertEqual(r1.json(), r2.json())

        for _ in range(2):  # the second and third wrong password of this name ("other" is counted apart)
            self.assertEqual(client.request("POST", "/api/session", json_body={"password": "wrong"}).status_code, 401)

        # The next attempt is locked out even with correct password
        locked = client.request("POST", "/api/session", json_body={"password": "secret-pass-123"})
        self.assertEqual(locked.status_code, 429)

        # Advance past wait window -> sign-in succeeds
        clock.advance(61)
        ok = client.request("POST", "/api/session", json_body={"password": "secret-pass-123"})
        self.assertEqual(ok.status_code, 200)

        # Idle for 11 minutes -> session expires
        clock.advance(11 * 60)
        expired = client.request("GET", "/api/session")
        self.assertEqual(expired.status_code, 401)

    def test_set_password_cli_ends_existing_sessions_and_uses_getpass(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        clock = _FakeClock()
        with AppStore(data_dir / "app.sqlite", clock=clock) as store:
            store.set_password("owner", "initial-pass-1")

        app = self._make_app(_make_settings(data_dir), clock=clock)
        client = _AppClient(app)
        self.assertEqual(
            client.request("POST", "/api/session", json_body={"password": "initial-pass-1"}).status_code,
            200,
        )
        self.assertEqual(client.request("GET", "/api/session").status_code, 200)

        # Change password via CLI (using getpass) -> ends existing sessions
        buf = io.StringIO()
        with (
            patch("getpass.getpass", side_effect=["updated-pass-2", "updated-pass-2"]),
            patch("sys.stdout", buf),
        ):
            rc = set_password_main(["--data-dir", str(data_dir)])
        self.assertEqual(rc, 0)
        self.assertNotIn("updated-pass-2", buf.getvalue())

        # Old session is gone
        self.assertEqual(client.request("GET", "/api/session").status_code, 401)
        # New password works
        self.assertEqual(
            client.request("POST", "/api/session", json_body={"password": "updated-pass-2"}).status_code,
            200,
        )

    def test_bad_host_bad_origin_docs_off_and_deny_by_default_route_walk(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with AppStore(data_dir / "app.sqlite") as store:
            store.set_password("owner", "valid-pass-123")

        app = self._make_app(_make_settings(data_dir))
        client = _AppClient(app)

        # Add path-parameter and {name:path} routes to verify deny-by-default covers them
        @app.get("/api/items/{item_id}")  # type: ignore[union-attr]
        def _item_route(item_id: str) -> dict[str, str]:
            return {"item_id": item_id}

        @app.get("/api/files/{name:path}")  # type: ignore[union-attr]
        def _file_route(name: str) -> dict[str, str]:
            return {"name": name}

        self.assertEqual(client.request("GET", "/api/items/42", cookies={}).status_code, 401)
        self.assertEqual(client.request("GET", "/api/files/dir/doc.pdf", cookies={}).status_code, 401)

        # Docs and OpenAPI routes are switched off (401 without session, 404 with session)
        self.assertEqual(
            client.request("POST", "/api/session", json_body={"password": "valid-pass-123"}).status_code,
            200,
        )
        for doc_path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(client.request("GET", doc_path, cookies={}).status_code, 401)
            self.assertEqual(client.request("GET", doc_path).status_code, 404)

        # Bad Host header refused
        bad_host = client.request("GET", "/api/health", headers={"Host": "evil.example:8000"})
        self.assertIn(bad_host.status_code, (400, 403))

        # Bad Origin on state-changing request refused
        bad_origin = client.request(
            "POST",
            "/api/session",
            json_body={"password": "valid-pass-123"},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(bad_origin.status_code, 403)

        # Walk every route in app.routes outside the explicit open list -> must return 401 without session
        open_routes = {
            ("GET", "/api/health"),
            ("POST", "/api/session"),
            ("GET", "/api/public"),  # says only whether this is a public site, and its limits
            ("POST", "/api/session/visitor"),  # 404 unless public mode is on
        }
        checked = 0
        for route in app.routes:
            if not isinstance(route, APIRoute):
                continue
            filled_path = re.sub(r"\{[^}]+\}", "sample", route.path)
            for method in sorted(route.methods or ()):
                if method in ("HEAD", "OPTIONS"):
                    continue
                if (method, route.path) in open_routes:
                    continue
                resp = client.request(method, filled_path, cookies={})
                self.assertEqual(resp.status_code, 401, f"{method} {filled_path} returned {resp.status_code}")
                checked += 1
        self.assertGreaterEqual(checked, 4)

    def test_validation_error_422_does_not_echo_request_or_exceed_max_length(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with AppStore(data_dir / "app.sqlite") as store:
            store.set_password("owner", "valid-pass-123")
        app = self._make_app(_make_settings(data_dir))
        client = _AppClient(app)

        for body, secret in (
            ({"password": 123456789012}, "123456789012"),
            ({"wrong_field": "secret_val"}, "secret_val"),
            ({"password": "x" * 300}, "x" * 50),
            ({"password": "ok", "user_id": "u" * 200}, "u" * 50),
        ):
            resp = client.request("POST", "/api/session", json_body=body)  # type: ignore[arg-type]
            self.assertEqual(resp.status_code, 422)
            self.assertNotIn(secret, resp.text)

    def test_concurrent_wrong_guesses_and_parallel_signed_in_requests(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with AppStore(data_dir / "app.sqlite") as store:
            store.set_password("owner", "real-secret-99")
        settings = _make_settings(data_dir, failed_signin_limit=5, failed_signin_wait_seconds=60)
        app = self._make_app(settings)

        def _wrong_guess(_idx: int) -> int:
            return _AppClient(app).request("POST", "/api/session", json_body={"password": "wrong"}).status_code

        with ThreadPoolExecutor(max_workers=12) as pool:
            statuses = list(pool.map(_wrong_guess, range(60)))
        self.assertEqual(statuses.count(500), 0, statuses)
        self.assertEqual(statuses.count(503), 0, statuses)
        self.assertLessEqual(statuses.count(401), 5, statuses)
        self.assertEqual(statuses.count(401) + statuses.count(429), 60, statuses)

        data_dir2 = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with AppStore(data_dir2 / "app.sqlite") as store2:
            store2.set_password("owner", "real-secret-99")
        app2 = self._make_app(_make_settings(data_dir2))
        login = _AppClient(app2).request("POST", "/api/session", json_body={"password": "real-secret-99"})
        self.assertEqual(login.status_code, 200)
        tok = login.cookies["sds_session"]

        def _who(_idx: int) -> int:
            return _AppClient(app2).request("GET", "/api/session", cookies={"sds_session": tok}).status_code

        with ThreadPoolExecutor(max_workers=12) as pool:
            who_statuses = list(pool.map(_who, range(80)))
        self.assertEqual(who_statuses.count(200), 80, who_statuses)

    def test_one_names_wrong_passwords_do_not_lock_another_at_the_same_address(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with AppStore(data_dir / "app.sqlite") as store:
            store.set_password("owner", "real-secret-99")
        client = _AppClient(self._make_app(_make_settings(data_dir, failed_signin_limit=3, failed_signin_wait_seconds=60)))

        def _sign_in(user_id: str, password: str) -> int:
            return client.request("POST", "/api/session", json_body={"user_id": user_id, "password": password}).status_code

        self.assertEqual([_sign_in("someone", "wrong") for _ in range(4)], [401, 401, 401, 429])
        self.assertEqual(_sign_in("owner", "real-secret-99"), 200)

    def test_an_invalid_request_names_the_field_and_not_the_value(self) -> None:
        data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        client = _AppClient(self._make_app(_make_settings(data_dir)))
        answer = client.request("POST", "/api/session", json_body={"password": 1234567, "made_up": "secret-word"})
        self.assertEqual(answer.status_code, 422)
        detail = answer.json()["detail"]
        self.assertIn("password:", detail)
        self.assertNotIn("1234567", detail)
        self.assertNotIn("secret-word", detail)

    def test_cli_port_override_used_for_host_and_origin(self) -> None:
        captured: dict[str, object] = {}

        def _fake_uvicorn_run(app_obj: object, **kwargs: object) -> None:
            captured["app"] = app_obj
            captured["kwargs"] = kwargs

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            with patch("app.api.__main__.uvicorn.run", side_effect=_fake_uvicorn_run):
                rc = api_main(["--port", "8765", "--data-dir", tmp])
            self.assertEqual(rc, 0)
            served_app = captured["app"]
            self.addCleanup(served_app.state.store.close)  # type: ignore[attr-defined]
            client = _AppClient(served_app, base_url="http://127.0.0.1:8765")
            self.assertEqual(client.request("GET", "/api/health").status_code, 200)
            bad_origin = client.request(
                "POST",
                "/api/session",
                json_body={"password": "x"},
                headers={"Origin": "http://127.0.0.1:8000"},
            )
            self.assertEqual(bad_origin.status_code, 403)
            good_origin = client.request(
                "POST",
                "/api/session",
                json_body={"password": "x"},
                headers={"Origin": "http://127.0.0.1:8765"},
            )
            self.assertNotEqual(good_origin.status_code, 403)

    def test_non_loopback_host_refused(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            api_main(["--host", "0.0.0.0"])
        self.assertNotEqual(ctx.exception.code, 0)

    def test_second_server_on_same_data_folder_prints_one_line_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            data_dir = Path(tmp) / "data"
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s1, socket.socket(
                socket.AF_INET, socket.SOCK_STREAM
            ) as s2:
                s1.bind(("127.0.0.1", 0))
                s2.bind(("127.0.0.1", 0))
                port1 = s1.getsockname()[1]
                port2 = s2.getsockname()[1]

            p1 = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "app.api",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port1),
                    "--data-dir",
                    str(data_dir),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 10.0
                ready = False
                while time.monotonic() < deadline:
                    try:
                        resp = httpx.get(f"http://127.0.0.1:{port1}/api/health", timeout=0.5)
                        if resp.status_code == 200:
                            ready = True
                            break
                    except httpx.HTTPError:
                        time.sleep(0.1)
                self.assertTrue(ready, "Server 1 did not become ready in time")

                for second_port in (port1, port2):
                    second = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "app.api",
                            "--host",
                            "127.0.0.1",
                            "--port",
                            str(second_port),
                            "--data-dir",
                            str(data_dir),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        check=False,
                    )
                    self.assertNotEqual(second.returncode, 0)
                    output = (second.stdout or "") + (second.stderr or "")
                    self.assertIn("Another server is already running on data folder", output)
                    self.assertNotIn("Traceback", output)
                    self.assertEqual(len(output.strip().splitlines()), 1, output)
            finally:
                p1.terminate()
                p1.wait(timeout=5)

    def test_loop_exception_handler_suppresses_connection_reset_only(self) -> None:
        from unittest.mock import MagicMock

        from app.api.app import _loop_exception_handler

        fake_loop = MagicMock()
        _loop_exception_handler(fake_loop, {"exception": ConnectionResetError(10054, "forcibly closed")})
        _loop_exception_handler(fake_loop, {"exception": BrokenPipeError("broken pipe")})
        fake_loop.default_exception_handler.assert_not_called()

        other_ctx = {"exception": RuntimeError("unexpected failure")}
        _loop_exception_handler(fake_loop, other_ctx)
        fake_loop.default_exception_handler.assert_called_once_with(other_ctx)


if __name__ == "__main__":
    unittest.main()
