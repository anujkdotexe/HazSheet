"""The saved session of one file: the model's replies, so a stopped file continues from its last step.

On a new attempt the loop runs again from the start and each request that matches the saved one gets the saved reply
instead of a model call. Tools are local and run again, so what the agents had seen, noted and checked comes back.
The first request that differs (changed instructions, model, file or tool result) ends the replay. The session is
removed when the agent's work ends.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from datetime import date
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json
from .model import ModelResponse

_LOG = logging.getLogger(__name__)
_FOLDER = "brain_sessions"
_SAVED = ("text", "model_name", "input_tokens", "output_tokens", "thinking_tokens", "truncated")


def request_key(*parts: Any) -> str:
    """A digest of everything that decides a reply."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


class Journal:
    """The replies of one file in one run, in the order they were given."""

    def __init__(self, path: Path, run_date: date, tag_prefix: str = "document_") -> None:
        self.path = path
        self._used = 0
        saved = self._load()
        self.replies: list[dict[str, Any]] = saved.get("replies", [])
        # The fence tag and the date are part of the prompts, so a new attempt uses the first attempt's.
        self.tag: str = saved.get("tag") or f"{tag_prefix}{secrets.token_hex(8)}"
        self.run_date = date.fromisoformat(saved["run_date"]) if saved.get("run_date") else run_date

    @classmethod
    def beside(
        cls, trace_path: Path, run_id: str, file_id: str, run_date: date, tag_prefix: str = "document_"
    ) -> Journal:
        """The session kept in the run folder that holds the trace."""
        name = request_key(run_id, file_id)[:24]
        return cls(Path(trace_path).parent / _FOLDER / f"{name}.json", run_date, tag_prefix)

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _LOG.warning("Saved session could not be read, starting again: %s", exc)
            return {}
        return saved if isinstance(saved, dict) else {}

    def next(self, key: str) -> ModelResponse | None:
        """The saved reply to this request, or None when the model has to be asked."""
        if self._used < len(self.replies) and self.replies[self._used].get("request") == key:
            saved = self.replies[self._used]
            self._used += 1
            return ModelResponse(**{name: saved[name] for name in _SAVED})
        del self.replies[self._used :]
        return None

    def add(self, key: str, response: ModelResponse) -> None:
        """Save a reply just received."""
        self.replies.append({"request": key, **{name: getattr(response, name) for name in _SAVED}})
        self._used = len(self.replies)
        try:
            atomic_write_json(
                self.path, {"tag": self.tag, "run_date": self.run_date.isoformat(), "replies": self.replies}
            )
        except OSError as exc:  # the file can still be finished; only resuming it is lost
            _LOG.warning("Session could not be saved: %s", exc)

    def remove(self) -> None:
        """The work ended: nothing is left to resume."""
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            _LOG.warning("Saved session could not be removed: %s", exc)
