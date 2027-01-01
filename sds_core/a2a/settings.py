"""A2A server settings: defaults, the bearer token and the limits read from reference/agent_settings.json."""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..reference import DEFAULT_REFERENCE_DIR
from ..runtime.model import _read_dotenv_values

DEFAULT_MAX_FILES_PER_REQUEST = 20
DEFAULT_MAX_BODY_BYTES = 1048576
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_REQUESTS_PER_MINUTE = 600


def load_a2a_token(env_path: Path | None = None) -> str:
    """Load SDS_A2A_TOKEN from environment or .env without logging its value."""
    dotenv = _read_dotenv_values(
        env_path or (Path(__file__).resolve().parents[2] / ".env"),
        ("SDS_A2A_TOKEN",),
    )
    return (os.environ.get("SDS_A2A_TOKEN") or dotenv.get("SDS_A2A_TOKEN", "")).strip()


def _read_a2a_limit(ref_dir: Path, key: str, default: int) -> int:
    """Return the integer a2a.<key> (at least 1) from agent_settings.json, else the default."""
    settings_path = ref_dir / "agent_settings.json"
    if not settings_path.is_file():
        return default
    raw = json.loads(settings_path.read_text(encoding="utf-8"))
    a2a_cfg = raw.get("a2a") if isinstance(raw, dict) else None
    if isinstance(a2a_cfg, dict) and isinstance(a2a_cfg.get(key), int):
        val = a2a_cfg[key]
        if val >= 1:
            return val
    return default


def load_max_files_per_request(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> int:
    """Read a2a.max_files_per_request from reference/agent_settings.json."""
    return _read_a2a_limit(ref_dir, "max_files_per_request", DEFAULT_MAX_FILES_PER_REQUEST)


def load_max_body_bytes(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> int:
    """Read a2a.max_body_bytes from reference/agent_settings.json."""
    return _read_a2a_limit(ref_dir, "max_body_bytes", DEFAULT_MAX_BODY_BYTES)


def load_max_requests_per_minute(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> int:
    """Read a2a.max_requests_per_minute from reference/agent_settings.json (per client address)."""
    return _read_a2a_limit(ref_dir, "max_requests_per_minute", DEFAULT_MAX_REQUESTS_PER_MINUTE)
