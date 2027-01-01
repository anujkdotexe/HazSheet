"""Model, agent, timeout, retry, and runtime settings reference loaders."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..extract.fields import LESSON_FIELD_NAMES
from .base import (
    DEFAULT_REFERENCE_DIR,
    _load_cached,
    _read_json_file,
    _require_non_empty_str_list,
)
from .pages_doc import _compile_pattern_list


def load_model_settings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> dict[str, Any]:
    """Load per-model hosted generation and JSON-failure retry settings."""

    def _parse(data: dict[str, Any], path: Path) -> dict[str, Any]:
        default_cfg = data.get("default")
        if not isinstance(default_cfg, dict):
            raise TypeError(f"{path}: 'default' must be an object")
        for key in ("initial", "retry"):
            if not isinstance(default_cfg.get(key), dict):
                raise TypeError(f"{path}: 'default.{key}' must be an object")
        models_cfg = data.get("models")
        if not isinstance(models_cfg, dict):
            raise TypeError(f"{path}: 'models' must be an object")
        normalized_models: dict[str, dict[str, dict[str, Any]]] = {}
        for mname, cfg in models_cfg.items():
            if not isinstance(mname, str) or not mname.strip() or not isinstance(cfg, dict):
                raise ValueError(f"{path}: invalid model entry {mname!r}")
            normalized_models[mname.strip().lower()] = {
                "initial": dict(cfg.get("initial") or default_cfg["initial"]),
                "retry": dict(cfg.get("retry") or default_cfg["retry"]),
            }
        profiles_cfg = data.get("profiles") or {}
        if not isinstance(profiles_cfg, dict):
            raise TypeError(f"{path}: 'profiles' must be an object")
        normalized_profiles: dict[str, dict[str, Any]] = {}
        for pname, pcfg in profiles_cfg.items():
            if not isinstance(pname, str) or not pname.strip() or not isinstance(pcfg, dict):
                raise ValueError(f"{path}: invalid profile entry {pname!r}")
            entry: dict[str, Any] = {
                "initial": dict(pcfg.get("initial") or default_cfg["initial"]),
                "retry": dict(pcfg.get("retry") or default_cfg["retry"]),
            }
            if isinstance(pcfg.get("model_name"), str) and pcfg["model_name"].strip():
                entry["model_name"] = pcfg["model_name"].strip()
            for tok_key in ("max_completion_tokens", "truncated_retry_max_completion_tokens", "probe_max_tokens"):
                if isinstance(pcfg.get(tok_key), int) and pcfg[tok_key] > 0:
                    entry[tok_key] = pcfg[tok_key]
            normalized_profiles[pname.strip().lower()] = entry
        default_entry: dict[str, Any] = {
            "initial": dict(default_cfg["initial"]),
            "retry": dict(default_cfg["retry"]),
        }
        for tok_key in ("max_completion_tokens", "truncated_retry_max_completion_tokens", "probe_max_tokens"):
            if isinstance(default_cfg.get(tok_key), int) and default_cfg[tok_key] > 0:
                default_entry[tok_key] = default_cfg[tok_key]
        return {
            "default": default_entry,
            "profiles": normalized_profiles,
            "models": normalized_models,
        }

    return _load_cached(ref_dir, "model_settings.json", _parse)


def load_agent_settings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> dict[str, dict[str, int]]:
    """Load per-agent loop limits (max_steps, max_tokens)."""

    def _parse(data: dict[str, Any], path: Path) -> dict[str, dict[str, int]]:
        agents_cfg = data.get("agents")
        if not isinstance(agents_cfg, dict) or not agents_cfg:
            raise ValueError(f"{path}: 'agents' must be a non-empty object")
        normalized: dict[str, dict[str, int]] = {}
        for agent_name, cfg in agents_cfg.items():
            if not isinstance(agent_name, str) or not agent_name.strip() or not isinstance(cfg, dict):
                raise ValueError(f"{path}: invalid agent entry {agent_name!r}")
            max_steps = cfg.get("max_steps")
            max_tokens = cfg.get("max_tokens")
            max_pages = cfg.get("max_pages_per_request", 6)
            max_images = cfg.get("max_images", 0)
            ctx_budget = cfg.get("context_token_budget", 24000)
            if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
                raise ValueError(f"{path}: {agent_name}.max_steps must be an int >= 1")
            if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
                raise ValueError(f"{path}: {agent_name}.max_tokens must be an int >= 1")
            if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
                raise ValueError(f"{path}: {agent_name}.max_pages_per_request must be an int >= 1")
            if isinstance(max_images, bool) or not isinstance(max_images, int) or max_images < 0:
                raise ValueError(f"{path}: {agent_name}.max_images must be an int >= 0")
            if isinstance(ctx_budget, bool) or not isinstance(ctx_budget, int) or ctx_budget < 1:
                raise ValueError(f"{path}: {agent_name}.context_token_budget must be an int >= 1")
            stable = cfg.get("stable_prefix", False)
            trim_to = cfg.get("context_trim_to_tokens", 0)
            if stable is not True and stable is not False:
                raise ValueError(f"{path}: {agent_name}.stable_prefix must be true or false")
            if isinstance(trim_to, bool) or not isinstance(trim_to, int) or not 0 <= trim_to <= ctx_budget:
                raise ValueError(f"{path}: {agent_name}.context_trim_to_tokens must be 0 to context_token_budget")
            normalized[agent_name.strip().lower()] = {
                "max_steps": max_steps,
                "max_tokens": max_tokens,
                "max_pages_per_request": max_pages,
                "max_images": max_images,
                "context_token_budget": ctx_budget,
                "stable_prefix": stable,
                "context_trim_to_tokens": trim_to,
            }
        return normalized

    return _load_cached(ref_dir, "agent_settings.json", _parse)


def load_max_pages_per_file(ref_dir: Path | None = None) -> int:
    """Return the maximum PDF page count allowed for automatic extraction (default 30)."""
    resolved_dir = ref_dir if ref_dir is not None else DEFAULT_REFERENCE_DIR
    path = resolved_dir / "agent_settings.json"
    _, data = _read_json_file(resolved_dir, "agent_settings.json")
    val = data.get("max_pages_per_file", 30)
    if isinstance(val, bool) or not isinstance(val, int) or val < 1:
        raise ValueError(f"{path}: max_pages_per_file must be an int >= 1")
    return val


def load_supported_languages(ref_dir: Path | None = None) -> frozenset[str]:
    """Return normalized lowercase supported SDS language names from reference/supported_languages.json."""
    resolved_dir = ref_dir if ref_dir is not None else DEFAULT_REFERENCE_DIR

    def _parse(data: dict[str, Any], path: Path) -> frozenset[str]:
        langs = _require_non_empty_str_list(data.get("supported_languages"), "supported_languages", path)
        return frozenset(lang.strip().lower() for lang in langs)

    return _load_cached(resolved_dir, "supported_languages.json", _parse)


def load_hosted_timeout_settings(ref_dir: Path | None = None) -> dict[str, float]:
    """Load dynamic hosted timeout settings from reference/model_settings.json."""
    resolved_dir = ref_dir if ref_dir is not None else DEFAULT_REFERENCE_DIR

    def _parse(data: dict[str, Any], path: Path) -> dict[str, float]:
        raw = data.get("timeout")
        if not isinstance(raw, dict):
            raise TypeError(f"{path}: timeout must be an object")
        out: dict[str, float] = {}
        for key in (
            "base_seconds",
            "seconds_per_1k_chars",
            "max_seconds",
            "retry_multiplier",
            "retry_max_seconds",
        ):
            val = raw.get(key)
            if isinstance(val, bool) or not isinstance(val, (int, float)) or float(val) <= 0.0:
                raise ValueError(f"{path}: timeout.{key} must be a positive number")
            out[key] = float(val)
        return out

    return _load_cached(resolved_dir, "model_settings.json", _parse, cache_tag="timeout")


def load_transient_retry_settings(ref_dir: Path | None = None) -> dict[str, Any]:
    """Load transient network/server retry settings from reference/model_settings.json."""
    resolved_dir = ref_dir if ref_dir is not None else DEFAULT_REFERENCE_DIR

    def _parse(data: dict[str, Any], path: Path) -> dict[str, Any]:
        raw = data.get("transient_retry")
        if not isinstance(raw, dict):
            raise TypeError(f"{path}: transient_retry must be an object")
        max_retries = raw.get("max_retries")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise ValueError(f"{path}: transient_retry.max_retries must be a non-negative integer")
        waits = raw.get("wait_seconds")
        if (
            not isinstance(waits, list)
            or not waits
            or any(isinstance(w, bool) or not isinstance(w, (int, float)) or float(w) < 0.0 for w in waits)
        ):
            raise ValueError(f"{path}: transient_retry.wait_seconds must be a non-empty list of numbers >= 0")
        cap = raw.get("cap_seconds")
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or float(cap) < 0.0:
            raise ValueError(f"{path}: transient_retry.cap_seconds must be a number >= 0")
        out: dict[str, Any] = {
            "max_retries": max_retries,
            "wait_seconds": tuple(float(w) for w in waits),
            "cap_seconds": float(cap),
        }
        for key in ("status_codes", "retry_after_status_codes"):
            codes = raw.get(key)
            if not isinstance(codes, list) or any(isinstance(c, bool) or not isinstance(c, int) for c in codes):
                raise ValueError(f"{path}: transient_retry.{key} must be a list of integers")
            if any(c in (401, 403) for c in codes):
                raise ValueError(f"{path}: transient_retry.{key} must not include 401 or 403")
            out[key] = frozenset(codes)
        return out

    return _load_cached(resolved_dir, "model_settings.json", _parse, cache_tag="transient_retry")


def load_forbidden_patterns(
    ref_dir: Path = DEFAULT_REFERENCE_DIR,
) -> tuple[re.Pattern[str], ...]:
    """Load and compile forbidden hardcoded model-name and API-key patterns."""
    def _parse(data: dict[str, Any], path: Path) -> tuple[re.Pattern[str], ...]:
        model_pats = _compile_pattern_list(
            _require_non_empty_str_list(data.get("model_name_patterns"), "model_name_patterns", path),
            path,
            "model_name_patterns",
        )
        key_pats = _compile_pattern_list(
            _require_non_empty_str_list(data.get("key_patterns"), "key_patterns", path),
            path,
            "key_patterns",
        )
        return model_pats + key_pats

    return _load_cached(ref_dir, "forbidden_patterns.json", _parse)


def load_text_similarity_settings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> dict[str, Any]:
    """Load and validate word-shingle similarity settings from reference/text_similarity.json."""

    def _parse(data: dict[str, Any], path: Path) -> dict[str, Any]:
        shingle_words = data.get("shingle_words")
        if isinstance(shingle_words, bool) or not isinstance(shingle_words, int) or shingle_words < 1:
            raise ValueError(f"{path}: shingle_words must be an int >= 1")
        min_words = data.get("min_words")
        if isinstance(min_words, bool) or not isinstance(min_words, int) or min_words < 1:
            raise ValueError(f"{path}: min_words must be an int >= 1")
        min_sim = data.get("min_similarity")
        if isinstance(min_sim, bool) or not isinstance(min_sim, (int, float)) or not (0.0 < float(min_sim) <= 1.0):
            raise ValueError(f"{path}: min_similarity must be a number in (0, 1]")
        return {
            "shingle_words": int(shingle_words),
            "min_similarity": float(min_sim),
            "min_words": int(min_words),
        }

    return _load_cached(ref_dir, "text_similarity.json", _parse)


def load_case_memory_settings(ref_dir: Path = DEFAULT_REFERENCE_DIR) -> dict[str, Any]:
    """Load and validate case memory limits and refused unquoted fields from reference/case_memory.json."""
    keys = (
        "max_lessons_per_record",
        "max_what_to_do_chars",
        "max_example_chars",
        "max_trace_chars",
        "max_scope_chars",
    )
    known_fields = set(LESSON_FIELD_NAMES)

    def _parse(data: dict[str, Any], path: Path) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in keys:
            val = data.get(key)
            if isinstance(val, bool) or not isinstance(val, int) or val < 1:
                raise ValueError(f"{path}: {key} must be an int >= 1")
            out[key] = int(val)
        raw_refused = data.get("fields_without_quote_check")
        if not isinstance(raw_refused, list) or not raw_refused:
            raise ValueError(f"{path}: fields_without_quote_check must be a non-empty list")
        refused: list[str] = []
        for item in raw_refused:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{path}: fields_without_quote_check entries must be non-empty strings")
            fname = item.strip()
            if fname not in known_fields:
                raise ValueError(f"{path}: unknown reply-schema field in fields_without_quote_check: {fname!r}")
            refused.append(fname)
        out["fields_without_quote_check"] = tuple(refused)
        return out

    return _load_cached(ref_dir, "case_memory.json", _parse)
