"""Package-level test setup: isolate SDS_MONTHLY_LEDGER_PATH from the real data/ ledger."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

if not os.environ.get("SDS_MONTHLY_LEDGER_PATH", "").strip():
    _TEST_LEDGER_DIR = tempfile.mkdtemp(prefix="sds_test_ledger_")
    os.environ["SDS_MONTHLY_LEDGER_PATH"] = str(Path(_TEST_LEDGER_DIR) / "monthly_spend.jsonl")
    atexit.register(lambda: shutil.rmtree(_TEST_LEDGER_DIR, ignore_errors=True))
