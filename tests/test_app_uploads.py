"""Tests for batch uploads, filename sanitisation, streaming limits, Excel lists, and pre-check."""

from __future__ import annotations

import io
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import anyio
import httpx
import openpyxl
from openpyxl.styles import PatternFill
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from app.api.uploads import batch_dir, batch_files_dir, sanitise_display_filename
from sds_core.io.excel_io import read_input_list


def _make_settings(data_dir: Path, **overrides: object) -> AppSettings:
    defaults: dict[str, object] = {
        "port": 8000,
        "data_dir": data_dir,
        "session_idle_minutes": 30,
        "failed_signin_limit": 5,
        "failed_signin_wait_seconds": 60,
        "min_password_length": 8,
    }
    defaults.update(overrides)
    return AppSettings(**defaults)  # type: ignore[arg-type]


class _AppClient:
    """Thin synchronous wrapper around httpx.AsyncClient + ASGITransport."""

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
        files: list[tuple[str, tuple[str, bytes, str]]] | dict[str, tuple[str, bytes, str]] | None = None,
    ) -> httpx.Response:
        async def _send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url=self._base_url,
                cookies=self._cookies,
            ) as client:
                resp = await client.request(method, path, json=json_body, files=files)
                for k, v in resp.cookies.items():
                    self._cookies[k] = v
                if method == "DELETE" and path == "/api/session":
                    self._cookies.clear()
                return resp

        return anyio.run(_send)

    def sign_in(self, user_id: str, password: str) -> None:
        resp = self.request("POST", "/api/session", json_body={"user_id": user_id, "password": password})
        if resp.status_code != 200:
            raise AssertionError(f"Sign-in failed for {user_id}: {resp.status_code} {resp.text}")


def _make_text_pdf(*, pages: int = 1, text_prefix: str = "MadeUp Product Safety Data Sheet") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for idx in range(pages):
        c.drawString(72, 720, f"{text_prefix} - Page {idx + 1}")
        c.drawString(72, 700, "Section 1: Identification of the substance and company")
        c.drawString(72, 680, "Product name: Example Solvent Alpha")
        c.showPage()
    c.save()
    return buf.getvalue()


