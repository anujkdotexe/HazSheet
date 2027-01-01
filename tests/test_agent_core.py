"""The core runs a domain that has nothing to do with SDS."""

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_core.domain import run_domain
from agent_core.loop import _summarise_args
from agent_core.model import ModelResponse, OpenAICompatibleModel
from agent_core.trace import JsonlTrace

ROOT = Path(__file__).resolve().parent.parent


class Scripted:
    model_name = "scripted"

    def __init__(self, *replies: dict) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def generate(self, messages, response_schema=None):
        self.seen.append(messages)
        return ModelResponse(text=json.dumps(self.replies.pop(0)), model_name=self.model_name)


def _record(total_quote: str) -> dict:
    value = lambda v, q: {"value": v, "quote": q}
    return {"number": value("INV-0042", "Invoice No: INV-0042"), "date": value("3 March 2026", "Date: 3 March 2026"),
            "total": value("18.60", total_quote), "doubts": []}


class AgentCoreTest(unittest.TestCase):
    def test_a_second_domain_runs_on_the_core(self) -> None:
        model = Scripted(
            {"tool": "search_text", "query": "total", "reason": "find the total"},
            {"tool": "submit", "record": _record("Total: 18.60"), "reason": "a wrong quote"},
            {"tool": "submit", "record": _record("Total due         18.60 GBP"), "reason": "fixed"},
        )
        with tempfile.TemporaryDirectory() as folder:
            trace = JsonlTrace(Path(folder) / "trace.jsonl")
            outcome = run_domain(ROOT / "examples/invoice", str(ROOT / "examples/invoice/sample.txt"), model, trace=trace)
            self.assertIn('"submit"', trace.trace_path.read_text(encoding="utf-8"))
        self.assertEqual((outcome.status, outcome.steps), ("done", 3))
        self.assertIn("not a line of the invoice", model.seen[2][-1]["content"])

    def test_the_core_imports_only_the_standard_library(self) -> None:
        for path in (ROOT / "agent_core").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
                if isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [str(node.module)]
                for name in names:
                    self.assertIn(name.split(".")[0], sys.stdlib_module_names, path.name)

    def test_the_trace_writes_only_the_values_a_domain_allows(self) -> None:
        action = {"tool": "read", "reason": "r", "pages": [2], "query": "made-up words", "record": None}
        self.assertEqual(_summarise_args(action, ("pages",)), "pages=[2], query given")
        self.assertEqual(_summarise_args(action, ()), "pages given, query given")

    def test_the_plain_client_refuses_an_unencrypted_address(self) -> None:
        for address in ("http://example.com/v1", "http://localhost.example.com/v1", "http://127.0.0.1@example.com/v1"):
            with self.assertRaises(ValueError):
                OpenAICompatibleModel(address, "key", "model")
        OpenAICompatibleModel("http://localhost:8000/v1", "key", "model")


if __name__ == "__main__":
    unittest.main()
