"""Parallel file processing : the same output as one file at a time, the limits hold, stop works.

Made-up PDFs and a stand-in model that answers from the text it is sent, so the order of calls does not matter.
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sds_core.runtime.model import HostedOpenAIModel
from sds_core.runtime.models.base import ModelResponse
from sds_core.runtime.models.hosted_http import HostedWaitTooLongError
from sds_core.runtime.run.parallel import parallel_files_for
from sds_core.runtime.runner import run_extraction
from sds_core.runtime.spend.budget import read_run_spend
from sds_core.runtime.spend.monthly_ledger import (
    read_monthly_spend_summary,
    record_hosted_call,
)
from tests.agent_replies import AgentModel, submit_reply
from tests.test_possible_repeats import _make_16_section_sds, _make_pdf, _ready_reply

TODAY = date(2026, 12, 13)
PRICED = "gemini-3.8-flash"
NAMES = ["Amber", "Birch", "Cedar", "Dahlia", "Elder", "Fennel", "Ginger", "Hazel"]


_READ_FIRST_PAGE = json.dumps({"tool": "get_pages", "reason": "start", "pages": [1]})


class _Model:
    """Answers each file from its product name; can be slow, fail, or act on a chosen product."""

    context_size = None
    reserved_reply_tokens = 1024

    def __init__(self, *, delay: float = 0.05, on_product: dict[str, Any] | None = None, **attrs: Any) -> None:
        self.model_name = "fake-model"
        self.delay = delay
        self.on_product = on_product or {}
        self.products: list[str] = []
        self.most_at_once = 0
        self._now = 0
        self._lock = threading.Lock()
        for name, value in attrs.items():
            setattr(self, name, value)

    def check_ready(self, **_: Any) -> None:
        return

    def generate(self, messages: list[dict[str, str]], response_schema: Any = None, **_: Any) -> ModelResponse:
        found = re.search(r"Product name: (\w+ Cleaner)", json.dumps(messages))
        if found is None:  # the agent has read no page yet
            return ModelResponse(text=_READ_FIRST_PAGE, input_tokens=0, output_tokens=0, model_name=self.model_name)
        product = found.group(1)
        with self._lock:
            self.products.append(product)
            self._now += 1
            self.most_at_once = max(self.most_at_once, self._now)
        try:
            time.sleep(self.delay)
            act = self.on_product.get(product)
            if isinstance(act, BaseException):
                raise act
            if act is not None:
                act()
            if getattr(self, "ledger_path", None) is not None:
                record_hosted_call(
                    ledger_path=self.ledger_path, model_name=self.model_name, prompt_tokens=20_000,
                    completion_tokens=500, thinking_tokens=0, estimated=False, outcome="ok",
                )
            return ModelResponse(
                text=submit_reply(_ready_reply(product)), input_tokens=20_000, output_tokens=500,
                elapsed_seconds=self.delay, model_name=self.model_name,
            )
        finally:
            with self._lock:
                self._now -= 1


class ParallelRunTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _pdf(self, name: str, **kw: Any) -> Path:
        word = name.title()
        return _make_pdf(
            self.root / f"{name}.pdf",
            _make_16_section_sds(product=f"{word} Cleaner", code=f"{word[:3]}-1", sds_no=f"{word[:3]}-77", **kw),
        )

    def _files(self) -> list[Path]:
        """Six different files, then an exact copy, a near copy and a possible repeat of the first."""
        paths = [self._pdf(n.lower()) for n in NAMES[:6]]
        exact = self.root / "exact.pdf"
        exact.write_bytes(paths[0].read_bytes())
        near = _make_pdf(
            self.root / "near.pdf",
            _make_16_section_sds(product="Amber Cleaner", code="Amb-1", sds_no="Amb-77"),
            title="other bytes",
        )
        possible = _make_pdf(
            self.root / "possible.pdf",
            _make_16_section_sds(product="Amber Cleaner", code="Amb-1", sds_no="Amb-77", flash_point="94 C"),
        )
        return [*paths, exact, near, possible]

    def _run(self, paths: list[Path], model: Any, name: str, workers: int, **kw: Any) -> list[dict[str, Any]]:
        return run_extraction(
            paths, model, run_dir=self.root / name, run_id="r1", today=TODAY,
            parallel_files=workers, **kw,
        )

    def _summary(self, name: str) -> dict[str, Any]:
        return json.loads((self.root / name / "run_summary.json").read_text(encoding="utf-8"))

    def test_four_workers_give_the_same_output_as_one(self) -> None:
        paths = self._files()
        done: dict[int, list[tuple[int, str]]] = {1: [], 4: []}
        out, models = {}, {}
        for workers in (1, 4):
            # The first file is the slowest, so later ones finish before it.
            models[workers] = _Model(on_product={"Amber Cleaner": lambda: time.sleep(0.3)})
            out[workers] = self._run(
                paths, models[workers], f"w{workers}", workers,
                on_file_done=lambda pos, total, name, st, sec, w=workers: done[w].append((pos, st)),
            )
        self.assertEqual(out[4], out[1])
        self.assertEqual(done[4], done[1])
        self.assertEqual(sorted(models[4].products), sorted(models[1].products))
        self.assertEqual((models[1].most_at_once, models[4].most_at_once > 1), (1, True))
        one, four = self._summary("w1"), self._summary("w4")
        for key in ("files", "counts_per_status", "tokens", "repeat_copy_count", "spend_usd"):
            self.assertEqual(four[key], one[key], key)
        self.assertEqual(four["timing"]["parallel_files"], 4)
        self.assertGreater(four["timing"]["file_seconds_total"], 0)

    def test_the_run_cap_counts_calls_in_flight(self) -> None:
        paths = [self._pdf(n.lower()) for n in NAMES]
        free = _Model(model_name=PRICED)
        self._run(paths, free, "free", 1)
        total = read_run_spend(self.root / "free", model_name=PRICED)[0]
        cap = total * 0.55
        out, spent, calls = {}, {}, {}
        for workers in (1, 4):
            model = _Model(model_name=PRICED)
            out[workers] = self._run(paths, model, f"w{workers}", workers, budget_usd=cap)
            spent[workers] = read_run_spend(self.root / f"w{workers}", model_name=PRICED)[0]
            calls[workers] = len(model.products)
        self.assertLessEqual(spent[4], cap)
        self.assertEqual(calls[4], calls[1])
        self.assertEqual([r["status"] for r in out[4]], [r["status"] for r in out[1]])  # the same files are left
        statuses = [r["status"] for r in out[4]]
        self.assertEqual(len(statuses), len(paths))
        self.assertIn("Not Done", statuses)
        self.assertTrue(self._summary("w4")["budget_stopped"])

    def test_the_monthly_limit_counts_calls_in_flight(self) -> None:
        paths = [self._pdf(n.lower()) for n in NAMES]
        ledger = self.root / "ledger.jsonl"
        model = _Model(model_name=PRICED, ledger_path=ledger, is_hosted=True, delay=0.2)
        record_hosted_call(
            ledger_path=ledger, model_name=PRICED, prompt_tokens=20_000, completion_tokens=1500,
            thinking_tokens=0, estimated=False, outcome="ok",
        )
        first = read_monthly_spend_summary(ledger)["spend_usd"]
        limit = first * 4.5
        out = self._run(paths, model, "monthly", 4, monthly_limit_usd=limit)
        self.assertLessEqual(read_monthly_spend_summary(ledger)["spend_usd"], limit)
        self.assertIn("Not Done", [r["status"] for r in out])

    def test_stop_mid_run_then_resume(self) -> None:
        paths = [self._pdf(n.lower()) for n in NAMES]
        stop = self.root / "stop" / "STOP"
        model = _Model(on_product={"Birch Cleaner": lambda: stop.write_text("stop")}, delay=0.1)
        first = self._run(paths, model, "stop", 3)
        self.assertEqual([r["file_name"] for r in first], [p.name for p in paths])
        statuses = [r["status"] for r in first]
        self.assertEqual(statuses[-1], "Not Done")
        self.assertEqual(statuses[:2], ["Ready", "Ready"])
        self.assertLess(len(model.products), len(paths))
        self.assertTrue(self._summary("stop")["user_stopped"])
        stop.unlink()
        again = _Model()
        second = self._run(paths, again, "stop", 3)
        self.assertEqual({r["status"] for r in second}, {"Ready"})
        self.assertEqual(len(again.products), statuses.count("Not Done"))

    def test_one_failing_file_does_not_affect_the_others(self) -> None:
        paths = [self._pdf(n.lower()) for n in NAMES[:5]]
        out = {
            w: self._run(paths, _Model(on_product={"Cedar Cleaner": RuntimeError("boom")}), f"w{w}", w)
            for w in (1, 3)
        }
        self.assertEqual(out[3], out[1])
        self.assertEqual([r["status"] for r in out[3]], ["Ready", "Ready", "Failed", "Ready", "Ready"])

    def test_repeated_failures_stop_the_run(self) -> None:
        paths = [self._pdf(n.lower()) for n in NAMES]
        model = _Model(on_product={f"{n} Cleaner": RuntimeError("boom") for n in NAMES})
        out = self._run(paths, model, "early", 2)
        self.assertEqual([r["status"] for r in out], ["Failed"] * len(paths))
        self.assertTrue(self._summary("early")["stopped_early"])
        self.assertLess(len(model.products), len(paths))  # files after the stop are not sent

    def test_a_rate_limit_stop_leaves_the_rest_not_done(self) -> None:
        paths = [self._pdf(n.lower()) for n in NAMES]
        limit = HostedWaitTooLongError(status_code=429, limit_type="TPD", wait_seconds=999, max_wait_seconds=60)
        model = _Model(on_product={"Birch Cleaner": limit})
        out = self._run(paths, model, "rate", 2)
        self.assertEqual([r["file_name"] for r in out], [p.name for p in paths])
        self.assertEqual(out[1]["status"], "Not Done")
        self.assertEqual(out[-1]["status"], "Not Done")
        self.assertLess(len(model.products), len(paths))
        hashes = [r.get("file_hash") for r in out]
        self.assertEqual(len(set(hashes)), len(paths))  # no row carries another file's hash

    def test_worker_count_comes_from_the_setting_for_a_hosted_model_only(self) -> None:
        self.assertEqual(parallel_files_for(AgentModel([]), None), 1)
        hosted = type("Hosted", (), {"is_hosted": True})()
        self.assertEqual(parallel_files_for(hosted, None), 3)
        self.assertEqual(parallel_files_for(hosted, 1), 1)
        self.assertEqual(parallel_files_for(hosted, 99), 8)

    def test_one_call_told_to_wait_holds_the_others_back(self) -> None:
        model = HostedOpenAIModel.__new__(HostedOpenAIModel)
        waited: list[float] = []
        with patch.object(HostedOpenAIModel, "_wait", lambda self, seconds: waited.append(seconds)):
            model._cooldown = (time.monotonic() + 30, threading.get_ident())
            model._hold_for_rate_limit()  # the thread that was told has already waited
            self.assertEqual(waited, [])
            model._cooldown = (time.monotonic() + 30, -1)
            model._hold_for_rate_limit()
        self.assertTrue(29 < waited[0] <= 30)


if __name__ == "__main__":
    unittest.main()
