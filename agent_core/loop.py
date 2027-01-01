"""The ReAct loop the agent runs.

At each step the agent gives its reason and one action, sees the result and chooses again. Code adds no stages: it
checks permission, runs the tool, keeps the limits and writes the trace. The agent keeps its own notes, which stay in front of
it when old results are dropped to fit its context. Replies saved by an earlier attempt are not asked for again.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from .context import Turn, build_context
from .journal import Journal, request_key
from .limits import AgentLimits
from .model import (
    InvalidReplyError,
    ModelClient,
    ModelResponse,
    ModelTimeoutError,
    Transport,
)
from .tokens import estimate_prompt_tokens

_MAX_NOTES = 2000


@dataclass
class Session:
    """What the work on one file has: the model, the trace, the hooks and the call numbering."""

    model: ModelClient
    run_id: str
    file_id: str
    events: list[dict[str, Any]]
    trace: Any = None  # anything with log_decision and log_limit
    transport: Transport = field(default_factory=Transport)
    on_call_start: Callable[..., None] | None = None
    on_call_end: Callable[..., None] | None = None
    on_rate_limit_wait: Callable[[int, float, int, int], None] | None = None
    stop_requested: Callable[[], bool] | None = None
    journal: Journal | None = None
    calls: int = 0
    reused: int = 0
    timeout_retried: bool = False


@dataclass(frozen=True)
class Observation:
    """What an action returned: text or parts for the agent, and a summary without file text for the trace."""

    content: str | list[dict[str, Any]]
    summary: str


@dataclass(frozen=True)
class Agent:
    """The agent: who it is, what it may call, how it ends and its limits. A name in ``allowed`` is permitted."""

    name: str
    instructions: str
    action_schema: dict[str, Any]
    tools: dict[str, Callable[[dict[str, Any]], Observation]]
    final_tool: str
    accept: Callable[[dict[str, Any]], str | None]  # None, or why the final action is not well formed
    limits: AgentLimits
    allowed: tuple[str, ...]
    fence: Callable[[str], str] = str  # marks text that may come from the file as data
    plain_args: tuple[str, ...] = ()  # arguments whose values hold no outside text and may be traced
    also_final: tuple[str, ...] = ()  # other actions that end the task, checked by the same ``accept``


@dataclass
class Outcome:
    """How an agent's loop ended."""

    status: str  # "done", "limit" or "stopped"
    reason: str
    final: dict[str, Any] | None = None
    steps: int = 0
    tool_calls: dict[str, int] = field(default_factory=dict)


def _call_model(
    session: Session, agent: Agent, step: int, messages: list[dict[str, Any]], overrides: dict[str, Any]
) -> ModelResponse:
    """One model call. The transport may send a timed-out call once more."""
    model = session.model
    timeout: float | None = None
    wait = session.on_rate_limit_wait
    journal = session.journal
    key = ""
    if journal is not None:
        key = request_key(
            model.model_name, getattr(model, "profile", None), agent.name, agent.action_schema, messages
        )
        saved = journal.next(key)
        if saved is not None:  # paid for by an earlier attempt: no call, no event, no call file
            session.calls += 1
            session.reused += 1
            return saved
    while True:
        session.calls += 1
        number = session.calls
        if session.on_call_start is not None:
            session.on_call_start(number, messages, agent.action_schema)
        event = {"step": f"{agent.name}_step_{step}", "model": model.model_name, "input_tokens": 0,
                 "output_tokens": 0, "elapsed_seconds": 0.0}

        def _record(body: str | None, error: str | None, number: int = number, event: dict[str, Any] = event) -> None:
            event["error"] = error
            session.events.append(event)
            if session.on_call_end is not None:
                session.on_call_end(number, messages, body, error, event)

        try:
            response = session.transport.generate(
                model, messages, agent.action_schema, overrides=overrides,
                on_wait=None if wait is None else partial(wait, number), timeout=timeout,
            )
        except ModelTimeoutError as exc:
            event["outcome"] = f"timeout_{exc.limit_kind}"
            _record(exc.partial_text, str(exc))
            timeout = None if session.timeout_retried else session.transport.retry_timeout(model, messages, exc)
            if timeout is None:
                raise
            session.timeout_retried = True
            continue
        except InvalidReplyError as exc:
            event["outcome"] = "invalid_reply"
            _record(exc.response_body or exc.failed_text, str(exc))
            response = ModelResponse(text=exc.failed_text or "", model_name=model.model_name)
            if journal is not None:
                journal.add(key, response)
            return response
        except Exception as exc:  # the caller decides what each client error means for the file
            event["outcome"] = "model_error"
            _record(getattr(exc, "response_body", None), str(exc))
            raise
        thinking = int(response.thinking_tokens or 0)
        event.update(
            model=response.model_name, input_tokens=response.input_tokens, output_tokens=response.output_tokens,
            thinking_tokens=thinking,
            cached_tokens=response.cached_tokens,
            total_tokens=response.total_tokens or response.input_tokens + response.output_tokens + thinking,
            elapsed_seconds=response.elapsed_seconds,
            outcome="truncated_reply" if response.truncated else "valid_json",
        )
        if journal is not None:  # saved first: the reply is paid for whatever happens next
            journal.add(key, response)
        _record(response.text, "Model reply truncated" if response.truncated else None)
        return response


def _parse_action(text: str) -> dict[str, Any]:
    action = json.loads(text)
    if not isinstance(action, dict) or not isinstance(action.get("tool"), str):
        raise ValueError("the reply must be a JSON object with a tool")  # noqa: TRY004  # one error type for a bad reply
    return action


