"""Sliding-window request limit per client, used by the A2A server and the web API."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable

_MAX_TRACKED_CLIENTS = 1000


class RateLimiter:
    """Allow at most max_requests from one client in any window_seconds."""

    def __init__(
        self, max_requests: int, window_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        if max_requests < 1 or window_seconds <= 0:
            raise ValueError("The request limit and its window must be positive")
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, client: str) -> int | None:
        """Count a request and return None, or (over the limit, not counted) the whole seconds to wait."""
        with self._lock:
            now = self._clock()
            oldest_kept = now - self.window_seconds
            if len(self._hits) >= _MAX_TRACKED_CLIENTS:
                self._hits = {key: hits for key, hits in self._hits.items() if hits and hits[-1] > oldest_kept}
            hits = self._hits.setdefault(client, deque())
            while hits and hits[0] <= oldest_kept:
                hits.popleft()
            if len(hits) >= self.max_requests:
                return max(1, math.ceil(hits[0] - oldest_kept))
            hits.append(now)
            return None
