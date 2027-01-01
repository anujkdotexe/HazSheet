"""Settings for the local web API loaded from reference/app_settings.json."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sds_core.reference.base import _REPO_ROOT, DEFAULT_REFERENCE_DIR

_DEFAULT_SETTINGS_FILE = DEFAULT_REFERENCE_DIR / "app_settings.json"


@dataclass(frozen=True)
class AppSettings:
    """Configuration for the local API server and session authentication."""

    port: int = 8000
    data_dir: Path = _REPO_ROOT / "data" / "app"
    session_idle_minutes: int = 30
    failed_signin_limit: int = 5
    failed_signin_wait_seconds: int = 60
    min_password_length: int = 8
    max_files_per_batch: int = 200
    max_file_bytes: int = 52_428_800
    max_batch_bytes: int = 524_288_000
    max_list_names: int = 500
    max_list_file_bytes: int = 5_242_880
    max_list_uncompressed_bytes: int = 20_971_520
    default_body_limit_bytes: int = 65_536
    multipart_overhead_bytes: int = 131_072
    max_zip_file_bytes: int = 104_857_600
    max_zip_entries: int = 500
    max_zip_uncompressed_bytes: int = 524_288_000
    max_zip_compression_ratio: float = 100.0
    estimate_scan_page_input_tokens: int = 1200
    estimate_input_tokens_per_file: int = 90000
    estimate_output_tokens_per_file: int = 6000
    estimate_seconds_per_file: float = 90.0
    estimate_seconds_per_scan_page: float = 2.5
    cookie_name: str = "sds_session"
    default_user_id: str = "owner"
    admin_file_view_repeat_seconds: int = 60
    dev_origin: str = ""
    public_host: str = ""  # set only in public mode (app/api/public.py)
    web_dist_dir: Path = _REPO_ROOT / "web" / "dist"


def _require_pos_int(raw: Any, name: str, path: Path) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError(f"{name} in {path} must be an integer >= 1")
    return raw


def _require_pos_float(raw: Any, name: str, path: Path) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or float(raw) <= 0.0:
        raise ValueError(f"{name} in {path} must be a number > 0")
    return float(raw)


def _parse_dev_origin() -> str:
    raw = os.environ.get("SDS_DEV_ORIGIN", "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "http" or host not in ("127.0.0.1", "localhost", "::1") or parsed.path not in ("", "/"):
        raise ValueError("SDS_DEV_ORIGIN must be an http:// loopback origin (e.g. http://127.0.0.1:5173)")
    return raw.rstrip("/")


def load_app_settings(ref_dir: Path | None = None) -> AppSettings:
    """Load and validate AppSettings from reference/app_settings.json."""
    path = (ref_dir / "app_settings.json") if ref_dir is not None else _DEFAULT_SETTINGS_FILE
    if not path.is_file():
        raise FileNotFoundError(f"Missing reference file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"Reference file {path} must contain a JSON object")

    port = _require_pos_int(data.get("port"), "port", path)
    if port > 65535:
        raise ValueError(f"port in {path} must be <= 65535")
    raw_dir = data.get("data_dir")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise ValueError(f"data_dir in {path} must be a non-empty string")
    data_dir = Path(raw_dir)
    if not data_dir.is_absolute():
        data_dir = _REPO_ROOT / data_dir

    return AppSettings(
        port=port,
        data_dir=data_dir,
        session_idle_minutes=_require_pos_int(data.get("session_idle_minutes"), "session_idle_minutes", path),
        failed_signin_limit=_require_pos_int(data.get("failed_signin_limit"), "failed_signin_limit", path),
        failed_signin_wait_seconds=_require_pos_int(
            data.get("failed_signin_wait_seconds"), "failed_signin_wait_seconds", path
        ),
        min_password_length=_require_pos_int(data.get("min_password_length"), "min_password_length", path),
        max_files_per_batch=_require_pos_int(data.get("max_files_per_batch"), "max_files_per_batch", path),
        max_file_bytes=_require_pos_int(data.get("max_file_bytes"), "max_file_bytes", path),
        max_batch_bytes=_require_pos_int(data.get("max_batch_bytes"), "max_batch_bytes", path),
        max_list_names=_require_pos_int(data.get("max_list_names"), "max_list_names", path),
        max_list_file_bytes=_require_pos_int(data.get("max_list_file_bytes"), "max_list_file_bytes", path),
        max_list_uncompressed_bytes=_require_pos_int(
            data.get("max_list_uncompressed_bytes"), "max_list_uncompressed_bytes", path
        ),
        default_body_limit_bytes=_require_pos_int(
            data.get("default_body_limit_bytes"), "default_body_limit_bytes", path
        ),
        multipart_overhead_bytes=_require_pos_int(
            data.get("multipart_overhead_bytes"), "multipart_overhead_bytes", path
        ),
        max_zip_file_bytes=_require_pos_int(data.get("max_zip_file_bytes"), "max_zip_file_bytes", path),
        max_zip_entries=_require_pos_int(data.get("max_zip_entries"), "max_zip_entries", path),
        max_zip_uncompressed_bytes=_require_pos_int(
            data.get("max_zip_uncompressed_bytes"), "max_zip_uncompressed_bytes", path
        ),
        max_zip_compression_ratio=_require_pos_float(
            data.get("max_zip_compression_ratio"), "max_zip_compression_ratio", path
        ),
        estimate_scan_page_input_tokens=_require_pos_int(
            data.get("estimate_scan_page_input_tokens"), "estimate_scan_page_input_tokens", path
        ),
        estimate_input_tokens_per_file=_require_pos_int(
            data.get("estimate_input_tokens_per_file", 90000), "estimate_input_tokens_per_file", path
        ),
        estimate_output_tokens_per_file=_require_pos_int(
            data.get("estimate_output_tokens_per_file"), "estimate_output_tokens_per_file", path
        ),
        estimate_seconds_per_file=_require_pos_float(
            data.get("estimate_seconds_per_file"), "estimate_seconds_per_file", path
        ),
        estimate_seconds_per_scan_page=_require_pos_float(
            data.get("estimate_seconds_per_scan_page"), "estimate_seconds_per_scan_page", path
        ),
        admin_file_view_repeat_seconds=_require_pos_int(
            data.get("admin_file_view_repeat_seconds", 60), "admin_file_view_repeat_seconds", path
        ),
        dev_origin=_parse_dev_origin(),
    )