def _make_scan_pdf() -> bytes:
    img_buf = io.BytesIO()
    Image.new("RGB", (200, 200), color=(240, 240, 240)).save(img_buf, format="PNG")
    img_buf.seek(0)
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawImage(ImageReader(img_buf), 50, 400, width=400, height=300)
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_doubtful_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    # Blank page (no text, no image) classifies as 'doubtful'.
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_encrypted_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, encrypt="secret123")
    c.drawString(72, 720, "Encrypted test document")
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_xlsx_bytes(names: list[str], *, header: str | None = "File Name") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    if header is not None:
        ws.append([header])
    for name in names:
        ws.append([name])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_oversized_zip_bytes(uncompressed_size: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", b"A" * uncompressed_size)
    return buf.getvalue()


class TestUploadAndPrecheck(unittest.TestCase):
    def _setup_app(self, **settings_overrides: object) -> tuple[Path, object, _AppClient, _AppClient]:
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        data_dir = Path(tmp) / "app_data"
        settings = _make_settings(data_dir, **settings_overrides)
        store = AppStore(settings.data_dir / "app.sqlite")
        store.set_password("alice", "AlicePass123!")
        store.set_password("bob", "BobPass12345!")
        store.close()
        app = create_app(settings=settings)
        self.addCleanup(app.state.store.close)
        alice = _AppClient(app)
        bob = _AppClient(app)
        alice.sign_in("alice", "AlicePass123!")
        bob.sign_in("bob", "BobPass12345!")
        return data_dir, app, alice, bob

    def test_filename_sanitisation_and_no_server_path_leak(self) -> None:
        self.assertEqual(sanitise_display_filename("../x.pdf"), "x.pdf")
        self.assertEqual(sanitise_display_filename("..\\x.pdf"), "x.pdf")
        self.assertEqual(sanitise_display_filename("CON.pdf"), "_CON.pdf")
        self.assertEqual(sanitise_display_filename("bad\x00name\n.pdf"), "badname.pdf")
        long_name = ("a" * 500) + ".pdf"
        sanitised_long = sanitise_display_filename(long_name)
        self.assertLessEqual(len(sanitised_long), 120)
        self.assertTrue(sanitised_long.endswith(".pdf"))

        data_dir, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        for number, raw_name in enumerate(("../x.pdf", "..\\x.pdf", "CON.pdf", "null\x00byte.pdf", long_name)):
            pdf_bytes = _make_text_pdf(text_prefix=f"Made up {number}")  # same name and content would count as a retry
            resp = alice.request(
                "POST",
                f"/api/batches/{batch_id}/files",
                files=[("files", (raw_name, pdf_bytes, "application/pdf"))],
            )
            self.assertEqual(resp.status_code, 201, resp.text)

        # Ensure files on disk are stored strictly by server file_id, never by client filename.
        files_on_disk = list(batch_files_dir(data_dir, batch_id).iterdir())
        self.assertEqual(len(files_on_disk), 5)
        for p in files_on_disk:
            self.assertNotIn("CON", p.name)
            self.assertNotEqual(p.name, "x.pdf")

    def test_upload_validation_limits_and_cleanup_on_refusal(self) -> None:
        data_dir, _, alice, _ = self._setup_app(
            max_files_per_batch=2,
            max_file_bytes=2000,
            max_batch_bytes=3500,
            max_list_names=2,
            max_list_file_bytes=20_000,
            max_list_uncompressed_bytes=32_768,
        )
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]

        # 1. Non-PDF renamed to .pdf -> rejected and nothing left on disk.
        bad_pdf = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("renamed.pdf", b"NOT A PDF AT ALL", "application/pdf"))],
        )
        self.assertEqual(bad_pdf.status_code, 400)
        self.assertIn("renamed.pdf", bad_pdf.json()["detail"])
        self.assertNotIn(str(data_dir), bad_pdf.text)
        self.assertFalse(batch_files_dir(data_dir, batch_id).exists() and any(batch_files_dir(data_dir, batch_id).iterdir()))

        # 2. Too large file -> rejected while streaming and nothing left on disk.
        big_pdf = b"%PDF-1.4\n" + (b"0" * 2500)
        too_big = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("huge.pdf", big_pdf, "application/pdf"))],
        )
        self.assertEqual(too_big.status_code, 413)
        self.assertIn("huge.pdf", too_big.json()["detail"])
        self.assertNotIn(str(data_dir), too_big.text)
        self.assertEqual(list(batch_files_dir(data_dir, batch_id).glob("*")), [])

        # 3. Add two small valid PDFs across two requests -> succeeds, then 3rd fails max_files_per_batch.
        small_pdf = _make_text_pdf()
        # Keep under 2000 bytes by slicing minimal valid PDF header if needed, or use generated size + larger limit?
        # Let's check actual _make_text_pdf() size: if > 2000, adjust test settings below.
        self.assertLess(len(small_pdf), 2000)
        r1 = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("one.pdf", small_pdf, "application/pdf"))],
        )
        self.assertEqual(r1.status_code, 201)
        r2 = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("two.pdf", small_pdf, "application/pdf"))],
        )
        self.assertEqual(r2.status_code, 201)
        r3 = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("three.pdf", small_pdf, "application/pdf"))],
        )
        self.assertEqual(r3.status_code, 413)
        self.assertEqual(len(list(batch_files_dir(data_dir, batch_id).glob("*"))), 2)

        # 4. Broken list, non-.xlsx list, oversized uncompressed zip list, too many names in list.
        bad_ext = alice.request(
            "POST",
            f"/api/batches/{batch_id}/list",
            files={"file": ("names.csv", b"a,b\n", "text/csv")},
        )
        self.assertEqual(bad_ext.status_code, 400)
        self.assertIn("names.csv", bad_ext.json()["detail"])

        broken_xlsx = alice.request(
            "POST",
            f"/api/batches/{batch_id}/list",
            files={"file": ("broken.xlsx", b"not-a-zip", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(broken_xlsx.status_code, 400)
        self.assertIn("broken.xlsx", broken_xlsx.json()["detail"])

        zip_bomb = _make_oversized_zip_bytes(50_000)
        self.assertLess(len(zip_bomb), 20_000)
        with patch("sds_core.io.excel_io.openpyxl.load_workbook") as mock_open:
            oversized_list = alice.request(
                "POST",
                f"/api/batches/{batch_id}/list",
                files={"file": ("bomb.xlsx", zip_bomb, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
            self.assertEqual(oversized_list.status_code, 413)
            self.assertIn("bomb.xlsx", oversized_list.json()["detail"])
            mock_open.assert_not_called()

        too_many_names = _make_xlsx_bytes(["one.pdf", "two.pdf", "three.pdf"])
        over_names_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/list",
            files={"file": ("many.xlsx", too_many_names, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(over_names_resp.status_code, 400)
        self.assertIn("many.xlsx", over_names_resp.json()["detail"])

    def test_precheck_outcomes_list_matching_and_estimates(self) -> None:
        _, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]

        text_pdf = _make_text_pdf(pages=1, text_prefix="Text SDS Alpha")
        text_pdf_2 = _make_text_pdf(pages=1, text_prefix="Text SDS Beta")
        scan_pdf = _make_scan_pdf()
        doubtful_pdf = _make_doubtful_pdf()
        encrypted_pdf = _make_encrypted_pdf()
        damaged_pdf = b"%PDF-1.4\ncorrupted-body-bytes"
        over_limit_pdf = _make_text_pdf(pages=5, text_prefix="Over limit SDS")

        uploads = [
            ("alpha.pdf", text_pdf),
            ("alpha_copy.pdf", text_pdf),  # same content as alpha.pdf
            ("dupname.pdf", text_pdf_2),
            ("dupname.pdf", scan_pdf),  # same name as dupname.pdf
            ("scan.pdf", scan_pdf),
            ("doubtful.pdf", doubtful_pdf),
            ("locked.pdf", encrypted_pdf),
            ("broken.pdf", damaged_pdf),
            ("overlimit.pdf", over_limit_pdf),
            ("unlisted_extra.pdf", text_pdf_2),
        ]
        for fname, content in uploads:
            resp = alice.request(
                "POST",
                f"/api/batches/{batch_id}/files",
                files=[("files", (fname, content, "application/pdf"))],
            )
            self.assertEqual(resp.status_code, 201, resp.text)

        list_bytes = _make_xlsx_bytes(
            ["alpha.pdf", "alpha.pdf", "dupname.pdf", "scan.pdf", "doubtful.pdf", "locked.pdf", "broken.pdf", "overlimit.pdf", "missing.pdf"]
        )
        list_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/list",
            files={"file": ("input_list.xlsx", list_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        self.assertEqual(list_resp.status_code, 200, list_resp.text)

        # Force page limit to 3 so overlimit.pdf (5 pages) triggers page_limit_exceeded quickly.
        clean_env = {k: v for k, v in os.environ.items() if "MODEL" not in k and "API_KEY" not in k}
        with (
            patch.dict(os.environ, clean_env, clear=True),
            patch("app.api.precheck.resolve_configured_model_name", return_value=""),
            patch("sds_core.read.pdf_reader.load_max_pages_per_file", return_value=3),
        ):
            precheck_resp = alice.request("GET", f"/api/batches/{batch_id}/precheck")

        self.assertEqual(precheck_resp.status_code, 200, precheck_resp.text)
        data = precheck_resp.json()

        by_name: dict[str, list[dict[str, object]]] = {}
        for item in data["files"]:
            by_name.setdefault(str(item["name"]), []).append(item)

        self.assertTrue(by_name["alpha.pdf"][0]["will_run"])
        self.assertTrue(by_name["alpha.pdf"][0]["listed_twice"])
        self.assertTrue(by_name["alpha.pdf"][0]["duplicate_content"])
        self.assertEqual(by_name["alpha.pdf"][0]["pages"], 1)

        self.assertFalse(by_name["alpha_copy.pdf"][0]["will_run"])
        self.assertTrue(by_name["alpha_copy.pdf"][0]["duplicate_content"])
        self.assertEqual(by_name["alpha_copy.pdf"][0]["reason"], "not_in_list")

        self.assertEqual(len(by_name["dupname.pdf"]), 2)
        for dup_item in by_name["dupname.pdf"]:
            self.assertFalse(dup_item["will_run"])
            self.assertTrue(dup_item["duplicate_name"])
            self.assertEqual(dup_item["reason"], "matches_several_uploaded_files")

        self.assertTrue(by_name["scan.pdf"][0]["will_run"])
        self.assertEqual(by_name["scan.pdf"][0]["scan_pages"], 1)

        self.assertTrue(by_name["doubtful.pdf"][0]["will_run"])
        self.assertEqual(by_name["doubtful.pdf"][0]["doubtful_pages"], 1)

        self.assertFalse(by_name["locked.pdf"][0]["will_run"])
        self.assertTrue(by_name["locked.pdf"][0]["password_protected"])

        self.assertFalse(by_name["broken.pdf"][0]["will_run"])
        self.assertTrue(by_name["broken.pdf"][0]["damaged"])

        self.assertFalse(by_name["overlimit.pdf"][0]["will_run"])
        self.assertTrue(by_name["overlimit.pdf"][0]["over_page_limit"])
        self.assertEqual(by_name["overlimit.pdf"][0]["pages"], 5)

        self.assertFalse(by_name["unlisted_extra.pdf"][0]["will_run"])

        ls = data["list_summary"]
        self.assertEqual(ls["not_found"], ["missing.pdf"])
        self.assertEqual(ls["repeated_names"], ["alpha.pdf"])
        self.assertEqual(ls["multiple_matches"], [{"name": "dupname.pdf", "match_count": 2}])
        self.assertIn("unlisted_extra.pdf", ls["skipped_files"])
        self.assertIn("alpha_copy.pdf", ls["skipped_files"])

        est = data["estimate"]
        self.assertTrue(est["rough"])
        expected_est_keys = {
            "rough",
            "note",
            "files_to_run",
            "estimated_input_tokens",
            "estimated_output_tokens",
            "estimated_seconds",
            "model",
            "currency",
            "cost_status",
            "cost_usd",
            "cost_inr",
            "host",
            "provider",
            "is_local",
        }
        self.assertEqual(set(est.keys()), expected_est_keys)
        self.assertEqual(est["files_to_run"], 3)
        self.assertGreater(est["estimated_input_tokens"], 0)
        self.assertGreater(est["estimated_output_tokens"], 0)
        self.assertGreater(est["estimated_seconds"], 0)
        self.assertEqual(est["cost_status"], "unknown")
        self.assertEqual(est["cost_usd"], "unknown")
        self.assertEqual(est["cost_inr"], "unknown")

        # Now test known model pricing from reference/pricing.json (with no API key needed).
        with (
            patch("app.api.precheck.resolve_configured_model_name", return_value="gemini-3.8-flash"),
            patch("sds_core.read.pdf_reader.load_max_pages_per_file", return_value=3),
        ):
            priced_resp = alice.request("GET", f"/api/batches/{batch_id}/precheck")
        self.assertEqual(priced_resp.status_code, 200)
        priced_est = priced_resp.json()["estimate"]
        self.assertEqual(set(priced_est.keys()), expected_est_keys)
        self.assertEqual(priced_est["cost_status"], "estimated")
        self.assertIsInstance(priced_est["cost_usd"], float)
        self.assertIsInstance(priced_est["cost_inr"], float)
        self.assertGreater(priced_est["cost_inr"], 0.0)

        # Removing the list makes unlisted_extra.pdf runnable on next pre-check.
        del_list = alice.request("DELETE", f"/api/batches/{batch_id}/list")
        self.assertEqual(del_list.status_code, 200)
        with patch("sds_core.read.pdf_reader.load_max_pages_per_file", return_value=3):
            no_list_precheck = alice.request("GET", f"/api/batches/{batch_id}/precheck").json()
        self.assertIsNone(no_list_precheck["list_summary"])
        unlisted_after = next(f for f in no_list_precheck["files"] if f["name"] == "unlisted_extra.pdf")
        self.assertTrue(unlisted_after["will_run"])

    def test_delete_file_delete_batch_and_user_isolation(self) -> None:
        data_dir, _, alice, bob = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        pdf_bytes = _make_text_pdf()

        add_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("doc1.pdf", pdf_bytes, "application/pdf"))],
        )
        self.assertEqual(add_resp.status_code, 201)
        file_id = add_resp.json()["added"][0]["file_id"]

        list_bytes = _make_xlsx_bytes(["doc1.pdf"])
        self.assertEqual(
            alice.request(
                "PUT",
                f"/api/batches/{batch_id}/list",
                files={"file": ("list.xlsx", list_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            ).status_code,
            200,
        )

        # Bob cannot view, modify, precheck, or delete Alice's batch (all return 404).
        for method, path, extra in [
            ("GET", f"/api/batches/{batch_id}", {}),
            ("GET", f"/api/batches/{batch_id}/precheck", {}),
            ("DELETE", f"/api/batches/{batch_id}/files/{file_id}", {}),
            ("DELETE", f"/api/batches/{batch_id}/list", {}),
            ("DELETE", f"/api/batches/{batch_id}", {}),
            ("POST", f"/api/batches/{batch_id}/files", {"files": [("files", ("b.pdf", pdf_bytes, "application/pdf"))]}),
            ("POST", f"/api/batches/{batch_id}/list", {"files": {"file": ("b.xlsx", list_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}}),
        ]:
            resp = bob.request(method, path, **extra)
            self.assertEqual(resp.status_code, 404, f"{method} {path} returned {resp.status_code}")

        # Alice removes the single file -> removed from disk.
        self.assertEqual(len(list(batch_files_dir(data_dir, batch_id).glob("*"))), 1)
        rm_file = alice.request("DELETE", f"/api/batches/{batch_id}/files/{file_id}")
        self.assertEqual(rm_file.status_code, 200)
        self.assertEqual(list(batch_files_dir(data_dir, batch_id).glob("*")), [])

        # Alice deletes the entire batch -> directory removed from disk.
        self.assertTrue(batch_dir(data_dir, batch_id).exists())
        del_batch = alice.request("DELETE", f"/api/batches/{batch_id}")
        self.assertEqual(del_batch.status_code, 200)
        self.assertFalse(batch_dir(data_dir, batch_id).exists())
        self.assertEqual(alice.request("GET", f"/api/batches/{batch_id}").status_code, 404)

    def test_asgi_body_limit_refuses_early_for_content_length_and_chunked(self) -> None:
        data_dir, app, alice, _ = self._setup_app(
            max_file_bytes=2000,
            max_batch_bytes=3000,
            max_list_file_bytes=2500,
            default_body_limit_bytes=1024,
            multipart_overhead_bytes=512,
        )
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        cookie_val = alice._cookies["sds_session"]

        async def _call_asgi(
            method: str,
            path: str,
            headers: list[tuple[bytes, bytes]],
            chunks: list[bytes],
        ) -> tuple[int, int]:
            sent: list[dict[str, object]] = []
            idx = 0

            async def receive() -> dict[str, object]:
                nonlocal idx
                if idx >= len(chunks):
                    return {"type": "http.request", "body": b"", "more_body": False}
                body = chunks[idx]
                idx += 1
                return {"type": "http.request", "body": body, "more_body": idx < len(chunks)}

            async def send(msg: dict[str, object]) -> None:
                sent.append(msg)

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("ascii"),
                "query_string": b"",
                "headers": headers,
                "client": ("127.0.0.1", 12345),
                "server": ("127.0.0.1", 8000),
            }
            await app(scope, receive, send)  # type: ignore[operator]
            start = next(m for m in sent if m["type"] == "http.response.start")
            return int(start["status"]), idx  # type: ignore[arg-type]

        # 1. Content-Length over limit on /files -> 413 with 0 body chunks read.
        status_cl, read_cl = anyio.run(
            _call_asgi,
            "POST",
            f"/api/batches/{batch_id}/files",
            [
                (b"host", b"127.0.0.1:8000"),
                (b"cookie", f"sds_session={cookie_val}".encode("ascii")),
                (b"content-type", b"multipart/form-data; boundary=abc"),
                (b"content-length", str(10_000_000).encode("ascii")),
            ],
            [b"A" * 65536] * 5,
        )
        self.assertEqual(status_cl, 413)
        self.assertEqual(read_cl, 0)

        # 2. Lying/chunked body on /files -> stops before consuming all chunks, returns 413, leaves nothing on disk.
        mp_head = (
            b'--abc\r\nContent-Disposition: form-data; name="files"; filename="big.pdf"\r\n'
            b"Content-Type: application/pdf\r\n\r\n%PDF-1.4\n"
        )
        status_ch, read_ch = anyio.run(
            _call_asgi,
            "POST",
            f"/api/batches/{batch_id}/files",
            [
                (b"host", b"127.0.0.1:8000"),
                (b"cookie", f"sds_session={cookie_val}".encode("ascii")),
                (b"content-type", b"multipart/form-data; boundary=abc"),
                (b"transfer-encoding", b"chunked"),
            ],
            [mp_head] + [b"B" * 2048] * 10,
        )
        self.assertEqual(status_ch, 413)
        self.assertLess(read_ch, 11)
        self.assertFalse(batch_files_dir(data_dir, batch_id).exists() and any(batch_files_dir(data_dir, batch_id).iterdir()))

        # 3. /api/session (no session) enforces default_body_limit_bytes.
        status_sess, read_sess = anyio.run(
            _call_asgi,
            "POST",
            "/api/session",
            [
                (b"host", b"127.0.0.1:8000"),
                (b"content-type", b"application/json"),
                (b"content-length", b"50000"),
            ],
            [b"{}"],
        )
        self.assertEqual(status_sess, 413)
        self.assertEqual(read_sess, 0)

    def test_excel_list_huge_row_and_dimension_refused_fast(self) -> None:
        _, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]

        def _patch_sheet_xml(dim: str, row_num: int) -> bytes:
            base = _make_xlsx_bytes(["alpha.pdf"])
            out = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(base), "r") as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename == "xl/worksheets/sheet1.xml":
                        xml_str = (
                            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                            f'<dimension ref="{dim}"/>'
                            "<sheetData>"
                            f'<row r="{row_num}"><c r="A{row_num}" t="inlineStr"><is><t>alpha.pdf</t></is></c></row>'
                            "</sheetData>"
                            "</worksheet>"
                        )
                        data = xml_str.encode("utf-8")
                    zout.writestr(item, data)
            return out.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "huge_row.xlsx"
            p1.write_bytes(_patch_sheet_xml("A1:A50000000", 50_000_000))
            t0 = time.monotonic()
            with self.assertRaises(ValueError):
                read_input_list(p1)
            self.assertLess(time.monotonic() - t0, 20.0)

            p2 = Path(tmp) / "huge_dim.xlsx"
            p2.write_bytes(_patch_sheet_xml("A1:XFD50000000", 50_000_000))
            t1 = time.monotonic()
            resp = alice.request(
                "POST",
                f"/api/batches/{batch_id}/list",
                files={"file": ("huge_dim.xlsx", p2.read_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
            self.assertEqual(resp.status_code, 400)
            self.assertLess(time.monotonic() - t1, 20.0)

    def test_pdf_leading_bom_or_junk_and_cf_display_name(self) -> None:
        self.assertEqual(sanitise_display_filename("evil\u202ename.pdf"), "evilname.pdf")
        self.assertEqual(sanitise_display_filename("\u200b\u202dtest\u202c.pdf"), "test.pdf")

        _, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        valid_pdf = _make_text_pdf()

        # BOM + leading junk within first 1024 bytes -> accepted.
        prefixed_pdf = b"\xef\xbb\xbfJUNK-HEADER\n" + valid_pdf
        ok_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("bom\u202eprefix.pdf", prefixed_pdf, "application/pdf"))],
        )
        self.assertEqual(ok_resp.status_code, 201, ok_resp.text)
        self.assertEqual(ok_resp.json()["added"][0]["name"], "bomprefix.pdf")

        # %PDF- after byte 1024 -> refused.
        too_late_pdf = (b"X" * 1025) + valid_pdf
        bad_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("late.pdf", too_late_pdf, "application/pdf"))],
        )
        self.assertEqual(bad_resp.status_code, 400)

    def test_excel_list_formatted_empty_cells_notes_and_active_second_sheet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Formatted empty cells (XFD1, A20000, A1048576) + note in GA2 -> accepted quickly.
            wb = openpyxl.Workbook()
            ws = wb.active
            ws["A1"] = "File Name"
            ws["A2"] = "alpha.pdf"
            ws["A3"] = "beta.pdf"
            ws["A4"] = "gamma.pdf"
            ws["XFD1"].fill = PatternFill("solid", fgColor="FF0000")
            ws["A20000"].fill = PatternFill("solid", fgColor="00FF00")
            ws["A1048576"].fill = PatternFill("solid", fgColor="0000FF")
            ws["GA2"] = "note in column GA"
            p_fmt = Path(tmp) / "formatted.xlsx"
            wb.save(p_fmt)

            t0 = time.monotonic()
            res = read_input_list(p_fmt)
            self.assertLess(time.monotonic() - t0, 20.0)
            self.assertEqual(res["names"], ["alpha.pdf", "beta.pdf", "gamma.pdf"])

            # 2. Active second sheet with a real value at row 20000 -> refused!
            wb2 = openpyxl.Workbook()
            ws_first = wb2.active
            ws_first["A1"] = "only.pdf"
            ws_second = wb2.create_sheet("Second")
            ws_second["A1"] = "first.pdf"
            ws_second["A20000"] = "lost_name.pdf"
            wb2.active = 1
            p_sec = Path(tmp) / "active_second.xlsx"
            wb2.save(p_sec)

            with self.assertRaises(ValueError):
                read_input_list(p_sec)

    def test_body_limit_with_unusual_sibling_cookie(self) -> None:
        _, app, alice, _ = self._setup_app(
            max_file_bytes=2_000_000,
            max_batch_bytes=5_000_000,
            default_body_limit_bytes=65_536,
        )
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        token = alice._cookies["sds_session"]
        large_pdf = _make_text_pdf() + (b"0" * 1_400_000)

        async def _send_with_sibling_cookie() -> httpx.Response:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
                return await client.post(
                    f"/api/batches/{batch_id}/files",
                    headers={"Cookie": f'prefs={{"theme":"dark"}}; sds_session={token}'},
                    files=[("files", ("large.pdf", large_pdf, "application/pdf"))],
                )

        resp = anyio.run(_send_with_sibling_cookie)
        self.assertEqual(resp.status_code, 201, resp.text)

    def test_failing_upload_leaves_no_temp_and_startup_sweeps_stale_temp_files(self) -> None:
        from app.api.app import create_app
        from app.api.settings import AppSettings

        tmp_root, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        bad_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/files",
            files=[("files", ("not_a_pdf.pdf", b"not-a-pdf-header-" + b"x" * 100, "application/pdf"))],
        )
        self.assertEqual(bad_resp.status_code, 400)
        batch_dir = tmp_root / "data" / "batches" / batch_id
        self.assertEqual(list(batch_dir.rglob(".tmp_*")), [])

        files_dir = batch_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        stale_tmp = files_dir / ".tmp_stale.pdf"
        fresh_tmp = files_dir / ".tmp_fresh.pdf"
        stale_tmp.write_bytes(b"stale")
        fresh_tmp.write_bytes(b"fresh")
        old_mtime = 1_000_000.0
        os.utime(stale_tmp, (old_mtime, old_mtime))

        app2 = create_app(AppSettings(data_dir=tmp_root / "data"))
        app2.state.store.close()
        self.assertFalse(stale_tmp.exists())
        self.assertTrue(fresh_tmp.exists())


if __name__ == "__main__":
    unittest.main()
