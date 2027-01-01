"""Safe filename sanitisation, streaming upload validation, and batch disk storage."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

import anyio
from fastapi import UploadFile, status

from sds_core.io.excel_io import read_input_list

_CHUNK_SIZE = 65_536
_PDF_MAGIC = b"%PDF-"
_PDF_HEADER_SCAN_BYTES = 1024
_MAX_DISPLAY_NAME_LEN = 120
PDF_ACCEPT_EXTENSIONS: tuple[str, ...] = (".pdf",)
ZIP_ACCEPT_EXTENSIONS: tuple[str, ...] = (".zip",)
LIST_ACCEPT_EXTENSIONS: tuple[str, ...] = (".xlsx",)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_INVALID_CHARS = frozenset('<>:"|?*')
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)


class UploadValidationError(Exception):
    """Client-safe upload validation error carrying HTTP status and safe detail."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _strip_unsafe_chars(text: str) -> str:
    return "".join(
        ch
        for ch in text
        if unicodedata.category(ch) != "Cf"
        and ord(ch) >= 32
        and ord(ch) != 127
        and ch not in _WINDOWS_INVALID_CHARS
    )


def sanitise_display_filename(
    raw_name: str | None,
    *,
    default_ext: str = ".pdf",
    max_len: int = _MAX_DISPLAY_NAME_LEN,
) -> str:
    """Sanitise a client-supplied filename for display only (never used as a disk path)."""
    text = _strip_unsafe_chars((raw_name or "").replace("\x00", ""))
    # Split on both POSIX and Windows separators regardless of host OS.
    parts = [part for part in re.split(r"[\\/]+", text) if part]
    base = parts[-1] if parts else ""
    base = _CONTROL_CHARS_RE.sub("", base).strip().rstrip(". ")

    if not base or base in {".", ".."}:
        return f"unnamed{default_ext}"

    stem, dot, ext = base.rpartition(".")
    if not dot or not stem:
        stem, ext_part = base, ""
    else:
        ext_part = f".{ext}"

    first_segment = stem.split(".", 1)[0].upper()
    if first_segment in _WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"

    if len(ext_part) >= max_len:
        ext_part = ext_part[:max_len]
        stem = ""
    elif len(stem) + len(ext_part) > max_len:
        stem = stem[: max_len - len(ext_part)].rstrip(". ")
        if not stem:
            stem = "file"

    cleaned = f"{stem}{ext_part}".strip()
    return cleaned or f"unnamed{default_ext}"


def batch_dir(data_dir: Path, batch_id: str) -> Path:
    """Return server-side root directory for a batch."""
    return data_dir / "batches" / batch_id


def batch_files_dir(data_dir: Path, batch_id: str) -> Path:
    """Return server-side directory storing uploaded PDFs for a batch."""
    return batch_dir(data_dir, batch_id) / "files"


def batch_file_path(data_dir: Path, batch_id: str, file_id: str) -> Path:
    """Return server-side path for one uploaded PDF (never uses client filename)."""
    return batch_files_dir(data_dir, batch_id) / f"{file_id}.pdf"


def batch_list_path(data_dir: Path, batch_id: str) -> Path:
    """Return server-side path for a batch's optional Excel list."""
    return batch_dir(data_dir, batch_id) / "list" / "list.xlsx"


def delete_batch_dir(data_dir: Path, batch_id: str) -> None:
    """Remove all files and folders for a batch from disk."""
    target = batch_dir(data_dir, batch_id)
    if target.exists():
        shutil.rmtree(target)


