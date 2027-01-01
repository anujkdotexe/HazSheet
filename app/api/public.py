"""Public mode: visitor sessions without admin rights, limits on the shared key, and clearing visitor data.

Off unless HAZSHEET_PUBLIC=1. Everything a visitor may change is listed here; any other change is refused.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium

from app.cloud.redis import RedisUnavailableError, pipeline, redis_settings

from sds_core.reference.base import DEFAULT_REFERENCE_DIR
from sds_core.runtime.store.app_accounts import ROLE_USER

_logger = logging.getLogger(__name__)

VISITOR_PREFIX = "visitor-"
OWN_KEY_HEADER = "x-gemini-key"
_OWN_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{20,200}$")
_ID = r"[^/]+"
# The only requests a public visitor may use to change something. Deny by default.
_ALLOWED_CHANGES = tuple(
    (method, re.compile(pattern))
    for method, pattern in (
        ("DELETE", r"^/api/session$"),
        ("POST", r"^/api/batches$"),
        ("DELETE", rf"^/api/batches/{_ID}$"),
        ("POST", rf"^/api/batches/{_ID}/files$"),
        ("DELETE", rf"^/api/batches/{_ID}/files/{_ID}$"),
        ("POST", rf"^/api/batches/{_ID}/run$"),
        ("POST", rf"^/api/runs/{_ID}/stop$"),
        ("POST", rf"^/api/runs/{_ID}/drive$"),
        ("DELETE", rf"^/api/runs/{_ID}$"),
        ("POST", rf"^/api/runs/{_ID}/export$"),
        ("POST", rf"^/api/records/{_ID}/(open|edit|undo|lifecycle|repeat-decision)$"),
        ("PUT", r"^/api/settings$"),  # display choices only: shared settings need an Admin
        ("POST", r"^/api/settings/delete-data$"),
    )
)
_HIDDEN_READS = re.compile(r"^/api/(admin|archive|spend)(/|$)")


@dataclass(frozen=True)
class PublicSettings:
    """Limits for a public site, from reference/public_limits.json and the environment."""

    host: str
    max_files_per_run: int
    max_file_bytes: int
    max_pages_per_file: int
    runs_per_visitor_per_minute: int
    runs_per_visitor_per_day: int
    runs_per_day: int
    visitors_per_address_per_day: int
    visitors_per_day: int
    run_budget_usd: float
    monthly_limit_usd: float
    data_ttl_minutes: int
    model_base_url: str
    model_name: str


def load_public_settings(env: dict[str, str] | None = None) -> PublicSettings | None:
    """The public settings, or None when public mode is off."""
    env = dict(os.environ) if env is None else env
    if env.get("HAZSHEET_PUBLIC", "").strip() != "1":
        return None
    host = env.get("HAZSHEET_PUBLIC_HOST", "").strip().lower()
    if not host or "/" in host:
        raise ValueError("HAZSHEET_PUBLIC_HOST must be a host name such as hazsheet.example.org")
    data = json.loads((DEFAULT_REFERENCE_DIR / "public_limits.json").read_text(encoding="utf-8"))
    data.pop("description", None)
    data["model_base_url"] = env.get("GEMINI_BASE_URL", "").strip() or data["model_base_url"]
    data["model_name"] = env.get("GEMINI_MODEL_NAME", "").strip() or data["model_name"]
    return PublicSettings(host=host, **data)


def tighten(settings: Any, public: PublicSettings) -> Any:
    """The app settings with the public upload limits; ZIP and list uploads are closed by the allowlist."""
    return replace(
        settings,
        max_files_per_batch=public.max_files_per_run,
        max_file_bytes=public.max_file_bytes,
        max_batch_bytes=public.max_file_bytes * public.max_files_per_run,
        public_host=public.host,
    )


def visitor_may(method: str, path: str) -> bool:
    """True when a visitor's request is one of the allowed ones."""
    if method in ("GET", "HEAD", "OPTIONS"):
        return _HIDDEN_READS.match(path) is None
    return any(method == allowed and pattern.match(path) for allowed, pattern in _ALLOWED_CHANGES)


def hide_spend(payload: dict[str, Any], public: PublicSettings | None) -> dict[str, Any]:
    """The settings as a visitor sees them: the run cap, and nothing about the site's spend or model keys."""
    if public is None:
        return payload
    return {
        **payload,
        "default_run_budget_usd": public.run_budget_usd,
        "monthly_limit_usd": None,
        "stored_monthly_limit_usd": None,
        "env_monthly_limit_usd": None,
        "capped_by_env": False,
        "monthly_limit_note": None,
        "available_profiles": [],
    }


def client_address(headers: Any, peer: str) -> str:
    """The visitor's address. Only Vercel's own header is believed, and only on Vercel, which overwrites whatever a
    client sends. Anywhere else a forwarding header is the caller's word, so the connection's address is used."""
    if os.environ.get("VERCEL"):
        for name in ("x-vercel-forwarded-for", "x-real-ip"):
            given = (headers.get(name) or "").split(",")[0].strip()
            if given:
                return given
    return peer


def hide_cost(payload: dict[str, Any], user_id: str) -> dict[str, Any]:
    """A run as its owner sees it: a visitor of the public site is shown no spend or cap figures."""
    if not user_id.startswith(VISITOR_PREFIX):
        return payload
    keys = ("spend_usd", "spend_inr", "budget_usd", "budget_inr")
    return {**payload, **{key: None for key in keys if key in payload}}


