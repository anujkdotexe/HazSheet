"""The A2A methods (SendMessage, GetTask, ListTasks, CancelTask) behind the JSON-RPC endpoint."""

from __future__ import annotations

import hashlib
import re
import shutil
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..memory import lesson_store_in
from ..runtime.heldout import HeldOutReserveError, check_reserve_paths
from ..runtime.model import ModelClient
from ..runtime.run.context import default_run_reuse_keys
from ..runtime.runner import new_run_id
from ..runtime.spend.budget import (
    BudgetExceededError,
    load_model_pricing_rates,
)
from ..runtime.spend.monthly_ledger import (
    MonthlyLedgerError,
    check_monthly_limit_before_call,
    resolve_effective_monthly_limit_usd,
)
from ..runtime.store.app_store import RunConflictError
from .rpc_errors import (
    ERR_EXTENDED_CARD_NOT_CONFIGURED,
    ERR_INVALID_PARAMS,
    ERR_METHOD_NOT_FOUND,
    ERR_PUSH_NOT_SUPPORTED,
    ERR_TASK_NOT_CANCELABLE,
    ERR_TASK_NOT_FOUND,
    ERR_UNSUPPORTED_OPERATION,
    A2ARpcError,
)
from .send_params import parse_send_message_request
from .task_worker import TaskJob, execute_task
from .tasks import (
    TERMINAL_STATES,
    build_task_dict,
    cancel_orphaned_task,
    list_persisted_tasks,
    load_persisted_task,
    task_dict_from_record,
)

if TYPE_CHECKING:
    from .app import A2AServer

_UNSUPPORTED_STREAMING_METHODS = frozenset({"SendStreamingMessage", "SubscribeToTask"})
_PUSH_CONFIG_METHODS = frozenset({
    "CreateTaskPushNotificationConfig",
    "GetTaskPushNotificationConfig",
    "ListTaskPushNotificationConfigs",
    "DeleteTaskPushNotificationConfig",
})
_EXTENDED_CARD_METHODS = frozenset({"GetExtendedAgentCard"})
_CANCEL_WAIT_SECONDS = 10.0
_SAFE_TASK_ID_RE = re.compile(r"^task_[0-9a-f]{12,64}$")


def _snapshot_files_for_app_run(resolved_paths: list[Path], run_dir: Path) -> tuple[list[Path], list[dict[str, Any]]]:
    """Copy resolved PDFs into run_dir/inputs and return (copied_paths, run_files metadata)."""
    inputs_dir = run_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    copied_paths: list[Path] = []
    file_records: list[dict[str, Any]] = []
    for idx, src in enumerate(resolved_paths, 1):
        dst = inputs_dir / src.name
        number = 2
        while dst.exists():
            dst = inputs_dir / f"{src.stem}_{number}{src.suffix}"
            number += 1
        shutil.copy2(src, dst)
        sha256 = hashlib.sha256(dst.read_bytes()).hexdigest()
        copied_paths.append(dst)
        file_records.append(
            {
                "file_id": f"a2a_{idx}_{uuid.uuid4().hex[:8]}",
                "name": dst.name,
                "rel_input_path": f"inputs/{dst.name}",
                "sha256": sha256,
            }
        )
    return copied_paths, file_records


A2A_NEEDS_CAP = "No spending cap: send data.budget_usd, or save a default run limit in Settings."


def _validate_model_and_caps(
    model: ModelClient,
    *,
    confirm: bool,
    budget_usd: float | None,
    monthly_limit_usd: float | None = None,
) -> None:
    """Enforce hosted-model confirmation, monthly spend limit, and budget pricing rules."""
    hosted = bool(getattr(model, "is_hosted", False))
    if hosted and budget_usd is None:  # no A2A caller may run without a cap
        raise A2ARpcError(ERR_INVALID_PARAMS, A2A_NEEDS_CAP)
    if hosted and not confirm:
        raise A2ARpcError(
            ERR_INVALID_PARAMS,
            "Explicit confirmation (confirm=true) is required before sending files to a hosted model.",
        )
    try:
        monthly_limit, _, _ = resolve_effective_monthly_limit_usd(monthly_limit_usd)
        if monthly_limit is not None:
            check_monthly_limit_before_call(
                ledger_path=getattr(model, "ledger_path", None),
                model_name=model.model_name,
                limit_usd=monthly_limit,
            )
    except (BudgetExceededError, MonthlyLedgerError, ValueError) as exc:
        raise A2ARpcError(ERR_INVALID_PARAMS, str(exc)) from exc
    if budget_usd is not None and load_model_pricing_rates(model.model_name) is None:
        raise A2ARpcError(
            ERR_INVALID_PARAMS,
            f"Model {model.model_name!r} has no listed price in reference/pricing.json; cannot enforce budget.",
        )


