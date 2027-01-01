"""The provider's cached input token count is recorded, and changes no cost. All data is made up."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sds_core.runtime.models.hosted import HostedOpenAIModel
from sds_core.runtime.runner import run_extraction
from tests.no_reserve import setUpModule, tearDownModule  # noqa: F401
from tests.test_monthly_spend import (
    _chat_ok_body,
    _make_sds_pdf,
    _StubHostedServer,
    _valid_reply_json,
)


class CachedTokensTest(unittest.TestCase):
    def _run(self, details: dict | None) -> tuple[list[dict], dict, list[dict]]:
        """One made-up file through a stub service; returns ledger rows, run summary and trace rows."""
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pdf = folder / "a.pdf"
        pdf.write_bytes(_make_sds_pdf("Alpha"))
        body = _chat_ok_body(_valid_reply_json("Alpha", "Product name: Alpha"), prompt_tokens=8000, completion_tokens=200)
        if details is not None:
            body["usage"]["prompt_tokens_details"] = details
        ledger = folder / "monthly.jsonl"
        run_dir = folder / "run"
        with _StubHostedServer([{"status": 200, "body": body}] * 40) as server:
            model = HostedOpenAIModel(
                base_url=server.base_url, api_key="made-up-key", model_name="gemini-3.8-flash", profile="gemini",
                allow_test_host=True, ledger_path=ledger,
            )
            run_extraction([pdf], model, db_path=run_dir / "state.sqlite", run_dir=run_dir, run_id="r_cached")

        def rows(path: Path) -> list[dict]:
            return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

        summary = json.loads((run_dir / "run_summary.json").read_text(encoding="utf-8"))
        return rows(ledger), summary, rows(run_dir / "trace.jsonl")

    def test_cached_tokens_reach_the_trace_summary_and_ledger(self) -> None:
        ledger, summary, trace = self._run({"cached_tokens": 6000})

        calls = [row for row in trace if row.get("cached_tokens")]
        self.assertTrue(calls)
        total = 6000 * len(calls)
        self.assertEqual({row["cached_tokens"] for row in calls}, {6000})
        self.assertEqual(sum(row["cached_tokens"] for row in ledger), total)
        self.assertEqual(summary["tokens"]["cached_tokens"], total)
        self.assertEqual(sum(role["cached_tokens"] for role in summary["tokens_by_role"].values()), total)
        self.assertEqual(sum(row["cached_tokens"] for row in summary["files"]), total)

    def test_cached_tokens_change_neither_cost_nor_totals(self) -> None:
        cached_ledger, cached, _ = self._run({"cached_tokens": 6000})
        plain_ledger, plain, _ = self._run(None)

        self.assertEqual({row["cached_tokens"] for row in plain_ledger}, {0})
        self.assertEqual([r["cost_usd"] for r in cached_ledger], [r["cost_usd"] for r in plain_ledger])
        self.assertEqual(cached["spend_usd"], plain["spend_usd"])
        self.assertEqual(cached["tokens"]["total_tokens"], plain["tokens"]["total_tokens"])


if __name__ == "__main__":
    unittest.main()