def check_own_key(value: str | None) -> str | None:
    """A visitor's own key, or None when none was sent. The message never repeats what was sent."""
    if value is None or not value.strip():
        return None
    if not _OWN_KEY_RE.match(value.strip()):
        raise ValueError("That does not look like a Gemini API key.")
    return value.strip()


def pages_over_limit(paths: list[Path], limit: int) -> str | None:
    """The name of the first file with more pages than the limit, else None. An unreadable file is left to the run."""
    for path in paths:
        try:
            doc = pdfium.PdfDocument(str(path))
        except (pdfium.PdfiumError, OSError, ValueError):
            continue
        try:
            if len(doc) > limit:
                return path.name
        finally:
            doc.close()
    return None


DAILY_MESSAGE = "This demo has reached its daily limit. Please try again tomorrow."
MINUTE_MESSAGE = "Too many requests. Please wait a minute and try again."


class Quota:
    """Counts of use. Addresses are only ever stored hashed.

    With KV_REST_API_URL and KV_REST_API_TOKEN set (Upstash Redis, as ChemShield uses) the counts are shared by all
    instances and survive restarts. Without them, or if Redis cannot be reached, the daily counts are kept in a
    small file on this machine and the per minute counts in memory.
    """

    def __init__(self, path: Path, clock: Callable[[], datetime] | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._recent: dict[str, list[float]] = {}
        self.require_shared = False  # serverless: counts of one instance would not be a limit, so refuse instead

    def _shared(self, key: str, seconds: int) -> int | None:
        """Add one to a Redis count and return it; None when Redis is not set up or not reachable."""
        try:
            return int(pipeline(["INCR", key], ["EXPIRE", key, seconds])[0])
        except RedisUnavailableError as exc:
            if self.require_shared:
                raise
            if redis_settings() is not None:  # an outage of the counter must not take the demo down
                _logger.warning("Shared usage limit unavailable (%s); using local counts.", exc)
            return None

    def _hashed(self, address: str, salt: str) -> str:
        secret = (redis_settings() or ("", salt))[1]
        return hashlib.sha256(f"{secret}{address}".encode()).hexdigest()[:24]

    def too_fast(self, address: str, per_minute: int) -> bool:
        """Count one request; True when this address has made too many in the last minute."""
        now = self._clock()
        who = self._hashed(address, "minute")
        shared = self._shared(f"hazsheet:minute:{who}:{now:%Y%m%d%H%M}", 120)
        if shared is not None:
            return shared > per_minute
        with self._lock:
            tick = time.monotonic()
            hits = [t for t in self._recent.get(who, []) if tick - t < 60]
            full = len(hits) >= per_minute
            self._recent[who] = hits if full else [*hits, tick]
            return full

    def _load(self) -> dict[str, Any]:
        today = self._clock().date().isoformat()
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if data.get("day") != today:
            data = {"day": today, "salt": secrets.token_hex(16), "counts": {}}
        return data

    def take(self, kind: str, address: str, *, per_address: int, total: int) -> str | None:
        """Count one use. Returns "address" or "total" when that limit is already reached, else None."""
        day = self._clock().date().isoformat()
        who_shared = self._hashed(address, day)
        mine_shared = self._shared(f"hazsheet:{kind}:{day}:{who_shared}", 172800)
        if mine_shared is not None:
            if mine_shared > per_address:  # do not use up everyone's count with one visitor's refusals
                return "address"
            all_shared = self._shared(f"hazsheet:{kind}:{day}:all", 172800)
            if all_shared is not None:
                return "total" if all_shared > total else None
        with self._lock:
            data = self._load()
            who = hashlib.sha256(f"{data['salt']}{address}".encode()).hexdigest()[:24]
            mine, everyone = f"{kind}:{who}", f"{kind}:*"
            counts = data["counts"]
            if counts.get(mine, 0) >= per_address:
                return "address"
            if counts.get(everyone, 0) >= total:
                return "total"
            counts[mine] = counts.get(mine, 0) + 1
            counts[everyone] = counts.get(everyone, 0) + 1
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(data), encoding="utf-8")
            return None


def new_visitor(store: Any) -> tuple[str, str]:
    """A fresh account with no admin rights and a random password nobody is shown."""
    user_id = f"{VISITOR_PREFIX}{secrets.token_hex(6)}"
    password = secrets.token_urlsafe(24)
    store.create_user(user_id, password, role=ROLE_USER)
    return user_id, password


def purge_visitors(app_state: Any, ttl_minutes: int, now: datetime | None = None) -> int:
    """Delete the files, records and runs of visitors older than the time limit."""
    from .settings_api import delete_all_user_data

    cutoff = (now or datetime.now(UTC)) - timedelta(minutes=ttl_minutes)
    manager = app_state.run_manager
    done = 0
    for account in app_state.store.list_accounts():
        user_id = account["user_id"]
        if not user_id.startswith(VISITOR_PREFIX) or not account["active"]:
            continue
        created = datetime.fromisoformat(account["created_at"])
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if created > cutoff:
            continue
        try:
            manager.stop_user_runs(user_id)
            delete_all_user_data(manager, data_dir=manager.settings.data_dir, user_id=user_id, confirm=True)
            app_state.archive.delete_owner(user_id)
            app_state.store.set_active(user_id, False)  # ends the visitor's sessions
            done += 1
        except Exception:  # noqa: BLE001  # one visitor's data must not stop the others being cleared
            _logger.warning("Could not clear the data of %s; it will be tried again", user_id, exc_info=True)
    return done
