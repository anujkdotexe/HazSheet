"""Command line of the A2A server: python -m sds_core.a2a.server."""

from __future__ import annotations

import argparse
import sys
import threading

from ..runtime.runner import add_model_cli_args, build_model_from_cli_args
from .app import A2AServer
from .card import A2A_SPEC_VERSION


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run A2A v1.0.0 server for SDS extraction.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--runs-dir", default=None)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--owner-user-id", default=None)
    parser.add_argument("--public-url", default=None)
    parser.add_argument("--insecure-localhost", action="store_true")
    add_model_cli_args(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the A2A v1.0.0 server."""
    args = _build_cli_parser().parse_args(argv)

    try:
        server = A2AServer(
            host=args.host,
            port=args.port,
            input_dir=args.input_dir,
            runs_dir=args.runs_dir,
            data_dir=args.data_dir,
            owner_user_id=args.owner_user_id,
            public_url=args.public_url,
            insecure_localhost=args.insecure_localhost,
            model_factory=lambda: build_model_from_cli_args(args),
        )
    except (ValueError, TypeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(
        f"A2A v{A2A_SPEC_VERSION} server listening on {server.base_url} (auth={server.token_label})",
        file=sys.stderr,
    )
    server.start()
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.stop()
    return 0
