"""Made-up sample files whose run is a recording: real agent steps, scripted replies, no model call.

A batch holding exactly one sample file is replayed. The delay between steps is a chosen value that makes the
progress screen readable (reference/samples.json); it is not a measurement of a real run. Running the same sample
again in the same visit is served by the app's same file cache, without any replay.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from sds_core.reference.base import DEFAULT_REFERENCE_DIR
from sds_core.runtime.model import FakeModel

SAMPLE_MODEL_NAME = "sample-replay"
_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Sample:
    id: str
    title: str
    description: str
    file_name: str
    folder: str
    sha256: str
    seconds_per_step: float

    def public(self) -> dict[str, str]:
        return {"id": self.id, "title": self.title, "description": self.description, "file_name": self.file_name}


@lru_cache(maxsize=1)
def load_samples() -> tuple[Sample, ...]:
    data = json.loads((DEFAULT_REFERENCE_DIR / "samples.json").read_text(encoding="utf-8"))
    return tuple(
        Sample(
            id=item["id"], title=item["title"], description=item["description"], file_name=item["file_name"],
            folder=item["folder"], seconds_per_step=float(data["seconds_per_step"]),
            sha256=hashlib.sha256((_ROOT / item["folder"] / item["file_name"]).read_bytes()).hexdigest(),
        )
        for item in data["samples"]
    )


def sample_for_batch(batch_dir: Path) -> Sample | None:
    """The sample a batch holds, when it holds one file and that file is a sample, byte for byte."""
    files = [path for path in batch_dir.rglob("*.pdf") if path.is_file()]
    if len(files) != 1:
        return None
    digest = hashlib.sha256(files[0].read_bytes()).hexdigest()
    return next((sample for sample in load_samples() if sample.sha256 == digest), None)


class SampleModel(FakeModel):
    """The recorded replies of one sample, given at a readable pace."""

    def __init__(self, sample: Sample) -> None:
        recorded = json.loads((_ROOT / sample.folder / "replies.json").read_text(encoding="utf-8"))
        super().__init__([json.dumps(reply) for reply in recorded], model_name=SAMPLE_MODEL_NAME)
        self._seconds = sample.seconds_per_step
        self._last = self.replies[-1]
        self.sample_id = sample.id

    def generate(self, messages: list[dict[str, str]], response_schema: dict[str, Any] | None = None) -> Any:
        time.sleep(self._seconds)
        if not self.replies:  # a second look by the checks gets the same answer
            self.replies.append(self._last)
        return super().generate(messages, response_schema)
