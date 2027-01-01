# agent_core

A small ReAct agent: at each step the model gives a reason and one action, sees the result and chooses again. It needs only Python's standard library and knows no domain.

## Use it in another project

1. Copy the `agent_core` folder, or install it on its own: `pip install ./agent_core`. It pulls in nothing else.
2. Write a folder with `domain.py`, holding `build(source, tag, model)` that returns an `Agent` and the task text. See `examples/invoice`.
3. Set `AGENT_BASE_URL`, `AGENT_API_KEY` and `AGENT_MODEL` for any OpenAI-compatible service.
4. Run `python -m agent_core path/to/domain input_file`.

## What a domain gives

Instructions, tools (name to function returning an `Observation`), the form of each action, the tools allowed, the final tool, a check that the final action is well formed, and limits.

## What the core does

The loop, tool permission, step and token limits, dropping old results to fit the context (`context.py`; `AgentLimits.stable_prefix` and `context_trim_to_tokens` keep the start of each request the same for providers that price repeated input lower), saved sessions (`journal.py`, only when the calling program passes a journal; the command line passes none), the trace, and marking outside text as data.

Not in the core yet: the API, the A2A interface, spending limits and evals. Those are still part of the SDS app.
