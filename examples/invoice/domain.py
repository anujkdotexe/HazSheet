"""A second, very small domain: the number, date and total of an invoice in a text file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_core.limits import AgentLimits
from agent_core.loop import Agent, Observation
from agent_core.schema import action_schema, closed, fence, nullable, step_instructions

TOOLS = ("search_text", "read_lines", "submit")
_VALUE = closed({"value": nullable("string"), "quote": nullable("string")})
RECORD = closed({"number": _VALUE, "date": _VALUE, "total": _VALUE, "doubts": {"type": "array", "items": {"type": "string"}}})
ARGUMENTS = {
    "query": nullable("string"), "first_line": nullable("integer"), "last_line": nullable("integer"),
    "record": {"anyOf": [RECORD, {"type": "null"}]},
}


def build(source: str, tag: str, model: Any) -> tuple[Agent, str]:
    lines = Path(source).read_text(encoding="utf-8").splitlines()

    def shown(numbers: list[int]) -> str:
        return fence(tag, "\n".join(f"{n}: {lines[n - 1]}" for n in numbers))

    def search_text(action: dict[str, Any]) -> Observation:
        query = str(action.get("query") or "").casefold()
        found = [n for n, line in enumerate(lines, 1) if query and query in line.casefold()][:20]
        return Observation(shown(found), f"{len(found)} lines")

    def read_lines(action: dict[str, Any]) -> Observation:
        first = max(1, action.get("first_line") or 1)
        last = min(len(lines), action.get("last_line") or first + 39, first + 79)
        return Observation(shown(list(range(first, last + 1))), f"lines {first}-{last}")

    def accept(action: dict[str, Any]) -> str | None:
        record = action.get("record")
        if not isinstance(record, dict) or set(RECORD["properties"]) - set(record):
            return "give a record with number, date, total and doubts"
        for name in ("number", "date", "total"):
            value = record[name] or {}
            if value.get("value") and not any((value.get("quote") or "\0") in line for line in lines):
                return f"the quote of {name} is not a line of the invoice"
        return None

    instructions = (Path(__file__).with_name("instructions.md")).read_text(encoding="utf-8")
    agent = Agent(
        name="invoice", instructions=f"{instructions}\n\n{step_instructions(tag, TOOLS)}",
        action_schema=action_schema(TOOLS, ARGUMENTS), tools={"search_text": search_text, "read_lines": read_lines},
        final_tool="submit", accept=accept, allowed=TOOLS, limits=AgentLimits(max_steps=10),
        fence=lambda text: fence(tag, text),
    )
    return agent, f"Extract the record of one invoice of {len(lines)} lines. {json.dumps({'file': Path(source).name})}"
