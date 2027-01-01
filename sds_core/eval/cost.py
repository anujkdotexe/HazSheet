"""Compute token totals and INR/USD cost estimate from a run directory and reference/pricing.json."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from ..reference.base import DEFAULT_REFERENCE_DIR
from ..runtime.models.base import _DEFAULT_ENV_PATH, _read_dotenv_values
from ..runtime.trace import read_trace_events

DEFAULT_PRICING_PATH = DEFAULT_REFERENCE_DIR / "pricing.json"


def load_pricing(pricing_path: str | Path = DEFAULT_PRICING_PATH) -> dict[str, Any]:
    """Load pricing configuration from reference/pricing.json."""
    return json.loads(Path(pricing_path).read_text(encoding="utf-8"))


def estimate_run_cost(
    run_dir: str | Path,
    *,
    pricing_path: str | Path = DEFAULT_PRICING_PATH,
    model_name: str | None = None,
) -> dict[str, Any]:
    """Compute prompt, completion, thinking, total tokens and INR/USD cost for run_dir."""
    run_path = Path(run_dir)
    pricing = load_pricing(pricing_path)
    inr_per_usd = float(pricing.get("inr_per_usd") or 85.0)
    meter_correction = float(pricing.get("meter_correction") or 1.0)
    models_cfg = pricing.get("models") or {}

    summary_path = run_path / "run_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    dotenv_vals = _read_dotenv_values(_DEFAULT_ENV_PATH, ("GEMINI_MODEL_NAME", "HOSTED_MODEL_NAME"))
    resolved_model = (
        model_name
        or str(summary.get("model") or "").strip()
        or os.environ.get("GEMINI_MODEL_NAME", "").strip()
        or os.environ.get("HOSTED_MODEL_NAME", "").strip()
        or dotenv_vals.get("GEMINI_MODEL_NAME", "").strip()
        or dotenv_vals.get("HOSTED_MODEL_NAME", "").strip()
    )
    if not resolved_model:
        raise ValueError(
            "Model name is not set in run_summary.json, environment, or .env; "
            "set GEMINI_MODEL_NAME or HOSTED_MODEL_NAME"
        )
    rates = models_cfg.get(resolved_model)
    price_known = isinstance(rates, dict)
    in_rate = float(rates.get("input_usd_per_1m") or 0.0) if price_known else None
    out_rate = float(rates.get("output_usd_per_1m") or 0.0) if price_known else None

    prompt_tok = 0
    comp_tok = 0
    thinking_tok = 0
    total_tok = 0
    thinking_recorded = False

    calls_usage_path = run_path / "calls_usage.json"
    trace_path = run_path / "trace.jsonl"
    if calls_usage_path.is_file():
        rows = json.loads(calls_usage_path.read_text(encoding="utf-8"))
        for r in rows:
            if r.get("estimated"):
                continue
            prompt_tok += int(r.get("prompt_tokens") or 0)
            comp_tok += int(r.get("completion_tokens") or 0)
            thinking_tok += int(r.get("thinking_or_extra_tokens") or r.get("thinking_tokens") or 0)
            total_tok += int(r.get("total_tokens") or 0)
        thinking_recorded = True
    elif trace_path.is_file():
        events = [
            json.loads(line)
            for line in trace_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        ext = [
            e
            for e in events
            if str(e.get("step", "")).startswith("model_call_")
            and not str(e.get("step", "")).endswith("_start")
        ]
        for ev in ext:
            pt = int(ev.get("input_tokens") or 0)
            ct = int(ev.get("output_tokens") or 0)
            th = int(ev.get("thinking_tokens") or 0)
            tot = int(ev.get("total_tokens") or (pt + ct + th))
            prompt_tok += pt
            comp_tok += ct
            thinking_tok += th
            total_tok += tot
        thinking_recorded = True
    elif (summary.get("tokens") or {}).get("thinking_tokens") is not None:
        tok = summary["tokens"]
        prompt_tok = int(tok.get("prompt_tokens") or tok.get("input_tokens") or 0)
        comp_tok = int(tok.get("completion_tokens") or tok.get("output_tokens") or 0)
        thinking_tok = int(tok.get("thinking_tokens") or 0)
        total_tok = int(tok.get("total_tokens") or (prompt_tok + comp_tok + thinking_tok))
        thinking_recorded = True
    else:
        raw_files = sorted(run_path.glob("raw_usage*.jsonl"))
        if raw_files:
            for rf in raw_files:
                for line in rf.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    u = json.loads(line).get("usage") or {}
                    pt = int(u.get("prompt_tokens") or 0)
                    ct = int(u.get("completion_tokens") or 0)
                    tt = int(u.get("total_tokens") or (pt + ct))
                    prompt_tok += pt
                    comp_tok += ct
                    total_tok += tt
                    thinking_tok += max(0, tt - pt - ct)
            thinking_recorded = True
        else:
            tok = summary.get("tokens") or {}
            prompt_tok = int(tok.get("input_tokens") or 0)
            comp_tok = int(tok.get("output_tokens") or 0)
            if (prompt_tok == 0 and comp_tok == 0) and (run_path / "trace.jsonl").is_file():
                for ev in read_trace_events(run_path / "trace.jsonl"):
                    prompt_tok += int(ev.get("input_tokens") or 0)
                    comp_tok += int(ev.get("output_tokens") or 0)
            total_tok = prompt_tok + comp_tok
            thinking_recorded = False

    billed_out = comp_tok + thinking_tok
    if price_known and in_rate is not None and out_rate is not None:
        usd: float | None = (prompt_tok / 1_000_000.0) * in_rate + (billed_out / 1_000_000.0) * out_rate
        inr: float | None = usd * inr_per_usd
        inr_corrected: float | None = inr * meter_correction
    else:
        usd = None
        inr = None
        inr_corrected = None
    return {
        "run_dir": str(run_path),
        "model": resolved_model,
        "price_known": price_known,
        "prompt_tokens": prompt_tok,
        "completion_tokens": comp_tok,
        "thinking_tokens": thinking_tok,
        "total_tokens": total_tok,
        "thinking_recorded": thinking_recorded,
        "meter_correction": meter_correction,
        "usd": round(usd, 5) if usd is not None else None,
        "inr": round(inr, 2) if inr is not None else None,
        "inr_corrected": round(inr_corrected, 2) if inr_corrected is not None else None,
        "source": pricing.get("source"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print token totals and INR cost estimate for a run.")
    parser.add_argument("run_dir")
    parser.add_argument("--pricing", default=str(DEFAULT_PRICING_PATH))
    args = parser.parse_args(argv)
    res = estimate_run_cost(args.run_dir, pricing_path=args.pricing)
    note = "" if res["thinking_recorded"] else " (thinking not recorded)"
    if res["price_known"] and res["usd"] is not None and res["inr"] is not None and res["inr_corrected"] is not None:
        cost_part = (
            f"cost_usd=${res['usd']:.5f} cost_inr=INR {res['inr']:.2f} "
            f"inr_corrected=INR {res['inr_corrected']:.2f} (x{res['meter_correction']})"
        )
    else:
        cost_part = "cost=unknown (model not in pricing.json; tokens only)"
    print(
        f"run={res['run_dir']} model={res['model']} "
        f"prompt={res['prompt_tokens']} completion={res['completion_tokens']} "
        f"thinking={res['thinking_tokens']} total={res['total_tokens']}{note} "
        f"{cost_part}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
