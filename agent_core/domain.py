"""A domain is a folder with a domain.py that has ``build(source, tag, model) -> (Agent, task)``."""

from __future__ import annotations

import importlib.util
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .loop import Outcome, Session, run_agent
from .model import ModelClient


def load_domain(folder: str | Path) -> Callable[..., Any]:
    """The build function of the domain in this folder."""
    path = Path(folder) / "domain.py"
    spec = importlib.util.spec_from_file_location(f"domain_{Path(folder).resolve().name}", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise ValueError(f"No domain.py in {folder}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build


def run_domain(folder: str | Path, source: str, model: ModelClient, *, trace: Any = None) -> Outcome:
    """One input through the domain's agent."""
    tag = f"document_{secrets.token_hex(8)}"
    agent, task = load_domain(folder)(source, tag, model)
    session = Session(model=model, run_id="run", file_id=Path(source).name, events=[], trace=trace)
    return run_agent(session, agent, task)