def _require_task_id(params: Any, method: str) -> str:
    """Return the stripped string params.id of GetTask or CancelTask; refuse invalid or malformed ids."""
    if not isinstance(params, dict) or not isinstance(params.get("id"), str) or not params["id"].strip():
        raise A2ARpcError(ERR_INVALID_PARAMS, f"{method} requires string params.id")
    tid = params["id"].strip()
    if not _SAFE_TASK_ID_RE.fullmatch(tid):
        raise A2ARpcError(ERR_INVALID_PARAMS, f"{method} requires a valid task id")
    return tid


class RpcService:
    """Handles the A2A methods for one server (reads its settings and registry at call time)."""

    def __init__(self, server: A2AServer) -> None:
        self._server = server

    def dispatch(self, method: str, params: Any, req_id: Any) -> dict[str, Any]:
        """Run one A2A 1.0.0 JSON-RPC method; unsupported and unknown methods raise the matching A2A error."""
        if method == "SendMessage":
            return self.send_message(params, req_id)
        if method == "GetTask":
            return self.get_task(params)
        if method == "ListTasks":
            return self.list_tasks(params)
        if method == "CancelTask":
            return self.cancel_task(params)
        if method in _UNSUPPORTED_STREAMING_METHODS:
            raise A2ARpcError(ERR_UNSUPPORTED_OPERATION, f"Method {method!r} is not supported (streaming=false)")
        if method in _PUSH_CONFIG_METHODS:
            raise A2ARpcError(ERR_PUSH_NOT_SUPPORTED, f"Method {method!r} is not supported (pushNotifications=false)")
        if method in _EXTENDED_CARD_METHODS:
            raise A2ARpcError(ERR_EXTENDED_CARD_NOT_CONFIGURED, "Extended agent card is not configured")
        raise A2ARpcError(ERR_METHOD_NOT_FOUND, f"Method not found: {method!r}")

    def send_message(self, params: Any, req_id: Any) -> dict[str, Any]:
        """Validate the request, start the pipeline in a background thread and return the new Task."""
        server = self._server
        resolved_paths, req_ctx_id, user_msg, budget_usd, confirm = (
            parse_send_message_request(
                params,
                input_dir=server.input_dir,
                max_files=server.max_files_per_request,
            )
        )
        resolved_paths = list(dict.fromkeys(resolved_paths))  # a name listed twice is paid for once
        app_prefs = server.app_store.get_app_preferences() if server.app_store is not None else {}
        if budget_usd is None:
            budget_usd = app_prefs.get("default_run_budget_usd")
        monthly_limit_usd = app_prefs.get("monthly_limit_usd")

        try:
            model = server.model_factory()
        except (RuntimeError, ValueError, OSError, TypeError) as exc:
            raise A2ARpcError(ERR_INVALID_PARAMS, f"Model configuration error: {exc}") from exc
        if model is None:
            raise A2ARpcError(ERR_INVALID_PARAMS, "No model configured.")
        _validate_model_and_caps(
            model,
            confirm=confirm,
            budget_usd=budget_usd,
            monthly_limit_usd=monthly_limit_usd,
        )

        try:  # no override over A2A: the caller is an agent, not the owner
            check_reserve_paths(resolved_paths, hosted=bool(getattr(model, "is_hosted", False)))
        except HeldOutReserveError as exc:
            raise A2ARpcError(ERR_INVALID_PARAMS, str(exc)) from exc

        task_id = f"task_{uuid.uuid4().hex[:12]}"
        context_id = req_ctx_id or f"ctx_{uuid.uuid4().hex[:12]}"
        run_id = new_run_id()
        run_dir = server.runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        app_run: dict[str, Any] | None = None
        run_paths = resolved_paths
        if server.app_store is not None and model is not None:
            try:
                copied_paths, file_records = _snapshot_files_for_app_run(resolved_paths, run_dir)
                batch = server.app_store.create_batch(server.owner_user_id)
                context_size = getattr(model, "context_size", None)
                prompt_version, _ = default_run_reuse_keys()
                app_run = server.app_store.try_create_run(
                    run_id=run_id,
                    user_id=server.owner_user_id,
                    batch_id=batch["batch_id"],
                    model_name=model.model_name,
                    prompt_version=prompt_version,
                    context_size=int(context_size) if context_size is not None else None,
                    has_list=False,
                    budget_usd=budget_usd,
                    files=file_records,
                )
                run_paths = copied_paths
            except RunConflictError as exc:
                shutil.rmtree(run_dir, ignore_errors=True)
                raise A2ARpcError(ERR_INVALID_PARAMS, str(exc)) from exc
            except BaseException:
                shutil.rmtree(run_dir, ignore_errors=True)
                raise

        now = datetime.now(UTC).isoformat()
        done_ev = threading.Event()
        task_record = _new_task_record(task_id, context_id, run_id, run_dir, now, user_msg)
        server.registry.register(task_record, done_ev)

        job = TaskJob(
            task_id,
            run_id,
            run_dir,
            run_paths,
            req_id,
            budget_usd=budget_usd,
            monthly_limit_usd=monthly_limit_usd,
            app_store=server.app_store,
            app_run=app_run,
            lesson_store=lesson_store_in(server.data_dir),
        )
        worker_model_factory = (lambda: model) if model is not None else server.model_factory
        th = threading.Thread(
            target=execute_task,
            args=(job, worker_model_factory, server.registry, task_record, done_ev),
            daemon=True,
        )
        server.registry.register_thread(task_id, th)
        th.start()
        return {
            "task": build_task_dict(
                task_id=task_id,
                context_id=context_id,
                state="TASK_STATE_WORKING",
                timestamp=now,
                history=[user_msg],
                run_id=run_id,
            )
        }

    def get_task(self, params: Any) -> dict[str, Any]:
        """Return a task from memory, else from the saved sessions of the run folders."""
        task_id = _require_task_id(params, "GetTask")
        registry = self._server.registry
        with registry.lock:
            rec = registry.tasks.get(task_id)
            if rec is not None:
                return task_dict_from_record(task_id, rec)
        persisted = load_persisted_task(self._server.runs_dir, task_id)
        if persisted is not None:
            return persisted
        raise A2ARpcError(ERR_TASK_NOT_FOUND, f"Task not found: {task_id!r}")

    def list_tasks(self, params: Any) -> dict[str, Any]:
        """List saved and in-memory tasks (memory wins), filtered by contextId and status, cut to pageSize."""
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise A2ARpcError(ERR_INVALID_PARAMS, "ListTasks params must be an object")
        filter_ctx = params.get("contextId")
        filter_status = params.get("status")
        raw_size = params.get("pageSize")
        try:
            page_size = int(raw_size or 50)
        except (TypeError, ValueError) as exc:
            raise A2ARpcError(ERR_INVALID_PARAMS, "ListTasks params.pageSize must be a whole number") from exc

        merged: dict[str, dict[str, Any]] = {}
        for item in list_persisted_tasks(self._server.runs_dir):
            merged[item["id"]] = item
        registry = self._server.registry
        with registry.lock:
            for tid, rec in registry.tasks.items():
                merged[tid] = task_dict_from_record(tid, rec)

        tasks_list = list(merged.values())
        if isinstance(filter_ctx, str) and filter_ctx:
            tasks_list = [t for t in tasks_list if t.get("contextId") == filter_ctx]
        if isinstance(filter_status, str) and filter_status:
            tasks_list = [t for t in tasks_list if (t.get("status") or {}).get("state") == filter_status]
        return {
            "tasks": tasks_list[: max(1, page_size)],
            "nextPageToken": "",
            "pageSize": page_size,
            "totalSize": len(tasks_list),
        }

    def cancel_task(self, params: Any) -> dict[str, Any]:
        """Stop a running task through its STOP file and return it once the run ended (or 10 s passed)."""
        task_id = _require_task_id(params, "CancelTask")
        registry = self._server.registry
        with registry.lock:
            rec = registry.tasks.get(task_id)
            done_ev = registry.done_events.get(task_id)
        if rec is None:
            return self._cancel_persisted(task_id)
        if rec["state"] in TERMINAL_STATES:
            raise A2ARpcError(
                ERR_TASK_NOT_CANCELABLE,
                f"Task {task_id!r} is already in terminal state {rec['state']}",
            )
        (rec["run_dir"] / "STOP").write_text("a2a_cancel\n", encoding="utf-8")
        if done_ev is not None:
            done_ev.wait(timeout=_CANCEL_WAIT_SECONDS)
        with registry.lock:
            return task_dict_from_record(task_id, rec)

    def _cancel_persisted(self, task_id: str) -> dict[str, Any]:
        """CancelTask for a task this process does not hold: unknown or finished tasks are refused."""
        persisted = load_persisted_task(self._server.runs_dir, task_id)
        if persisted is None:
            raise A2ARpcError(ERR_TASK_NOT_FOUND, f"Task not found: {task_id!r}")
        state = (persisted.get("status") or {}).get("state")
        if state in TERMINAL_STATES:
            raise A2ARpcError(ERR_TASK_NOT_CANCELABLE, f"Task {task_id!r} is already in terminal state {state}")
        return cancel_orphaned_task(self._server.runs_dir, task_id) or persisted


def _new_task_record(
    task_id: str, context_id: str, run_id: str, run_dir: Path, now: str, user_msg: dict[str, Any]
) -> dict[str, Any]:
    """The in-memory record of a task that was just accepted."""
    return {
        "task_id": task_id,
        "context_id": context_id,
        "run_id": run_id,
        "run_dir": run_dir,
        "state": "TASK_STATE_WORKING",
        "timestamp": now,
        "history": [user_msg],
        "summary": None,
    }
