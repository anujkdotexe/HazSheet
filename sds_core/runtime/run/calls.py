"""Per-file model call hooks: call files, trace rows, progress lines and the 'still waiting' thread."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context import RunContext
from .support import _next_call_artifact_path, _write_call_artifact


@dataclass
class FileEntry:
    """The identity of the one unit (a file or one SDS inside a file) being processed."""

    entry: dict[str, Any]
    listed_num: int
    path: Path
    file_hash: str
    state_key: str
    seg_obj: Any
    seg_idx: int
    seg_total: int
    is_split_unit: bool
    sds_tag: str

    @classmethod
    def from_entry(cls, entry: dict[str, Any]) -> FileEntry:
        """Read the unit's fields from an execution entry."""
        file_hash = str(entry["file_hash"])
        seg_idx = int(entry.get("_sds_index") or 1)
        seg_total = int(entry.get("_sds_total") or 1)
        return cls(
            entry=entry,
            listed_num=int(entry["file_number"]),
            path=Path(entry["path"]),
            file_hash=file_hash,
            state_key=str(entry.get("_state_key") or file_hash),
            seg_obj=entry.get("_seg_obj"),
            seg_idx=seg_idx,
            seg_total=seg_total,
            is_split_unit=bool(entry.get("_is_split")),
            sds_tag=f" | SDS {seg_idx} of {seg_total}" if seg_total > 1 else "",
        )


