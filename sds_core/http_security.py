"""Shared loopback Host and Origin header validation for local HTTP servers."""

from __future__ import annotations

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    """Return True if host is strictly a loopback hostname or IP."""
    cleaned = host.strip().lower().strip("[]")
    return cleaned in _LOOPBACK_HOSTS


def is_allowed_host_header(host_header: str | None, port: int) -> bool:
    """Return True when the HTTP Host header names localhost or 127.0.0.1 (with optional port)."""
    if not host_header:
        return False
    val = host_header.strip().lower()
    allowed = {
        "127.0.0.1",
        "localhost",
        "[::1]",
        f"127.0.0.1:{port}",
        f"localhost:{port}",
        f"[::1]:{port}",
    }
    return val in allowed


def is_allowed_origin(origin: str | None, port: int, *, dev_origin: str = "") -> bool:
    """Return True if Origin is absent (non-browser) or matches this server's loopback origin (or dev_origin)."""
    if origin is None:
        return True
    val = origin.strip().lower().rstrip("/")
    allowed = {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
    }
    if port == 80:
        allowed.update({"http://127.0.0.1", "http://localhost", "http://[::1]"})
    if dev_origin.strip():
        allowed.add(dev_origin.strip().lower().rstrip("/"))
    return val in allowed
