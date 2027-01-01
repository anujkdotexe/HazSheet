"""The monthly limit holds when two runs go at once, and the data folder can be backed up."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from app.api.backup import back_up
from app.api.lock import DataDirLockError
from app.api.store import AppStore
from sds_core.runtime.models.base import ModelResponse
from sds_core.runtime.spend.budget import (
    BudgetExceededError,
    BudgetModelWrapper,
    RunSpendTracker,
)
from sds_core.runtime.spend.monthly_holds import MonthlyHolds
from sds_core.runtime.spend.monthly_ledger import (
    check_monthly_limit_before_call,
    read_monthly_spend_summary,
    record_hosted_call,
)

PRICED = "gemini-3.8-flash"
MESSAGES = [{"role": "user", "content": "made-up words " * 2000}]
TOKENS_IN, TOKENS_OUT = 7000, 1500


class _Model:
    """A stand-in paid model that waits, then records its call in the monthly ledger."""

    model_name = PRICED

    def __init__(self, ledger_path: Path, started: threading.Event, release: threading.Event) -> None:
        self.ledger_path = ledger_path
        self.started, self.release = started, release
        self.transient_retry_hook = None

    def generate(self, messages: list[dict[str, Any]], **_: Any) -> ModelResponse:
        self.started.set()
        self.release.wait(10)
        record_hosted_call(
            ledger_path=self.ledger_path, model_name=self.model_name, prompt_tokens=TOKENS_IN,
            completion_tokens=TOKENS_OUT, thinking_tokens=0, estimated=False, outcome="ok",
        )
        return ModelResponse(
            text="{}", input_tokens=TOKENS_IN, output_tokens=TOKENS_OUT, elapsed_seconds=0.0,
            model_name=self.model_name,
        )


class TwoRunsMonthlyLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.ledger = Path(tmp) / "monthly_spend.jsonl"
        probe = RunSpendTracker(run_dir=None, model_name=PRICED)
        self.estimate = probe.estimate_call(MESSAGES)[2]
        self.limit = self.estimate * 1.5  # room for one call in flight, not two

    def _run(self, model: _Model) -> BudgetModelWrapper:
        tracker = RunSpendTracker(run_dir=None, model_name=PRICED)
        tracker.monthly_holds = MonthlyHolds(self.ledger, self.limit)

        def _check(msgs: list[dict[str, Any]], max_tokens: int | None, in_flight_usd: float = 0.0) -> None:
            check_monthly_limit_before_call(
                ledger_path=self.ledger, model_name=PRICED, messages=msgs, max_tokens=max_tokens,
                limit_usd=self.limit, in_flight_usd=in_flight_usd,
            )

        return BudgetModelWrapper(model, tracker, monthly_check=_check, monthly_limited=True)

    def test_a_second_run_cannot_spend_what_the_first_is_spending(self) -> None:
        started, release = threading.Event(), threading.Event()
        first = self._run(_Model(self.ledger, started, release))
        second_model = _Model(self.ledger, threading.Event(), release)
        second = self._run(second_model)
        worker = threading.Thread(target=first.generate, args=(MESSAGES,))
        worker.start()
        self.assertTrue(started.wait(5))

        with self.assertRaises(BudgetExceededError):
            second.generate(MESSAGES)

        release.set()
        worker.join(10)
        self.assertFalse(second_model.started.is_set())
        self.assertLessEqual(read_monthly_spend_summary(self.ledger)["spend_usd"], self.limit)

    def test_the_hold_is_dropped_after_the_call(self) -> None:
        release = threading.Event()
        release.set()
        self._run(_Model(self.ledger, threading.Event(), release)).generate(MESSAGES)

        holds = json.loads(self.ledger.with_name("monthly_spend.jsonl.holds.json").read_text(encoding="utf-8"))
        self.assertEqual(holds, {})

    def test_a_hold_left_by_a_stopped_process_expires(self) -> None:
        holds_path = self.ledger.with_name("monthly_spend.jsonl.holds.json")
        holds_path.write_text(json.dumps({"gone:1": {"usd": 100.0, "at": time.time() - 100_000}}), encoding="utf-8")

        MonthlyHolds(self.ledger, self.limit).take(
            own_usd=self.estimate, held_usd=self.estimate, in_flight_usd=0.0
        )

        self.assertNotIn("gone:1", holds_path.read_text(encoding="utf-8"))


class BackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.data = self.root / "data" / "app"
        with AppStore(self.data / "app.sqlite") as store:
            store.set_password("alice", "AlicePass123!")
        (self.data / "runs" / "r1").mkdir(parents=True)
        (self.data / "runs" / "r1" / "records.json").write_text("[]", encoding="utf-8")
        self.ledger = self.root / "data" / "monthly_spend.jsonl"
        self.ledger.write_text("{}\n", encoding="utf-8")

    def test_the_copy_opens_and_holds_the_same_data(self) -> None:
        target = back_up(self.data, self.root / "backups", ledger_path=self.ledger)

        with AppStore(target / "app" / "app.sqlite") as copy:
            self.assertIsNotNone(copy.get_account("alice"))
        self.assertEqual((target / "app" / "runs" / "r1" / "records.json").read_text(encoding="utf-8"), "[]")
        self.assertEqual((target / "monthly_spend.jsonl").read_text(encoding="utf-8"), "{}\n")
        self.assertIn("Copied item 1/", (target / "backup.log").read_text(encoding="utf-8"))

    def test_refused_inside_the_data_folder_or_with_nothing_to_copy(self) -> None:
        with self.assertRaises(ValueError):
            back_up(self.data, self.data / "backups", ledger_path=self.ledger)
        with self.assertRaises(ValueError):
            back_up(self.root / "empty", self.root / "backups", ledger_path=self.ledger)
        self.assertFalse((self.root / "backups").exists())

    def test_refused_while_another_process_owns_the_data_folder(self) -> None:
        hold_lock = (
            "import sys; from pathlib import Path; from app.api.lock import DataDirLock; "
            "lock = DataDirLock(Path(sys.argv[1])); lock.acquire(); print('held', flush=True); sys.stdin.read()"
        )
        holder = subprocess.Popen(
            [sys.executable, "-B", "-c", hold_lock, str(self.data)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            cwd=Path(__file__).resolve().parents[1],
        )
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            with self.assertRaises(DataDirLockError):
                back_up(self.data, self.root / "backups", ledger_path=self.ledger)
        finally:
            holder.communicate(timeout=30)


if __name__ == "__main__":
    unittest.main()
