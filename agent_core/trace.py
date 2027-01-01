"""A plain JSON-lines trace. A host with a richer trace passes its own object with the same two methods."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class JsonlTrace:
    """One line per step, limit or event."""

    def __init__(self, path: str | Path) -> None:
        self.trace_path = Path(path)
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)

    def _write(self, line: dict[str, Any]) -> None:
        line = {"timestamp": datetime.now(UTC).isoformat(), **line}
        with self.trace_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, default=str) + "\n")

    def log_decision(self, **line: Any) -> None:
        self._write(line)

    def log_limit(self, **line: Any) -> None:
        self._write({"event_type": "limit", **line})
