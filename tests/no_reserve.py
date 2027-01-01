"""Module fixture: tests with hosted model doubles must not depend on the repository's held-out reserve.

Import ``setUpModule`` and ``tearDownModule`` into a test module to use it.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import patch

from sds_core.runtime import heldout

_PATCHERS: list = []


def setUpModule() -> None:
    """Point the guard at an empty reserve list."""
    folder = tempfile.TemporaryDirectory()
    empty = Path(folder.name) / "empty_reserve.txt"
    empty.write_text("# nothing reserved\n", encoding="utf-8")
    _PATCHERS.append(patch.object(heldout, "RESERVE_FILE", empty))
    for patcher in _PATCHERS:
        patcher.start()
    _PATCHERS.append(folder)


def tearDownModule() -> None:
    """Restore the real reserve list."""
    folder = _PATCHERS.pop()
    for patcher in _PATCHERS:
        patcher.stop()
    _PATCHERS.clear()
    folder.cleanup()
