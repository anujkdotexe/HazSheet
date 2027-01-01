"""Hosted-model profiles, settings loaders, reply-schema conversion, and retry timeouts."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ...reference import load_hosted_timeout_settings, load_model_settings
from .base import _DEFAULT_ENV_PATH, _parse_positive_float, _read_dotenv_values

_DEFAULT_HOSTED_TIMEOUT_SECONDS = 60.0
_DEFAULT_HOSTED_MAX_RETRIES = 3
_DEFAULT_HOSTED_MAX_WAIT_SECONDS = 900.0
_DEFAULT_HOSTED_MAX_COMPLETION_TOKENS = 4096
_DEFAULT_PROBE_MAX_TOKENS = 700


def validate_hosted_base_url(base_url: str) -> str:
    """Ensure base_url is a valid HTTPS URL with an explicit hostname."""
    cleaned = base_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme != "https":
        raise ValueError(f"Hosted base URL must use HTTPS: {parsed.scheme!r}")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise ValueError("Hosted base URL must include a hostname")
    if parsed.query or parsed.fragment:
        raise ValueError("Hosted base URL must not contain query or fragment")
    return cleaned


def get_model_generation_settings(
    model_name: str,
    *,
    profile: str | None = None,
    attempt: int = 1,
) -> dict[str, Any]:
    """Return configured initial or retry generation settings for profile or model_name."""
    cfg = load_model_settings()
    tier = "initial" if attempt <= 1 else "retry"
    if profile:
        p_entry = (cfg.get("profiles") or {}).get(profile.strip().lower())
        if isinstance(p_entry, dict) and isinstance(p_entry.get(tier), dict):
            return dict(p_entry[tier])
    key = model_name.strip().lower()
    entry = cfg["models"].get(key) or cfg["default"]
    return dict(entry[tier])


HOSTED_PROFILES = ("groq", "gemini", "groq_gptoss")


def resolve_hosted_profile(
    profile: str | None = None,
    env_path: Path | None = None,
) -> str:
    """Resolve and validate HOSTED_PROFILE from argument, env, or .env (default: gemini)."""
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, ("HOSTED_PROFILE",))
    raw = (profile or os.environ.get("HOSTED_PROFILE") or dotenv.get("HOSTED_PROFILE", "") or "gemini").strip().lower()
    if raw not in HOSTED_PROFILES:
        raise ValueError(f"Unsupported HOSTED_PROFILE {raw!r}; expected one of {HOSTED_PROFILES}")
    return raw


def resolve_configured_model_name(env_path: Path | None = None, *, profile: str | None = None) -> str:
    """Model name of the profile a run would use (saved profile, else HOSTED_PROFILE, else gemini); no API key needed."""
    selected = resolve_hosted_profile(profile, env_path)
    keys = ("GEMINI_MODEL_NAME", "GROQ_GPTOSS_MODEL_NAME", "HOSTED_MODEL_NAME")
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, keys)

    def _get(var: str) -> str:
        return (os.environ.get(var) or dotenv.get(var, "")).strip()

    if selected == "gemini":
        return _get("GEMINI_MODEL_NAME")
    if selected == "groq_gptoss":
        profile_cfg = (load_model_settings().get("profiles") or {}).get("groq_gptoss") or {}
        return _get("GROQ_GPTOSS_MODEL_NAME") or str(profile_cfg.get("model_name") or "").strip()
    return _get("HOSTED_MODEL_NAME")


def resolve_configured_model_host(env_path: Path | None = None, *, profile: str | None = None) -> str:
    """Host name the files of a run would be sent to, or "" when the base URL is not set."""
    selected = resolve_hosted_profile(profile, env_path)
    key = "GEMINI_BASE_URL" if selected == "gemini" else "HOSTED_BASE_URL"
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, (key,))
    return urlparse((os.environ.get(key) or dotenv.get(key, "")).strip()).hostname or ""


def resolve_configured_provider_name(env_path: Path | None = None, *, profile: str | None = None) -> str:
    """Provider company name from model_settings.json for the active profile, or ''."""
    selected = resolve_hosted_profile(profile, env_path)
    profile_cfg = (load_model_settings().get("profiles") or {}).get(selected) or {}
    return str(profile_cfg.get("provider_name") or "").strip()


def load_hosted_model_settings(
    env_path: Path | None = None,
    *,
    profile: str | None = None,
    timeout_seconds: float | None = None,
) -> tuple[str, str, str, int | None, float, int, float]:
    """Load hosted settings for the selected profile from env or .env."""
    selected_profile = resolve_hosted_profile(profile, env_path)
    keys = (
        "HOSTED_PROFILE",
        "HOSTED_BASE_URL",
        "HOSTED_API_KEY",
        "HOSTED_MODEL_NAME",
        "GEMINI_BASE_URL",
        "GEMINI_API_KEY",
        "Gemini_API_Key",
        "GEMINI_MODEL_NAME",
        "GROQ_GPTOSS_MODEL_NAME",
        "HOSTED_CONTEXT_SIZE",
        "HOSTED_TIMEOUT_SECONDS",
        "HOSTED_MAX_RETRIES",
        "HOSTED_MAX_WAIT_SECONDS",
    )
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, keys)

    def _get(var: str) -> str:
        return (os.environ.get(var) or dotenv.get(var, "")).strip()

    if selected_profile == "gemini":
        base_url = _get("GEMINI_BASE_URL")
        api_key = _get("Gemini_API_Key") or _get("GEMINI_API_KEY")
        model_name = _get("GEMINI_MODEL_NAME")
        if not base_url:
            raise ValueError("GEMINI_BASE_URL is not set")
        if not api_key:
            raise ValueError("Gemini_API_Key is not set")
        if not model_name:
            raise ValueError("GEMINI_MODEL_NAME is not set")
    elif selected_profile == "groq_gptoss":
        base_url = _get("HOSTED_BASE_URL")
        api_key = _get("HOSTED_API_KEY")
        profile_cfg = (load_model_settings().get("profiles") or {}).get("groq_gptoss") or {}
        model_name = _get("GROQ_GPTOSS_MODEL_NAME") or str(profile_cfg.get("model_name") or "").strip()
        if not base_url:
            raise ValueError("HOSTED_BASE_URL is not set")
        if not api_key:
            raise ValueError("HOSTED_API_KEY is not set")
        if not model_name:
            raise ValueError("GROQ_GPTOSS_MODEL_NAME is not set")
    else:
        base_url = _get("HOSTED_BASE_URL")
        api_key = _get("HOSTED_API_KEY")
        model_name = _get("HOSTED_MODEL_NAME")
        if not base_url:
            raise ValueError("HOSTED_BASE_URL is not set")
        if not api_key:
            raise ValueError("HOSTED_API_KEY is not set")
        if not model_name:
            raise ValueError("HOSTED_MODEL_NAME is not set")

    ctx_raw = _get("HOSTED_CONTEXT_SIZE")
    timeout_raw = _get("HOSTED_TIMEOUT_SECONDS")
    retries_raw = _get("HOSTED_MAX_RETRIES")
    max_wait_raw = _get("HOSTED_MAX_WAIT_SECONDS")

    validated_url = validate_hosted_base_url(base_url)

    ctx_size: int | None = None
    if ctx_raw:
        ctx_size = int(ctx_raw)
        if ctx_size <= 0:
            raise ValueError("HOSTED_CONTEXT_SIZE must be a positive integer")

    resolved_timeout: float | None = (
        float(timeout_seconds)
        if timeout_seconds is not None
        else (
            _parse_positive_float(timeout_raw, "HOSTED_TIMEOUT_SECONDS")
            if timeout_raw
            else None
        )
    )
    max_retries = int(retries_raw) if retries_raw else _DEFAULT_HOSTED_MAX_RETRIES
    if max_retries < 0:
        raise ValueError("HOSTED_MAX_RETRIES must be >= 0")

    max_wait_seconds = (
        _parse_positive_float(max_wait_raw, "HOSTED_MAX_WAIT_SECONDS")
        if max_wait_raw
        else _DEFAULT_HOSTED_MAX_WAIT_SECONDS
    )

    return validated_url, api_key, model_name, ctx_size, resolved_timeout, max_retries, max_wait_seconds


def get_profile_max_completion_tokens(
    profile: str | None = None,
    *,
    truncated_retry: bool = False,
) -> int:
    """Return initial or truncated-retry max_completion_tokens for profile from reference/model_settings.json."""
    cfg = load_model_settings()
    key = "truncated_retry_max_completion_tokens" if truncated_retry else "max_completion_tokens"
    if profile:
        p_entry = (cfg.get("profiles") or {}).get(profile.strip().lower())
        if isinstance(p_entry, dict) and isinstance(p_entry.get(key), int):
            return int(p_entry[key])
    default_entry = cfg.get("default") or {}
    if isinstance(default_entry.get(key), int):
        return int(default_entry[key])
    return _DEFAULT_HOSTED_MAX_COMPLETION_TOKENS


def get_profile_probe_max_tokens(profile: str | None = None) -> int:
    """Return the check_ready probe max_tokens for a profile from reference/model_settings.json (default 700)."""
    cfg = load_model_settings()
    entry = (cfg.get("profiles") or {}).get((profile or "").strip().lower()) or {}
    for source in (entry, cfg.get("default") or {}):
        if isinstance(source.get("probe_max_tokens"), int):
            return source["probe_max_tokens"]
    return _DEFAULT_PROBE_MAX_TOKENS


def load_hosted_max_completion_tokens(env_path: Path | None = None, *, profile: str | None = None) -> int:
    """Load HOSTED_MAX_COMPLETION_TOKENS from env/.env, falling back to profile setting or 4096."""
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, ("HOSTED_MAX_COMPLETION_TOKENS",))
    raw = (os.environ.get("HOSTED_MAX_COMPLETION_TOKENS") or dotenv.get("HOSTED_MAX_COMPLETION_TOKENS", "")).strip()
    if not raw:
        return get_profile_max_completion_tokens(profile, truncated_retry=False)
    val = int(raw)
    if val <= 0:
        raise ValueError("HOSTED_MAX_COMPLETION_TOKENS must be a positive integer")
    return val


def _merge_object_anyof(variants: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Merge object-only anyOf variants with identical keys into one nullable-property object."""
    if len(variants) < 2:
        return None
    if not all(isinstance(v, dict) and v.get("type") == "object" and isinstance(v.get("properties"), dict) for v in variants):
        return None
    first_keys = list(variants[0]["properties"].keys())
    if not all(list(v["properties"].keys()) == first_keys for v in variants[1:]):
        return None

    merged_props: dict[str, Any] = {}
    for key in first_keys:
        specs = [v["properties"][key] for v in variants]
        if all(s == specs[0] for s in specs[1:]):
            merged_props[key] = to_hosted_reply_schema(specs[0])
            continue
        types: list[str] = []
        for s in specs:
            t = s.get("type")
            if isinstance(t, str) and t not in types:
                types.append(t)
            elif isinstance(t, list):
                for item in t:
                    if isinstance(item, str) and item not in types:
                        types.append(item)
        if not types:
            return None
        merged_props[key] = {"type": types if len(types) > 1 else types[0]}

    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(first_keys),
        "properties": merged_props,
    }


