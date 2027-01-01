"""Tests for GET /api/meta, explicit SDS_DEV_ORIGIN, and static web/dist serving."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api import AppSettings, create_app
from app.api.settings import load_app_settings
from app.api.store import AppStore
from tests.test_app_api import _AppClient


class TestWebServingAndMeta(unittest.TestCase):
    def _setup_app(
        self,
        *,
        dev_origin: str = "",
        web_dist_dir: Path | None = None,
    ) -> tuple[object, _AppClient]:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dist = web_dist_dir if web_dist_dir is not None else (tmp / "missing_dist")
        settings = AppSettings(
            data_dir=tmp / "app_data",
            dev_origin=dev_origin,
            web_dist_dir=dist,
        )
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.close()
        app = create_app(settings=settings)
        self.addCleanup(app.state.store.close)
        self.addCleanup(app.state.run_manager.join_all)
        alice = _AppClient(app)
        return app, alice


    def test_dev_origin_off_by_default_and_allows_explicit_loopback_only(self) -> None:
        # Default: dev_origin empty -> 127.0.0.1:5173 refused (403).
        _, client_off = self._setup_app(dev_origin="")
        r_refused = client_off.request(
            "POST",
            "/api/session",
            json_body={"user_id": "alice", "password": "AlicePass123!"},
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        self.assertEqual(r_refused.status_code, 403)

        # Explicit dev_origin=http://127.0.0.1:5173 -> allowed, other origins still refused.
        _, client_on = self._setup_app(dev_origin="http://127.0.0.1:5173")
        r_allowed = client_on.request(
            "POST",
            "/api/session",
            json_body={"user_id": "alice", "password": "AlicePass123!"},
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        self.assertEqual(r_allowed.status_code, 200, r_allowed.text)

        for bad_origin in ("http://evil.example:5173", "http://127.0.0.1:9999", "https://127.0.0.1:5173"):
            r_bad = client_on.request(
                "POST",
                "/api/session",
                json_body={"user_id": "alice", "password": "AlicePass123!"},
                headers={"Origin": bad_origin},
            )
            self.assertEqual(r_bad.status_code, 403, f"Expected 403 for {bad_origin}")

        # load_app_settings refuses non-loopback SDS_DEV_ORIGIN.
        with (
            patch.dict(os.environ, {"SDS_DEV_ORIGIN": "https://evil.example:5173"}, clear=False),
            self.assertRaises(ValueError),
        ):
            load_app_settings()

    def test_static_serving_missing_and_present_with_strict_headers(self) -> None:
        # Missing web/dist: app starts, logs warning, /api/health works, / returns 404.
        with self.assertLogs("app.api.app", level="WARNING") as cm:
            _, client_missing = self._setup_app()
        self.assertTrue(any("dist" in msg.lower() for msg in cm.output))
        self.assertEqual(client_missing.request("GET", "/api/health").json(), {"status": "ok"})
        self.assertEqual(client_missing.request("GET", "/").status_code, 404)
        self.assertEqual(client_missing.request("GET", "/api/batches").status_code, 401)

        # Present web/dist: /, /assets/*, SPA fallback open with strict headers; /api stays closed.
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dist = tmp / "dist"
        assets = dist / "assets"
        assets.mkdir(parents=True)
        (dist / "index.html").write_text("<!doctype html><html><body><div id='root'></div></body></html>", encoding="utf-8")
        (assets / "main.js").write_text("console.log('ok');", encoding="utf-8")
        (tmp / "secret.txt").write_text("secret", encoding="utf-8")

        _, client = self._setup_app(web_dist_dir=dist)

        r_root = client.request("GET", "/")
        self.assertEqual(r_root.status_code, 200)
        self.assertIn("<div id='root'></div>", r_root.text)
        csp = r_root.headers.get("content-security-policy", "")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("font-src 'self'", csp)
        self.assertNotIn("'unsafe-inline'", csp)

        # Bundled font files are served with a font content type under the strict CSP.
        fonts_dir = dist / "fonts"
        fonts_dir.mkdir(parents=True, exist_ok=True)
        (fonts_dir / "sample.woff2").write_bytes(b"wOF2\x00\x01\x00\x00")
        r_font = client.request("GET", "/fonts/sample.woff2")
        self.assertEqual(r_font.status_code, 200)
        self.assertIn("font", r_font.headers.get("content-type", "").lower())
        self.assertIn("font-src 'self'", r_font.headers.get("content-security-policy", ""))
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(r_root.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r_root.headers.get("referrer-policy"), "no-referrer")

        r_asset = client.request("GET", "/assets/main.js")
        self.assertEqual(r_asset.status_code, 200)
        self.assertIn("console.log('ok');", r_asset.text)
        self.assertEqual(r_asset.headers.get("x-content-type-options"), "nosniff")

        r_spa = client.request("GET", "/review/rec_123")
        self.assertEqual(r_spa.status_code, 200)
        self.assertIn("<div id='root'></div>", r_spa.text)

        # /api stays closed without session.
        self.assertEqual(client.request("GET", "/api/batches").status_code, 401)
        self.assertEqual(client.request("GET", "/api/meta").status_code, 401)

        # Traversal outside dist cannot leak sibling file.
        r_trav = client.request("GET", "/assets/../secret.txt")
        self.assertNotIn("secret", r_trav.text)

        # index.html (both / and /index.html and SPA fallback) is served with no-cache.
        self.assertIn("no-cache", r_root.headers.get("cache-control", "").lower())
        self.assertIn("no-cache", r_spa.headers.get("cache-control", "").lower())
        r_index = client.request("GET", "/index.html")
        self.assertEqual(r_index.status_code, 200)
        self.assertIn("no-cache", r_index.headers.get("cache-control", "").lower())

        # Missing /assets/* returns 404, not index.html.
        r_missing_asset = client.request("GET", "/assets/PageViewer-oldhash.js")
        self.assertEqual(r_missing_asset.status_code, 404)
        self.assertNotIn("<div id='root'></div>", r_missing_asset.text)


if __name__ == "__main__":
    unittest.main()
