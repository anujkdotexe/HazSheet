"""OS-level single-process ownership lock for the API data folder."""

from __future__ import annotations

import os
import threading
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

_IN_PROCESS_GUARD = threading.Lock()
_IN_PROCESS_LOCKS: dict[Path, tuple[int, int]] = {}


class DataDirLockError(RuntimeError):
    """Raised when another server process already owns the data folder."""


def _lock_fd(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    if os.name == "nt":
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


class DataDirLock:
    """Advisory OS file lock ensuring one server process owns a data folder at a time."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.lock_path = (self.data_dir / "app.lock").resolve()
        self._acquired = False

    def acquire(self) -> bool:
        """Acquire ownership of the data folder.

        Returns True if this call acquired the primary lock for this process
        (meaning startup recovery may run), or False if another app instance
        in the same process already holds it. Raises DataDirLockError if another
        OS process holds the lock.
        """
        with _IN_PROCESS_GUARD:
            if self.lock_path in _IN_PROCESS_LOCKS:
                fd, count = _IN_PROCESS_LOCKS[self.lock_path]
                _IN_PROCESS_LOCKS[self.lock_path] = (fd, count + 1)
                self._acquired = True
                return False

            self.data_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR)
            try:
                _lock_fd(fd)
            except OSError as exc:
                os.close(fd)
                raise DataDirLockError(
                    f"Another server is already running on data folder {self.data_dir}."
                ) from exc

            _IN_PROCESS_LOCKS[self.lock_path] = (fd, 1)
            self._acquired = True
            return True

    def release(self) -> None:
        """Release this instance's reference to the data folder lock."""
        if not self._acquired:
            return
        with _IN_PROCESS_GUARD:
            self._acquired = False
            entry = _IN_PROCESS_LOCKS.get(self.lock_path)
            if entry is None:
                return
            fd, count = entry
            if count > 1:
                _IN_PROCESS_LOCKS[self.lock_path] = (fd, count - 1)
                return
            _IN_PROCESS_LOCKS.pop(self.lock_path, None)
            try:
                _unlock_fd(fd)
            finally:
                os.close(fd)