class CallHooks:
    """Callbacks the extractor calls around each model call for one file."""

    def __init__(self, ctx: RunContext, fe: FileEntry) -> None:
        self.ctx = ctx
        self.fe = fe
        self.sds_pages: str | None = None
        self.wait_stop_event: threading.Event | None = None
        self.wait_thread: threading.Thread | None = None
        self.call_paths: dict[int, Path] = {}
        self.call_schemas: dict[int, dict[str, Any] | None] = {}
        self.tokens_out = 0

    def stop_wait(self) -> None:
        """Stop the 'still waiting' thread if one is running."""
        if self.wait_stop_event is not None:
            self.wait_stop_event.set()
        if self.wait_thread is not None:
            self.wait_thread.join(timeout=1.0)

    def _page_range(self) -> str | None:
        seg_obj = self.fe.seg_obj
        if self.fe.is_split_unit and seg_obj is not None:
            return f"p{seg_obj.page_from}-{seg_obj.page_to}"
        return None

    def on_call_start(self, attempt: int, msgs: list[dict[str, str]], schema: dict[str, Any]) -> None:
        """Write the call file, trace and progress rows for a starting call and start the wait thread."""
        ctx, fe = self.ctx, self.fe
        self.tokens_out = 0
        self.call_schemas[attempt] = schema
        if ctx.calls_dir is not None:
            cpath = _next_call_artifact_path(
                ctx.calls_dir,
                file_index=fe.listed_num,
                file_hash=fe.state_key,
                attempt=attempt,
                page_range=self._page_range(),
            )
            self.call_paths[attempt] = cpath
            _write_call_artifact(
                cpath,
                file_index=fe.listed_num,
                file_hash=fe.state_key,
                attempt=attempt,
                model_name=ctx.model.model_name,
                messages=msgs,
                schema=schema,
                reply_text=None,
                error=None,
                outcome="started",
            )

        ctx.emit(f"file {fe.listed_num}/{ctx.total_listed} | step=model_call_attempt_{attempt} | start")
        if ctx.tracer is not None:
            ctx.tracer.log(
                run_id=ctx.run_id,
                file_hash=fe.state_key,
                sds_pages=self.sds_pages,
                step=f"model_call_attempt_{attempt}_start",
                model=ctx.model.model_name,
                provider_profile=getattr(ctx.model, "profile", None),
                api_key_label=getattr(ctx.model, "api_key_label", None),
                outcome="started",
            )
        stop_evt = threading.Event()
        self.wait_stop_event = stop_evt
        call_t0 = time.perf_counter()
        self.wait_thread = threading.Thread(target=self._wait_loop, args=(attempt, stop_evt, call_t0), daemon=True)
        self.wait_thread.start()

    def _wait_loop(self, attempt: int, stop: threading.Event, t0: float) -> None:
        ctx = self.ctx
        while not stop.wait(ctx.wait_progress_seconds):
            waited = round(time.perf_counter() - t0)
            ctx.emit(
                f"file {self.fe.listed_num}/{ctx.total_listed} | step=model_call_attempt_{attempt} | "
                f"still waiting, {waited} s | tokens_out={self.tokens_out}",
            )

    def on_call_end(
        self,
        attempt: int,
        msgs: list[dict[str, str]],
        reply_text: str | None,
        error: str | None,
        evt: dict[str, Any],
    ) -> None:
        """Stop the wait thread, then write the call file, trace row and progress line for a finished call."""
        ctx, fe = self.ctx, self.fe
        self.stop_wait()
        self.wait_stop_event = None
        self.wait_thread = None

        in_tok = int(evt.get("input_tokens", 0))
        out_tok = int(evt.get("output_tokens", 0))
        think_tok = int(evt.get("thinking_tokens", 0))
        tot_tok = int(evt.get("total_tokens") or (in_tok + out_tok + think_tok))
        ctx.total_in_tokens += in_tok
        ctx.total_out_tokens += out_tok
        _write_call_artifact(
            self.call_paths.get(attempt),
            file_index=fe.listed_num,
            file_hash=fe.state_key,
            attempt=attempt,
            model_name=evt.get("model"),
            messages=msgs,
            schema=self.call_schemas.get(attempt),
            reply_text=reply_text,
            error=error,
            outcome=str(evt.get("outcome", "")),
            input_tokens=in_tok,
            output_tokens=out_tok,
            prompt_tokens=in_tok,
            completion_tokens=out_tok,
            thinking_tokens=think_tok,
            total_tokens=tot_tok,
            elapsed_seconds=float(evt.get("elapsed_seconds", 0.0)),
            prompt_eval_seconds=evt.get("prompt_eval_seconds"),
            eval_seconds=evt.get("eval_seconds"),
        )
        if ctx.tracer is not None:
            gen_settings = evt.get("generation_settings")
            ctx.tracer.log(
                run_id=ctx.run_id,
                file_hash=fe.state_key,
                sds_pages=self.sds_pages,
                step=str(evt["step"]),
                arguments_summary=json.dumps(gen_settings) if gen_settings else None,
                model=ctx.model.model_name if not evt.get("model") else evt.get("model"),
                provider_profile=getattr(ctx.model, "profile", None),
                api_key_label=getattr(ctx.model, "api_key_label", None),
                input_tokens=in_tok,
                output_tokens=out_tok,
                prompt_tokens=in_tok,
                completion_tokens=out_tok,
                thinking_tokens=think_tok,
                cached_tokens=int(evt.get("cached_tokens") or 0),
                total_tokens=tot_tok,
                elapsed_seconds=float(evt.get("elapsed_seconds", 0.0)),
                prompt_eval_seconds=evt.get("prompt_eval_seconds"),
                eval_seconds=evt.get("eval_seconds"),
                outcome=str(evt.get("outcome", "")),
                error=evt.get("error"),
            )
        ctx.emit(
            f"file {fe.listed_num}/{ctx.total_listed} | step={evt['step']} | outcome={evt['outcome']} | "
            f"tokens_in={in_tok} tokens_out={out_tok} | {float(evt.get('elapsed_seconds', 0.0)):.3f}s",
        )

    def on_token(self, count: int) -> None:
        """Remember how many reply tokens have streamed so far (shown in 'still waiting' lines)."""
        self.tokens_out = count

    def on_rate_limit_wait(self, attempt_num: int, wait_s: float, retry_n: int, max_r: int) -> None:
        """Trace and report a wait for a hosted rate limit."""
        ctx, fe = self.ctx, self.fe
        ctx.emit(
            f"file {fe.listed_num}/{ctx.total_listed} | step=rate_limit_wait | waiting {wait_s:.1f}s (retry {retry_n}/{max_r})",
        )
        if ctx.tracer is not None:
            ctx.tracer.log(
                run_id=ctx.run_id,
                file_hash=fe.file_hash,
                sds_pages=self.sds_pages,
                step="rate_limit_wait",
                arguments_summary=json.dumps(
                    {"attempt": attempt_num, "wait_seconds": wait_s, "retry": retry_n, "max_retries": max_r}
                ),
                model=ctx.model.model_name,
                outcome="waiting",
            )
