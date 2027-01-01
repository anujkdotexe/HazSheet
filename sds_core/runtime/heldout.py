"""Held-out reserve guard: reserved files are matched by content hash.

The list holds hashes only, so no reserved file is named anywhere in the project.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from pathlib import Path

RESERVE_FILE = Path(__file__).resolve().parents[2] / "reference" / "heldout_reserve.txt"

_HASH_RE = re.compile(r"[0-9a-f]{64}")


class HeldOutReserveError(ValueError):
    """A run was refused because of the held-out reserve."""


def sha256_of(path: str | Path) -> str:
    """Return the SHA-256 of a file's bytes."""
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def load_reserve_hashes(reserve_file: Path) -> set[str]:
    """The reserved hashes. A missing file gives none; a line that is not a hash is refused."""
    if not reserve_file.is_file():
        return set()
    lines = (line.strip() for line in reserve_file.read_text(encoding="utf-8").splitlines())
    entries = [line for line in lines if line and not line.startswith("#")]
    bad = sum(1 for line in entries if not _HASH_RE.fullmatch(line))
    if bad:
        raise HeldOutReserveError(
            f"Refused: {bad} line(s) of the held-out reserve list are not file hashes, so no run can be checked."
        )
    return set(entries)


def check_reserve(
    files: Iterable[tuple[str, str]],
    *,
    allow: Iterable[str] = (),
    hosted: bool,
    reserve_file: Path | None = None,
) -> None:
    """Refuse reserved files. ``files`` holds (file name, SHA-256) pairs; ``allow`` names overrides.

    A paid or hosted run is also refused when the list itself is missing.
    """
    path = reserve_file or RESERVE_FILE
    if hosted and not path.is_file():
        raise HeldOutReserveError(
            "Refused: the held-out reserve list is missing, so a paid or hosted run cannot be checked."
        )
    reserved = load_reserve_hashes(path)
    if not reserved:
        return
    allowed = {Path(n.strip()).name.lower() for n in allow if n.strip()}
    blocked = sum(1 for name, digest in files if digest in reserved and Path(name).name.lower() not in allowed)
    if blocked:
        raise HeldOutReserveError(
            f"Refused: {blocked} file(s) belong to the held-out reserve; name each one explicitly to include it."
        )


def check_reserve_paths(paths: Iterable[str | Path], *, allow: Iterable[str] = (), hosted: bool) -> None:
    """``check_reserve`` for files on disk; paths that do not exist are left to the run itself."""
    check_reserve(
        ((Path(p).name, sha256_of(p)) for p in paths if Path(p).is_file()), allow=allow, hosted=hosted
    )
