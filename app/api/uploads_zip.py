"""Safe ZIP archive streaming, validation, and member extraction for upload batches."""

from __future__ import annotations

import hashlib
import re
import secrets
import stat
import zipfile
import zlib
from pathlib import Path

import anyio
from fastapi import UploadFile, status

from .uploads import (
    UploadValidationError,
    batch_file_path,
    remove_file_quietly,
    sanitise_display_filename,
)

_CHUNK_SIZE = 65_536
_PDF_MAGIC = b"%PDF-"
_PDF_HEADER_SCAN_BYTES = 1024
_ZIP_MAGIC = b"PK\x03\x04"
_COMPRESSION_RATIO_MIN_BYTES = 65_536
_PATH_SPLIT_RE = re.compile(r"[\\/]+")


def _has_unsafe_member_path(raw_name: str) -> bool:
    if not raw_name or "\x00" in raw_name:
        return True
    if raw_name.startswith(("/", "\\")):
        return True
    if len(raw_name) >= 2 and raw_name[1] == ":" and raw_name[0].isalpha():
        return True
    parts = [p for p in _PATH_SPLIT_RE.split(raw_name) if p]
    return ".." in parts


def _is_symlink_entry(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def _is_os_junk(raw_name: str) -> bool:
    parts = [p for p in _PATH_SPLIT_RE.split(raw_name) if p]
    if not parts:
        return True
    if any(part == "__MACOSX" for part in parts):
        return True
    base = parts[-1]
    return base == ".DS_Store" or base.startswith(("._", "~$"))


def _validate_archive_headers(
    infolist: list[zipfile.ZipInfo],
    *,
    archive_name: str,
    max_entries: int,
    max_file_bytes: int,
    max_uncompressed_bytes: int,
    max_compression_ratio: float,
) -> None:
    if len(infolist) > max_entries:
        raise UploadValidationError(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"{archive_name}: ZIP contains too many entries ({len(infolist)} > {max_entries})",
        )

    declared_total = 0
    for info in infolist:
        raw_name = info.filename
        if _has_unsafe_member_path(raw_name):
            raise UploadValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{archive_name}: archive contains an unsafe member path",
            )
        if _is_symlink_entry(info):
            raise UploadValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{archive_name}: archive contains a symbolic link",
            )
        if info.flag_bits & 0x1:
            raise UploadValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{archive_name}: archive contains an encrypted member",
            )
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise UploadValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{archive_name}: unsupported compression method (only stored and deflate are allowed)",
            )
        if info.is_dir():
            continue
        if raw_name.lower().endswith(".zip"):
            raise UploadValidationError(
                status.HTTP_400_BAD_REQUEST,
                f"{archive_name}: nested ZIP archive is not allowed",
            )
        if info.file_size > max_file_bytes:
            raise UploadValidationError(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"{archive_name}: a member exceeds the per-file size limit",
            )
        declared_total += max(0, info.file_size)
        if declared_total > max_uncompressed_bytes:
            raise UploadValidationError(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"{archive_name}: archive unpacks larger than the allowed limit",
            )
        if info.file_size > _COMPRESSION_RATIO_MIN_BYTES and (
            info.compress_size <= 0 or info.file_size > info.compress_size * max_compression_ratio
        ):
            raise UploadValidationError(
                status.HTTP_413_CONTENT_TOO_LARGE,
                f"{archive_name}: archive compression ratio exceeds the allowed limit",
            )


