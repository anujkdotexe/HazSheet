"""Atomic file-write helpers (temp file in target directory, flush, os.replace)."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Write text to path atomically via a same-directory temporary file and os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with tmp_path.open("w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
        for attempt in range(15):
            try:
                os.replace(tmp_path, target)
                return
            except PermissionError:
                if attempt >= 14:
                    raise
                time.sleep(0.01)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: Any, *, indent: int = 2) -> None:
    """Serialize data as JSON and write it atomically to path."""
    atomic_write_text(path, json.dumps(data, indent=indent) + "\n")