def to_hosted_reply_schema(schema: Any) -> Any:
    """Convert reply JSON schema into a single-object Value form accepted by strict OpenAI-style hosts."""
    if isinstance(schema, list):
        return [to_hosted_reply_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        merged = _merge_object_anyof(schema["anyOf"])
        if merged is not None:
            return merged
        return {"anyOf": [to_hosted_reply_schema(v) for v in schema["anyOf"]]}

    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k == "properties" and isinstance(v, dict):
            out[k] = {pk: to_hosted_reply_schema(pv) for pk, pv in v.items()}
        else:
            out[k] = to_hosted_reply_schema(v)
    return out


def load_groq_backup_api_key(env_path: Path | None = None) -> str | None:
    """Load optional GROQ_BACKUP_API_KEY from env or .env."""
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, ("GROQ_BACKUP_API_KEY",))
    raw = (os.environ.get("GROQ_BACKUP_API_KEY") or dotenv.get("GROQ_BACKUP_API_KEY", "")).strip()
    return raw or None


def load_allow_backup_key_switch(env_path: Path | None = None) -> bool:
    """Return True only when ALLOW_BACKUP_KEY_SWITCH is explicitly enabled (default False)."""
    dotenv = _read_dotenv_values(env_path or _DEFAULT_ENV_PATH, ("ALLOW_BACKUP_KEY_SWITCH",))
    raw = (os.environ.get("ALLOW_BACKUP_KEY_SWITCH") or dotenv.get("ALLOW_BACKUP_KEY_SWITCH", "")).strip().lower()
    return raw in ("1", "true", "yes", "on")


def resolve_longer_retry_timeout(
    model: Any,
    messages: list[dict[str, Any]],
    current_timeout: float | None = None,
) -> float:
    """Compute the extended timeout limit for a single hosted timeout retry."""
    base_t = current_timeout
    if base_t is None:
        if hasattr(model, "resolve_timeout_seconds"):
            base_t = float(model.resolve_timeout_seconds(messages))
        else:
            base_t = _DEFAULT_HOSTED_TIMEOUT_SECONDS
    if hasattr(model, "resolve_retry_timeout_seconds"):
        return float(model.resolve_retry_timeout_seconds(base_t))
    cfg = load_hosted_timeout_settings()
    mult = float(cfg["retry_multiplier"])
    cap = float(cfg["retry_max_seconds"])
    return min(cap, max(base_t, base_t * mult))