def _extract_zip_members_sync(
    temp_zip_path: Path,
    *,
    data_dir: Path,
    batch_id: str,
    files_dir: Path,
    archive_name: str,
    current_file_count: int,
    remaining_batch_bytes: int,
    max_files_per_batch: int,
    max_file_bytes: int,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_compression_ratio: float,
) -> tuple[list[tuple[str, Path, Path, str, int, str]], list[dict[str, str]], list[tuple[Path, str, int]]]:
    if not zipfile.is_zipfile(temp_zip_path):
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{archive_name}: file is not a valid ZIP archive",
        )

    staged: list[tuple[str, Path, Path, str, int, str]] = []
    skipped: list[dict[str, str]] = []
    excel_files: list[tuple[Path, str, int]] = []  # (temp path, name, size): candidates for the file list
    total_unpacked = 0
    batch_bytes_left = remaining_batch_bytes

    try:
        with zipfile.ZipFile(temp_zip_path, "r") as zf:
            infolist = zf.infolist()
            _validate_archive_headers(
                infolist,
                archive_name=archive_name,
                max_entries=max_entries,
                max_file_bytes=max_file_bytes,
                max_uncompressed_bytes=max_uncompressed_bytes,
                max_compression_ratio=max_compression_ratio,
            )

            for info in infolist:
                if info.is_dir() or _is_os_junk(info.filename):
                    continue

                display_name = sanitise_display_filename(info.filename, default_ext=".pdf")
                is_pdf_ext = display_name.lower().endswith(".pdf")
                is_excel = display_name.lower().endswith(".xlsx")
                file_id = secrets.token_urlsafe(12)
                temp_member_path = files_dir / f".tmp_{file_id}{'.xlsx' if is_excel else '.pdf'}"
                member_unpacked = 0
                header = bytearray()
                hasher = hashlib.sha256()
                pdf_header_ok = False
                handle = temp_member_path.open("wb") if is_pdf_ext or is_excel else None

                try:
                    with zf.open(info, "r") as member_stream:
                        while True:
                            chunk = member_stream.read(_CHUNK_SIZE)
                            if not chunk:
                                break
                            member_unpacked += len(chunk)
                            total_unpacked += len(chunk)

                            if member_unpacked > max_file_bytes:
                                raise UploadValidationError(
                                    status.HTTP_413_CONTENT_TOO_LARGE,
                                    f"{archive_name}: {display_name} exceeds the per-file size limit",
                                )
                            if total_unpacked > max_uncompressed_bytes:
                                raise UploadValidationError(
                                    status.HTTP_413_CONTENT_TOO_LARGE,
                                    f"{archive_name}: archive unpacks larger than the allowed limit",
                                )
                            if member_unpacked > _COMPRESSION_RATIO_MIN_BYTES and (
                                info.compress_size <= 0
                                or member_unpacked > info.compress_size * max_compression_ratio
                            ):
                                raise UploadValidationError(
                                    status.HTTP_413_CONTENT_TOO_LARGE,
                                    f"{archive_name}: {display_name} compression ratio exceeds the allowed limit",
                                )

                            if len(header) < _PDF_HEADER_SCAN_BYTES:
                                needed = _PDF_HEADER_SCAN_BYTES - len(header)
                                header.extend(chunk[:needed])
                                if is_pdf_ext and bytes(header[:4]) == _ZIP_MAGIC:
                                    raise UploadValidationError(
                                        status.HTTP_400_BAD_REQUEST,
                                        f"{archive_name}: nested ZIP archive is not allowed",
                                    )
                                if _PDF_MAGIC in header:
                                    pdf_header_ok = True

                            if handle is not None:
                                hasher.update(chunk)
                                handle.write(chunk)
                except BaseException:
                    if handle is not None:
                        handle.close()
                        handle = None
                    remove_file_quietly(temp_member_path)
                    raise
                finally:
                    if handle is not None:
                        handle.close()

                if is_excel:
                    excel_files.append((temp_member_path, display_name, member_unpacked))
                    continue

                if not is_pdf_ext:
                    skipped.append({"name": display_name, "reason": "not_a_pdf"})
                    continue

                if member_unpacked == 0 or not pdf_header_ok:
                    remove_file_quietly(temp_member_path)
                    skipped.append({"name": display_name, "reason": "invalid_pdf"})
                    continue

                if current_file_count + len(staged) + 1 > max_files_per_batch:
                    remove_file_quietly(temp_member_path)
                    raise UploadValidationError(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"{archive_name}: batch exceeds the maximum number of files ({max_files_per_batch})",
                    )
                if member_unpacked > batch_bytes_left:
                    remove_file_quietly(temp_member_path)
                    raise UploadValidationError(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"{archive_name}: batch exceeds the total size limit",
                    )

                batch_bytes_left -= member_unpacked
                final_path = batch_file_path(data_dir, batch_id, file_id)
                staged.append((file_id, temp_member_path, final_path, display_name, member_unpacked, hasher.hexdigest()))
    except UploadValidationError:
        for tmp_p in [s[1] for s in staged] + [e[0] for e in excel_files]:
            remove_file_quietly(tmp_p)
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError, UnicodeDecodeError, ValueError) as exc:
        for tmp_p in [s[1] for s in staged] + [e[0] for e in excel_files]:
            remove_file_quietly(tmp_p)
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{archive_name}: damaged or unreadable ZIP archive",
        ) from exc

    return staged, skipped, excel_files


async def stream_and_extract_zip(
    upload: UploadFile,
    *,
    data_dir: Path,
    batch_id: str,
    files_dir: Path,
    archive_name: str,
    current_file_count: int,
    remaining_batch_bytes: int,
    max_zip_file_bytes: int,
    max_files_per_batch: int,
    max_file_bytes: int,
    max_entries: int,
    max_uncompressed_bytes: int,
    max_compression_ratio: float,
) -> tuple[list[tuple[str, Path, Path, str, int, str]], list[dict[str, str]], list[tuple[Path, str, int]]]:
    """Stream an uploaded .zip to a temp file, validate limits, and stage valid PDF and Excel members."""
    if not archive_name.lower().endswith(".zip"):
        raise UploadValidationError(
            status.HTTP_400_BAD_REQUEST,
            f"{archive_name}: archive must have a .zip extension",
        )

    files_dir.mkdir(parents=True, exist_ok=True)
    temp_zip_path = files_dir / f".tmp_zip_{secrets.token_urlsafe(8)}.zip"
    total_zip_bytes = 0

    try:
        with temp_zip_path.open("wb") as handle:
            while True:
                chunk = await upload.read(_CHUNK_SIZE)
                if not chunk:
                    break
                total_zip_bytes += len(chunk)
                if total_zip_bytes > max_zip_file_bytes:
                    raise UploadValidationError(
                        status.HTTP_413_CONTENT_TOO_LARGE,
                        f"{archive_name}: ZIP archive exceeds the size limit",
                    )
                await anyio.to_thread.run_sync(handle.write, chunk)

        return await anyio.to_thread.run_sync(
            lambda: _extract_zip_members_sync(
                temp_zip_path,
                data_dir=data_dir,
                batch_id=batch_id,
                files_dir=files_dir,
                archive_name=archive_name,
                current_file_count=current_file_count,
                remaining_batch_bytes=remaining_batch_bytes,
                max_files_per_batch=max_files_per_batch,
                max_file_bytes=max_file_bytes,
                max_entries=max_entries,
                max_uncompressed_bytes=max_uncompressed_bytes,
                max_compression_ratio=max_compression_ratio,
            )
        )
    finally:
        remove_file_quietly(temp_zip_path)
