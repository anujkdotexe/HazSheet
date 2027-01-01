"""python -m agent_core DOMAIN_FOLDER INPUT: run the domain's agent on one input and print what it submits."""

from __future__ import annotations

import argparse
import json
import sys

from .domain import run_domain
from .model import OpenAICompatibleModel
from .trace import JsonlTrace


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_core", description=__doc__)
    parser.add_argument("domain", help="folder that holds domain.py")
    parser.add_argument("source", help="the input the domain reads")
    parser.add_argument("--trace", default="trace.jsonl")
    args = parser.parse_args(argv)
    outcome = run_domain(args.domain, args.source, OpenAICompatibleModel.from_env(), trace=JsonlTrace(args.trace))
    if outcome.final is None:
        print(f"The agent did not finish: {outcome.reason}", file=sys.stderr)
        return 1
    print(json.dumps(outcome.final["record"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
