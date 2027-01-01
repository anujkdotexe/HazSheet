"""Command line: copy the app's data folder and spend ledger to a dated backup folder (server stopped).

Restore: stop the server, then put the copied ``app`` folder (and ``monthly_spend.jsonl``) back under ``data``.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from sds_core.runtime.spend.monthly_ledger import resolve_monthly_ledger_path

from .lock import DataDirLock, DataDirLockError
from .settings import load_app_settings

_LOG_NAME = "backup.log"


def _log(log_path: Path, message: str) -> None:
    line = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {message}"
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def back_up(data_dir: Path, out_dir: Path, *, ledger_path: Path) -> Path:
    """Copy data_dir and the spend ledger into a new dated folder under out_dir and return it."""
    data_dir, out_dir = data_dir.resolve(), out_dir.resolve()
    if not (data_dir / "app.sqlite").is_file():
        raise ValueError(f"No app data to back up in {data_dir}")
    if out_dir.is_relative_to(data_dir):
        raise ValueError("The backup folder must be outside the data folder")
    lock = DataDirLock(data_dir)
    lock.acquire()  # a running server holds it: a copy taken while it writes could be inconsistent
    try:
        target = out_dir / f"sds-backup-{datetime.now().astimezone():%Y%m%d-%H%M%S}"
        target.mkdir(parents=True)  # never writes over an earlier backup
        log_path = target / _LOG_NAME
        items = [p for p in sorted(data_dir.iterdir()) if p.resolve() != lock.lock_path]
        if ledger_path.is_file():
            items.append(ledger_path)
        for number, item in enumerate(items, start=1):
            started = time.monotonic()
            destination = target / ledger_path.name if item == ledger_path else target / "app" / item.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if item.is_dir():
                shutil.copytree(item, destination)
            else:
                shutil.copy2(item, destination)
            _log(log_path, f"Copied item {number}/{len(items)} ({item.name}) in {time.monotonic() - started:.1f}s")
        return target
    finally:
        lock.release()


def main(argv: list[str] | None = None) -> int:
    """Entry point of ``python -m app.api.backup``."""
    settings = load_app_settings()
    parser = argparse.ArgumentParser(description="Back up the app data folder (stop the server first).")
    parser.add_argument("--out", type=Path, required=True, help="Folder to put the backup in")
    parser.add_argument("--data-dir", type=Path, default=settings.data_dir, help="Data folder to back up")
    args = parser.parse_args(argv)
    try:
        target = back_up(args.data_dir, args.out, ledger_path=resolve_monthly_ledger_path())
    except (ValueError, OSError, DataDirLockError) as exc:
        sys.stderr.write(f"Backup failed: {exc}\n")
        return 1
    sys.stdout.write(f"Backup written to {target}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
