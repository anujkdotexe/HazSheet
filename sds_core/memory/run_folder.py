"""Read a finished run folder: each file's record with the steps its brain-mode agents took."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..runtime.store.state import StateStore
from ..runtime.trace import read_trace_events

_STEP_EVENTS = ("tool_call", "submit", "refusal")
_LEAD = "brain"


@dataclass(frozen=True)
class Unit:
    """One SDS of a run."""

    key: str  # the file id in the trace
    record: dict[str, Any]
    steps: list[dict[str, Any]]  # agent decisions of the last attempt, lead and helpers
    events: list[dict[str, Any]]  # every trace event of this file


def _place(record: dict[str, Any]) -> tuple[str, Any, Any]:
    return str(record.get("file_name") or ""), record.get("page_from"), record.get("page_to")


def agent_steps(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The brain agents' decisions; a file that was done again counts from where its lead last began."""
    steps = [
        e for e in events
        if e.get("event_type") in _STEP_EVENTS and str(e.get("agent") or "").startswith(_LEAD)
    ]
    starts = [i for i, e in enumerate(steps) if e.get("agent") == _LEAD and e.get("step") == 1]
    return steps[starts[-1]:] if starts else steps


def load_units(run_dir: str | Path) -> list[Unit]:
    """Records of the run in the order they were saved, each with its trace."""
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise ValueError(f"Run folder not found: {run_dir}")
    records: list[dict[str, Any]] = []
    path = run_dir / "records.json"
    if path.is_file():
        records = json.loads(path.read_text(encoding="utf-8"))
    events = read_trace_events(run_dir / "trace.jsonl")
    run_id = next((str(e["run_id"]) for e in events if e.get("run_id")), "")
    rows: list[tuple[str, dict[str, Any]]] = []
    if (run_dir / "state.sqlite").is_file():
        with StateStore(run_dir / "state.sqlite") as state:
            saved = state.list_run_extractions(run_id)
        final = {_place(r): r for r in records}
        for key, _name, _status, record_json in saved:
            record = json.loads(record_json)
            rows.append((key, final.get(_place(record), record)))
    if not rows:
        keys = {str(e.get("file_id")) for e in agent_steps(events)}
        for record in records:
            only = len(keys) == 1 and len(records) == 1
            rows.append((next(iter(keys)) if only else str(record.get("file_name") or ""), record))
    units = []
    for key, record in rows:
        own = [e for e in events if str(e.get("file_id") or "") == key]
        units.append(Unit(key=key, record=record, steps=agent_steps(own), events=events_of(events, key)))
    return units


def events_of(events: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Every trace event of one file."""
    hashes = {key, key.split(":", 1)[0]}
    return [e for e in events if str(e.get("file_id") or e.get("file_hash") or "") in hashes]