def remove_file_quietly(path: Path) -> None:
    """Unlink path if it exists, ignoring missing-file errors."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def sweep_stale_batch_temp_files(
    batches_dir: Path,
    *,
    max_age_seconds: float = 86400.0,
    limit: int = 500,
    now_epoch: float | None = None,
) -> int:
    """Remove stale `.tmp_*` upload files older than max_age_seconds under batches_dir (bounded)."""
    if not batches_dir.is_dir():
        return 0

    now = now_epoch if now_epoch is not None else time.time()
    cutoff = now - max_age_seconds
    removed = 0
    for tmp_path in batches_dir.rglob(".tmp_*"):
        if removed >= limit:
            break
        if not tmp_path.is_file():
            continue
        try:
            if tmp_path.stat().st_mtime <= cutoff:
                tmp_path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


async def stream_pdf_to_temp(
    upload: UploadFile,
    temp_dir: Path,
    *,
    display_name: str,
    max_file_bytes: int,
    max_remaining_batch_bytes: int,
) -> tuple[str, Path, int, str]:
    """Stream an uploaded PDF to a server-named temp file while enforcing size and header limits."""
    file_id = secrets.token_urlsafe(12)
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_path = temp_dir / f".tmp_{file_id}.pdf"
    hasher = hashlib.sha256()
    total_bytes = 0
    header = bytearray()
    pdf_header_ok = False

    try:
        with temp_path.open("wb") as handle:
            while True:
                chunk = await upload.read(_CHUNK_SIZE)
                if not chunk:
                    break
                if not pdf_header_ok and len(header) < _PDF_HEADER_SCAN_BYTES:
                    needed = _PDF_HEADER_SCAN_BYTES - len(header)
                    header.extend(chunk[:needed])
                    if _PDF_MAGIC in header:
                        pdf_header_ok = True
                    elif len(header) >= _PDF_HEADER_SCAN_BYTES:
                        raise UploadValidationError(
                            status.HTTP_400_BAD_REQUEST,
                            f"{display_name}: file is not a valid PDF",
                        )

                total_bytes += len(chunk)
                if total_bytes > max_file_bytes:
                    raise UploadValidationError(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"{display_name}: file exceeds the per-file size limit",
                    )
                if total_bytes > max_remaining_batch_bytes:
                    raise UploadValidationError(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"{display_name}: batch exceeds the total size limit",
                    )
                hasher.update(chunk)
                await anyio.to_thread.run_sync(handle.write, chunk)

        if total_bytes == 0 or not pdf_header_ok:
            raise UploadValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{display_name}: file is not a valid PDF",
            )
    except BaseException:
        remove_file_quietly(temp_path)
        raise

    return file_id, temp_path, total_bytes, hasher.hexdigest()


def _validate_and_read_excel_sync(
    temp_path: Path,
    *,
    display_name: str,
    total_bytes: int,
    max_uncompressed_bytes: int,
    max_list_names: int,
) -> dict[str, Any]:
    if total_bytes == 0 or not zipfile.is_zipfile(temp_path):
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{display_name}: list file is not a valid .xlsx workbook",
        )

    try:
        with zipfile.ZipFile(temp_path, "r") as zf:
            uncompressed = sum(info.file_size for info in zf.infolist())
    except (zipfile.BadZipFile, OSError) as exc:
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{display_name}: list file is corrupted or unreadable",
        ) from exc

    if uncompressed > max_uncompressed_bytes:
        raise UploadValidationError(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"{display_name}: list workbook unpacks too large",
        )

    try:
        list_data = read_input_list(temp_path)
    except Exception as exc:
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{display_name}: could not read Excel list",
        ) from exc

    if len(list_data.get("names") or []) > max_list_names:
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{display_name}: list exceeds the maximum number of names ({max_list_names})",
        )
    return list_data


async def stream_excel_list_to_temp(
    upload: UploadFile,
    temp_dir: Path,
    *,
    display_name: str,
    max_file_bytes: int,
    max_uncompressed_bytes: int,
    max_list_names: int,
) -> tuple[Path, int, dict[str, Any]]:
    """Stream and validate an .xlsx list upload before openpyxl opens it."""
    if not any(display_name.lower().endswith(ext) for ext in LIST_ACCEPT_EXTENSIONS):
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{display_name}: list file must have a .xlsx extension",
        )

    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_path = temp_dir / f".tmp_list_{secrets.token_urlsafe(8)}.xlsx"
    total_bytes = 0

    try:
        with temp_path.open("wb") as handle:
            while True:
                chunk = await upload.read(_CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_file_bytes:
                    raise UploadValidationError(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"{display_name}: list file exceeds the size limit",
                    )
                await anyio.to_thread.run_sync(handle.write, chunk)

        list_data = await anyio.to_thread.run_sync(
            lambda: _validate_and_read_excel_sync(
                temp_path,
                display_name=display_name,
                total_bytes=total_bytes,
                max_uncompressed_bytes=max_uncompressed_bytes,
                max_list_names=max_list_names,
            )
        )
    except BaseException:
        remove_file_quietly(temp_path)
        raise

    return temp_path, total_bytes, list_data


def promote_temp_file(temp_path: Path, final_path: Path) -> None:
    """Move a validated temp file to its final server-side path."""
    final_path.parent.mkdir(parents=True, exist_ok=True)
    os.replace(temp_path, final_path)
