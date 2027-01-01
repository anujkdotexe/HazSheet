"""A few Redis commands over the Upstash REST API, and the monthly spend cap kept there."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import httpx


class RedisUnavailableError(RuntimeError):
    """Redis is not set up or did not answer. Limits cannot be checked, so the request is refused."""


def redis_settings() -> tuple[str, str] | None:
    """The REST address and token, under the names Upstash or Vercel set."""
    for url_name, token_name in (
        ("KV_REST_API_URL", "KV_REST_API_TOKEN"),
        ("UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"),
    ):
        url, token = os.environ.get(url_name), os.environ.get(token_name)
        if url and token:
            return url, token
    return None


def pipeline(*commands: list[Any]) -> list[Any]:
    """Run the commands in one request and return their results."""
    settings = redis_settings()
    if settings is None:
        raise RedisUnavailableError("Redis is not set up.")
    url, token = settings
    try:
        reply = httpx.post(
            f"{url}/pipeline", headers={"Authorization": f"Bearer {token}"}, timeout=3, json=list(commands)
        )
        reply.raise_for_status()
        return [item["result"] for item in reply.json()]
    except Exception as exc:
        raise RedisUnavailableError(f"Redis did not answer ({type(exc).__name__}).") from exc


class SpendMeter:
    """The site key's spend this month, in millionths of a dollar, shared by every instance.

    A run's whole cap is reserved before its first call and corrected to what it used afterwards. A run that dies
    keeps its full reservation, so the month can only be over counted, never under counted.
    """

    def __init__(self, limit_usd: float) -> None:
        self._limit = round(limit_usd * 1_000_000)

    @staticmethod
    def _key() -> str:
        return f"hazsheet:spend:{datetime.now(UTC):%Y-%m}"

    def has_room(self, usd: float) -> bool:
        used = pipeline(["GET", self._key()])[0]
        return int(used or 0) + round(usd * 1_000_000) <= self._limit

    def reserve(self, usd: float) -> str | None:
        """Hold usd of this month's cap. Returns the month's key to settle later, or None when there is no room."""
        key, amount = self._key(), round(usd * 1_000_000)
        total = int(pipeline(["INCRBY", key, amount], ["EXPIRE", key, 40 * 86400])[0])
        if total > self._limit:
            pipeline(["DECRBY", key, amount])
            return None
        return key

    def settle(self, key: str, reserved_usd: float, used_usd: float) -> None:
        pipeline(["DECRBY", key, round((reserved_usd - used_usd) * 1_000_000)])
