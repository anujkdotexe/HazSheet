"""Tests for ZIP archive uploads, safety limits, skipping, and pre-check integration."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import anyio
import httpx
import openpyxl
from reportlab.pdfgen import canvas

from app.api import AppSettings, create_app
from app.api.store import AppStore
from app.api.uploads import batch_files_dir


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
                return resp

        return anyio.run(_send)

    def sign_in(self, user_id: str, password: str) -> None:
        resp = self.request("POST", "/api/session", json_body={"user_id": user_id, "password": password})
        if resp.status_code != 200:
            raise AssertionError(f"Sign-in failed for {user_id}: {resp.status_code} {resp.text}")


def _make_text_pdf(label: str = "MadeUp SDS") -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, label)
    c.drawString(72, 700, "Section 1: Identification")
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_xlsx_bytes(names: list[str]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["File Name"])
    for name in names:
        ws.append([name])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_zip(
    entries: list[tuple[str, bytes]],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in entries:
            if name.endswith("/"):
                zf.writestr(zipfile.ZipInfo(name), b"")
            else:
                zf.writestr(name, data)
    return buf.getvalue()


class TestZipUpload(unittest.TestCase):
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

    def test_ordinary_zip_deflated_stored_folders_unicode_junk_skipped_and_list(self) -> None:
        data_dir, _, alice, bob = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]

        pdf_a = _make_text_pdf("Alpha SDS")
        pdf_b = _make_text_pdf("Beta SDS")
        pdf_u = _make_text_pdf("Unicode SDS")

        # 1. Deflated ZIP with folders, OS junk, unicode name, non-PDF, fake PDF, and duplicate name.
        zip1 = _build_zip(
            [
                ("folder/", b""),
                ("folder/alpha.pdf", pdf_a),
                ("deep/sub/beta.pdf", pdf_b),
                ("donnée_α.pdf", pdf_u),
                ("__MACOSX/._alpha.pdf", b"resource fork"),
                (".DS_Store", b"finder junk"),
                ("notes.txt", b"just a text file"),
                ("fake.pdf", b"not actually a pdf"),
            ],
            compression=zipfile.ZIP_DEFLATED,
        )
        r1 = alice.request(
            "POST",
            f"/api/batches/{batch_id}/zip",
            files={"file": ("bundle.zip", zip1, "application/zip")},
        )
        self.assertEqual(r1.status_code, 201, r1.text)
        body1 = r1.json()
        added_names = [f["name"] for f in body1["added"]]
        self.assertEqual(added_names, ["alpha.pdf", "beta.pdf", "donnée_α.pdf"])
        skipped = {s["name"]: s["reason"] for s in body1["skipped"]}
        self.assertEqual(skipped, {"notes.txt": "not_a_pdf", "fake.pdf": "invalid_pdf"})
        self.assertEqual(len(list(batch_files_dir(data_dir, batch_id).glob("*"))), 3)

        # 2. Stored (uncompressed) ZIP with duplicate name against already uploaded file and inside ZIP.
        zip2 = _build_zip(
            [
                ("other/alpha.pdf", pdf_b),
                ("dup/gamma.pdf", pdf_a),
                ("dup2/gamma.pdf", pdf_b),
            ],
            compression=zipfile.ZIP_STORED,
        )
        r2 = alice.request(
            "POST",
            f"/api/batches/{batch_id}/zip",
            files={"file": ("stored.zip", zip2, "application/zip")},
        )
        self.assertEqual(r2.status_code, 201, r2.text)
        self.assertEqual(len(list(batch_files_dir(data_dir, batch_id).glob("*"))), 6)

        # 3. List matching + pre-check over files from ZIP.
        xlsx = _make_xlsx_bytes(["donnée_α.pdf", "alpha.pdf", "missing.pdf"])
        self.assertEqual(
            alice.request(
                "POST",
                f"/api/batches/{batch_id}/list",
                files={"file": ("list.xlsx", xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            ).status_code,
            200,
        )
        pre = alice.request("GET", f"/api/batches/{batch_id}/precheck")
        self.assertEqual(pre.status_code, 200, pre.text)
        pre_data = pre.json()
        self.assertEqual(pre_data["list_summary"]["not_found"], ["missing.pdf"])
        self.assertEqual(pre_data["list_summary"]["multiple_matches"], [{"name": "alpha.pdf", "match_count": 2}])
        runnable = [f["name"] for f in pre_data["files"] if f["will_run"]]
        self.assertEqual(runnable, ["donnée_α.pdf"])

        # 4. Another user gets 404 on /zip.
        bob_resp = bob.request(
            "POST",
            f"/api/batches/{batch_id}/zip",
            files={"file": ("bob.zip", zip2, "application/zip")},
        )
        self.assertEqual(bob_resp.status_code, 404)

    def test_one_excel_inside_the_zip_becomes_the_file_list(self) -> None:
        data_dir, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        archive = _build_zip(
            [
                ("docs/a.pdf", _make_text_pdf("Alpha SDS")),
                ("docs/names.XLSX", _make_xlsx_bytes(["a.pdf", "gone.pdf"])),
                ("docs/~$names.xlsx", b"lock"),
                ("__MACOSX/docs/._names.xlsx", b"junk"),
                ("__MACOSX/other.xlsx", _make_xlsx_bytes(["x.pdf"])),
            ]
        )
        body = self._post_zip(alice, batch_id, archive)
        self.assertEqual(body["skipped"], [])
        self.assertEqual([f["name"] for f in body["added"]], ["a.pdf"])
        self.assertEqual(body["list_file"]["name"], "names.XLSX")
        self.assertEqual(body["listed_count"], 2)
        precheck = alice.request("GET", f"/api/batches/{batch_id}/precheck").json()
        self.assertEqual(precheck["list_summary"]["list_file_name"], "names.XLSX")
        self.assertEqual(precheck["list_summary"]["listed_count"], 2)
        self.assertEqual([p.name for p in batch_files_dir(data_dir, batch_id).glob(".tmp*")], [])

    def test_several_excel_files_or_a_broken_one_give_no_list_and_say_why(self) -> None:
        data_dir, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        sheet = _make_xlsx_bytes(["a.pdf"])
        several = _build_zip([("a.pdf", _make_text_pdf()), ("one.xlsx", sheet), ("two.xlsx", sheet)])
        body = self._post_zip(alice, batch_id, several)
        reason = "several_excel_files_so_none_used"
        self.assertEqual(body["skipped"], [{"name": "one.xlsx", "reason": reason}, {"name": "two.xlsx", "reason": reason}])
        self.assertNotIn("list_file", body)
        body = self._post_zip(alice, batch_id, _build_zip([("bad.xlsx", b"not a workbook")]))
        self.assertEqual(body["skipped"], [{"name": "bad.xlsx", "reason": "list file is not a valid .xlsx workbook"}])
        self.assertIsNone(alice.request("GET", f"/api/batches/{batch_id}").json().get("list_file"))
        self.assertEqual([p.name for p in batch_files_dir(data_dir, batch_id).glob(".tmp*")], [])

    def test_a_list_already_added_is_kept_over_the_one_in_the_zip(self) -> None:
        data_dir, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        separate = alice.request(
            "POST",
            f"/api/batches/{batch_id}/list",
            files={"file": ("mine.xlsx", _make_xlsx_bytes(["a.pdf"]), mime)},
        )
        self.assertEqual(separate.status_code, 200, separate.text)
        archive = _build_zip([("a.pdf", _make_text_pdf()), ("inside.xlsx", _make_xlsx_bytes(["b.pdf", "c.pdf"]))])
        body = self._post_zip(alice, batch_id, archive)
        self.assertEqual(body["skipped"], [{"name": "inside.xlsx", "reason": "excel_list_already_added_so_kept"}])
        precheck = alice.request("GET", f"/api/batches/{batch_id}/precheck").json()
        self.assertEqual(precheck["list_summary"]["list_file_name"], "mine.xlsx")
        self.assertEqual(precheck["list_summary"]["listed_count"], 1)
        self.assertEqual([p.name for p in batch_files_dir(data_dir, batch_id).glob(".tmp*")], [])

    def _post_zip(self, client: _AppClient, batch_id: str, archive: bytes) -> dict:
        resp = client.request(
            "POST", f"/api/batches/{batch_id}/zip", files={"file": ("docs.zip", archive, "application/zip")}
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()

    def test_zip_refusals_leave_nothing_on_disk(self) -> None:
        data_dir, _, alice, _ = self._setup_app(
            max_file_bytes=50_000,
            max_batch_bytes=120_000,
            max_files_per_batch=10,
            max_zip_file_bytes=100_000,
            max_zip_entries=8,
            max_zip_uncompressed_bytes=150_000,
            max_zip_compression_ratio=20.0,
        )
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        valid_pdf = _make_text_pdf("Valid PDF")

        def _assert_refused(zip_name: str, payload: bytes, expected_statuses: tuple[int, ...]) -> None:
            resp = alice.request(
                "POST",
                f"/api/batches/{batch_id}/zip",
                files={"file": (zip_name, payload, "application/zip")},
            )
            self.assertIn(resp.status_code, expected_statuses, f"{zip_name}: {resp.status_code} {resp.text}")
            self.assertNotIn(str(data_dir), resp.text)
            files_dir = batch_files_dir(data_dir, batch_id)
            if files_dir.exists():
                self.assertEqual(list(files_dir.iterdir()), [], f"Leftover files after {zip_name}")

        # Absolute path (POSIX & Windows) and traversal ("..").
        _assert_refused("abs_posix.zip", _build_zip([("/etc/evil.pdf", valid_pdf)]), (400,))
        _assert_refused("abs_win.zip", _build_zip([("C:\\evil.pdf", valid_pdf)]), (400,))
        _assert_refused("traversal.zip", _build_zip([("../evil.pdf", valid_pdf)]), (400,))
        _assert_refused("traversal_mid.zip", _build_zip([("a/../../evil.pdf", valid_pdf)]), (400,))

        # ZIP inside ZIP (by .zip extension and by PK magic on a .pdf member).
        inner_zip = _build_zip([("inner.pdf", valid_pdf)])
        _assert_refused("nested_ext.zip", _build_zip([("ok.pdf", valid_pdf), ("inner.zip", inner_zip)]), (400,))
        _assert_refused("nested_magic.zip", _build_zip([("disguised.pdf", inner_zip)]), (400,))

        # Encrypted member (set bit 0 of general purpose bit flag in headers).
        enc_raw = bytearray(_build_zip([("secret.pdf", valid_pdf)]))
        lh_idx = enc_raw.find(b"PK\x03\x04")
        cd_idx = enc_raw.find(b"PK\x01\x02")
        enc_raw[lh_idx + 6] |= 0x1
        enc_raw[cd_idx + 8] |= 0x1
        _assert_refused("encrypted.zip", bytes(enc_raw), (400,))

        # Symlink entry.
        sym_buf = io.BytesIO()
        with zipfile.ZipFile(sym_buf, "w") as zf:
            zi = zipfile.ZipInfo("link.pdf")
            zi.create_system = 3
            zi.external_attr = 0o120777 << 16
            zf.writestr(zi, b"/etc/passwd")
        _assert_refused("symlink.zip", sym_buf.getvalue(), (400,))

        # Too many entries (9 > max_zip_entries=8), even tiny entries.
        many_entries = [(f"t{i}.pdf", valid_pdf) for i in range(9)]
        _assert_refused("many.zip", _build_zip(many_entries), (413,))

        # Single member over max_file_bytes (50_000).
        big_member = b"%PDF-1.4\n" + (b"A" * 60_000)
        _assert_refused("big_member.zip", _build_zip([("big.pdf", big_member)]), (413,))

        # Very high compression (>20x on >64 KiB member).
        bomb_member = b"%PDF-1.4\n" + (b"0" * 200_000)
        _assert_refused("high_ratio.zip", _build_zip([("bomb.pdf", bomb_member)]), (413,))

        # Damaged archive.
        _assert_refused("broken.zip", b"PK\x03\x04corrupted-zip-data", (400,))

        # ZIP file itself over max_zip_file_bytes (100_000) -> 413 at ASGI body limit.
        _assert_refused("oversized_archive.zip", b"PK\x03\x04" + (b"Z" * 250_000), (413,))

    def test_zip_lying_declared_size_caught_by_actual_unpacked_count(self) -> None:
        data_dir, _, alice, _ = self._setup_app(
            max_file_bytes=200_000,
            max_batch_bytes=300_000,
            max_zip_file_bytes=250_000,
            max_zip_uncompressed_bytes=150_000,
            max_zip_compression_ratio=20.0,
        )
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        incompressible = b"%PDF-1.4\n" + bytes((i * 17 + (i >> 8) * 31) % 256 for i in range(165_000))
        real_zip = _build_zip([("lying.pdf", incompressible)])

        orig_infolist = zipfile.ZipFile.infolist

        def _lying_infolist(zf_self: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
            items = orig_infolist(zf_self)
            for item in items:
                item.file_size = 100
            return items

        def _lying_open(
            _zf_self: zipfile.ZipFile, _name_or_info: object, _mode: str = "r"
        ) -> io.BytesIO:
            return io.BytesIO(incompressible)

        with (
            patch.object(zipfile.ZipFile, "infolist", _lying_infolist),
            patch.object(zipfile.ZipFile, "open", _lying_open),
        ):
            resp = alice.request(
                "POST",
                f"/api/batches/{batch_id}/zip",
                files={"file": ("lying_total.zip", real_zip, "application/zip")},
            )
        self.assertEqual(resp.status_code, 413, resp.text)
        files_dir = batch_files_dir(data_dir, batch_id)
        if files_dir.exists():
            self.assertEqual(list(files_dir.iterdir()), [])

    def test_zip_office_files_skipped_while_fake_pdf_zip_refused(self) -> None:
        data_dir, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        valid_pdf = _make_text_pdf("Office Co-Zip")
        xlsx_bytes = _make_xlsx_bytes(["alpha.pdf"])
        docx_bytes = _build_zip([("[Content_Types].xml", b"<Types/>")])

        ok_zip = _build_zip([("alpha.pdf", valid_pdf), ("list.xlsx", xlsx_bytes), ("notes.docx", docx_bytes)])
        resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/zip",
            files={"file": ("with_office.zip", ok_zip, "application/zip")},
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        body = resp.json()
        self.assertEqual([f["name"] for f in body["added"]], ["alpha.pdf"])
        skipped = {s["name"]: s["reason"] for s in body["skipped"]}
        self.assertEqual(skipped, {"notes.docx": "not_a_pdf"})
        self.assertEqual(body["list_file"]["name"], "list.xlsx")

        # A member named .pdf whose content is actually a ZIP must still be refused whole.
        inner_zip = _build_zip([("inner.pdf", valid_pdf)])
        bad_zip = _build_zip([("ok.pdf", valid_pdf), ("tricky.pdf", inner_zip)])
        bad_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/zip",
            files={"file": ("tricky.zip", bad_zip, "application/zip")},
        )
        self.assertEqual(bad_resp.status_code, 400, bad_resp.text)
        self.assertEqual(len(list(batch_files_dir(data_dir, batch_id).glob("*"))), 1)

    def test_zip_bzip2_lzma_and_invalid_utf8_refused_cleanly(self) -> None:
        data_dir, _, alice, _ = self._setup_app()
        batch_id = alice.request("POST", "/api/batches").json()["batch_id"]
        valid_pdf = _make_text_pdf("Method Test")

        for method, label in [(zipfile.ZIP_BZIP2, "bzip2.zip"), (zipfile.ZIP_LZMA, "lzma.zip")]:
            zbytes = _build_zip([("a.pdf", valid_pdf)], compression=method)
            resp = alice.request(
                "POST",
                f"/api/batches/{batch_id}/zip",
                files={"file": (label, zbytes, "application/zip")},
            )
            self.assertEqual(resp.status_code, 400, f"{label}: {resp.status_code} {resp.text}")

        # Member name flagged UTF-8 (0x800) with invalid UTF-8 bytes -> 400, not 500.
        bad_utf8_raw = bytearray(_build_zip([("abcd.pdf", valid_pdf)]))
        lh_idx = bad_utf8_raw.find(b"PK\x03\x04")
        cd_idx = bad_utf8_raw.find(b"PK\x01\x02")
        bad_utf8_raw[lh_idx + 7] |= 0x08
        bad_utf8_raw[cd_idx + 9] |= 0x08
        bad_utf8_raw[lh_idx + 30 : lh_idx + 34] = b"\xff\xfe\xfd\xfc"
        bad_utf8_raw[cd_idx + 46 : cd_idx + 50] = b"\xff\xfe\xfd\xfc"
        utf8_resp = alice.request(
            "POST",
            f"/api/batches/{batch_id}/zip",
            files={"file": ("bad_utf8.zip", bytes(bad_utf8_raw), "application/zip")},
        )
        self.assertEqual(utf8_resp.status_code, 400, utf8_resp.text)
        files_dir = batch_files_dir(data_dir, batch_id)
        if files_dir.exists():
            self.assertEqual(list(files_dir.iterdir()), [])

    def test_concurrent_uploads_enforce_batch_limits_and_cleanup_on_delete(self) -> None:
        data_dir, app, alice, _ = self._setup_app(max_files_per_batch=5, max_batch_bytes=500_000)
        token = alice._cookies["sds_session"]
        pdf = _make_text_pdf("Concurrent PDF")

        # 1. Two concurrent ZIP uploads of 4 files each when max_files_per_batch=5.
        b1 = alice.request("POST", "/api/batches").json()["batch_id"]
        zip_4 = _build_zip([(f"f{i}.pdf", pdf) for i in range(4)])

        other_zip = _build_zip([(f"g{i}.pdf", pdf) for i in range(4)])  # other names: not a retried upload

        def _post_zip(bid: str, data: bytes) -> int:
            c = _AppClient(app)
            c._cookies["sds_session"] = token
            return c.request(
                "POST",
                f"/api/batches/{bid}/zip",
                files={"file": ("four.zip", data, "application/zip")},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses_zip = sorted(pool.map(_post_zip, [b1, b1], [zip_4, other_zip]))
        self.assertEqual(statuses_zip, [201, 413])
        self.assertEqual(len(list(batch_files_dir(data_dir, b1).iterdir())), 4)

        # 2. Two concurrent direct /files uploads of 4 files each when max_files_per_batch=5.
        b2 = alice.request("POST", "/api/batches").json()["batch_id"]

        def _post_files(bid: str, prefix: str) -> int:
            c = _AppClient(app)
            c._cookies["sds_session"] = token
            return c.request(
                "POST",
                f"/api/batches/{bid}/files",
                files=[("files", (f"{prefix}{i}.pdf", pdf, "application/pdf")) for i in range(4)],
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses_files = sorted(pool.map(_post_files, [b2, b2], ["d", "e"]))
        self.assertEqual(statuses_files, [201, 413])
        self.assertEqual(len(list(batch_files_dir(data_dir, b2).iterdir())), 4)

        # 3. Batch deleted before commit -> 404 (not 500) and no leftover files on disk.
        b3 = alice.request("POST", "/api/batches").json()["batch_id"]
        orig_add = app.state.store.add_batch_files

        def _delete_then_add(*args: object, **kwargs: object) -> list[dict[str, object]]:
            app.state.store.delete_batch(b3, "alice")
            return orig_add(*args, **kwargs)  # type: ignore[arg-type]

        with patch.object(app.state.store, "add_batch_files", side_effect=_delete_then_add):
            del_resp = alice.request(
                "POST",
                f"/api/batches/{b3}/files",
                files=[("files", ("gone.pdf", pdf, "application/pdf"))],
            )
        self.assertEqual(del_resp.status_code, 404, del_resp.text)
        files_dir_3 = batch_files_dir(data_dir, b3)
        if files_dir_3.exists():
            self.assertEqual(list(files_dir_3.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