def _trace_dropped(
    session: Session, agent: Agent, step: int, history: list[Turn], new: list[int], before: int, after: int
) -> None:
    """Say which results left the context, without any text from them."""
    if session.trace is None:
        return
    what = []
    for number in new:
        turn = history[number - 1]
        args = f" ({turn.args})" if turn.args else ""
        what.append(f"step {number} {turn.tool}{args}")
    session.trace.log_decision(
        run_id=session.run_id, file_id=session.file_id, agent=agent.name, step=step,
        result_summary=f"dropped {'; '.join(what)}; about {before} to {after} tokens",
        reason="context budget exceeded", event_type="context_compacted", outcome="context_compacted",
    )


def _trace(
    session: Session, agent: Agent, step: int, *, tool: str, args: str, result: str, reason: str,
    response: ModelResponse, kind: str = "tool_call", reused: bool = False,
) -> None:
    if session.trace is None:
        return
    if reused:  # nothing was spent on this step now
        response = ModelResponse(text="", model_name=response.model_name)
    session.trace.log_decision(
        run_id=session.run_id, file_id=session.file_id, agent=agent.name, step=step, tool=tool,
        arguments_summary=args, result_summary=result, reason=reason, event_type=kind,
        input_tokens=response.input_tokens, output_tokens=response.output_tokens,
        thinking_tokens=int(response.thinking_tokens or 0), elapsed_seconds=response.elapsed_seconds,
        outcome="refused" if kind == "refusal" else "reused" if reused else "ok",
    )


def _summarise_args(action: dict[str, Any], plain: tuple[str, ...]) -> str:
    """Which arguments were used. Only the values of ``plain`` arguments are written; the others are only named."""
    parts = [f"{key}={action[key]}" for key in plain if action.get(key)]
    parts += [
        f"{key} given" for key, value in action.items() if value and key not in (*plain, "tool", "reason")
    ]
    return ", ".join(parts)


def run_agent(session: Session, agent: Agent, task: str) -> Outcome:
    """Let the agent act until it ends the task or reaches a limit."""
    history: list[Turn] = []
    notes = ""
    gone: set[int] = set()
    left_out = 0
    outcome = Outcome(status="limit", reason="step_limit_reached")
    overrides: dict[str, Any] = {}
    used_tokens = 0
    for step in range(1, agent.limits.max_steps + 1):
        if session.stop_requested is not None and session.stop_requested():
            return Outcome("stopped", "stop_requested", steps=outcome.steps, tool_calls=outcome.tool_calls)
        context = build_context(agent, task, history, agent.limits.max_steps - step + 1, notes, left_out)
        messages, left_out = context.messages, context.left_out
        new = [number for number in context.dropped if number not in gone]
        if new:
            gone.update(new)
            _trace_dropped(session, agent, step, history, new, context.before, estimate_prompt_tokens(messages))
        earlier = session.reused
        response = _call_model(session, agent, step, messages, overrides)
        reused = session.reused > earlier
        overrides = {}
        outcome.steps = step
        used_tokens += response.input_tokens + response.output_tokens
        kind, tool, cut = "tool_call", "<none>", ""
        action, said = {}, response.text or "{}"
        try:
            if response.truncated:
                overrides = session.transport.after_truncation(session.model)
                raise ValueError("the reply was cut off before the end")
            action = _parse_action(response.text)
        except ValueError as exc:  # json.JSONDecodeError is a ValueError
            action, kind = {"tool": tool, "reason": ""}, "refusal"
            seen = Observation(f"That reply could not be used: {exc}. Give one action as JSON.", "invalid reply")
        else:
            tool = action["tool"]
            given = action.pop("notes", None)
            if isinstance(given, str):  # the notes are shown on their own, not again in every past action
                notes = given[:_MAX_NOTES]
                said = json.dumps(action, ensure_ascii=False)
                action["notes"] = given
                if len(given) > _MAX_NOTES:
                    cut = f"\n\nYour notes were cut at {_MAX_NOTES} characters."
            ends = tool == agent.final_tool or tool in agent.also_final
            if tool not in agent.allowed or (tool not in agent.tools and not ends):
                kind = "refusal"
                seen = Observation(f"Tool '{tool}' is not granted to you. Choose another action.", "refused: not granted")
            elif ends:
                problem = agent.accept(action)
                if problem is None:
                    outcome.tool_calls[tool] = outcome.tool_calls.get(tool, 0) + 1
                    _trace(session, agent, step, tool=tool, args=_summarise_args(action, agent.plain_args), result="accepted",
                           reason=str(action.get("reason") or ""), response=response, kind="submit", reused=reused)
                    outcome.status, outcome.reason, outcome.final = "done", tool, action
                    return outcome
                seen = Observation(f"Not accepted: {problem}. Correct it and call {tool} again.", "not well formed")
            else:
                seen = agent.tools[tool](action)
        content = seen.content
        if cut:
            content = [*content, {"type": "text", "text": cut}] if isinstance(content, list) else content + cut
        outcome.tool_calls[tool] = outcome.tool_calls.get(tool, 0) + 1
        args = _summarise_args(action, agent.plain_args)
        _trace(session, agent, step, tool=tool, args=args, result=seen.summary,
               reason=str(action.get("reason") or ""), response=response, kind=kind, reused=reused)
        history.append(Turn(said, content, tool, seen.summary, args))
        if used_tokens > agent.limits.max_tokens:
            outcome.reason = "token_limit_reached"
            break
    if session.trace is not None:
        session.trace.log_limit(
            run_id=session.run_id, file_id=session.file_id, agent=agent.name, step=outcome.steps,
            limit_name=outcome.reason, result_summary=f"stopped after {outcome.steps} steps",
        )
    return outcome
