"""CLI entry point for serving the local web API strictly on loopback."""

from __future__ import annotations

import argparse
import errno
import os
import sys
from dataclasses import replace
from pathlib import Path

import uvicorn

from .app import create_app
from .lock import DataDirLock, DataDirLockError
from .public import load_public_settings
from .security import is_loopback_host
from .settings import load_app_settings


def main(argv: list[str] | None = None) -> int:
    """Start the local API server on a loopback address only."""
    settings = load_app_settings()
    parser = argparse.ArgumentParser(description="Run local HazSheet API server.")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT") or settings.port), help="Bind port")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Override the server data directory",
    )
    args = parser.parse_args(argv)

    if load_public_settings() is None and not is_loopback_host(args.host):
        sys.stderr.write("Refusing non-loopback host; only 127.0.0.1 / localhost is allowed unless public mode is on.\n")
        raise SystemExit(2)

    data_dir = settings.data_dir
    if args.data_dir is not None:
        data_dir = args.data_dir.resolve()
        data_dir.mkdir(parents=True, exist_ok=True)

    served_settings = replace(settings, port=args.port, data_dir=data_dir)
    data_lock = DataDirLock(data_dir)
    try:
        data_lock.acquire()
    except DataDirLockError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    data_lock.release()

    try:
        sys.stdout.write(f"HazSheet app running at http://{args.host}:{args.port}\n")
        sys.stdout.flush()
        uvicorn.run(
            create_app(served_settings),
            host=args.host,
            port=args.port,
            log_level="warning",
        )
    except OSError as exc:
        if exc.errno in (errno.EADDRINUSE, 10048) or "address already in use" in str(exc).lower():
            sys.stderr.write(f"Port {args.port} is already in use on {args.host}.\n")
        else:
            sys.stderr.write(f"Could not start server on {args.host}:{args.port}: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
