"""Model interface, FakeModel, local and hosted adapters: every name is re-exported from the model_* modules."""

from __future__ import annotations

# Re-exported so existing imports from this module keep working.
from ..reference import load_model_settings  # noqa: F401
from .models.base import (  # noqa: F401
    _DEFAULT_ENV_PATH,
    _ESTIMATE_WRITE_TOKENS,
    _MAX_REPLY_BUDGET_TOKENS,
    DEFAULT_FIRST_OUTPUT_BASE_SECONDS,
    DEFAULT_READ_TPS,
    DEFAULT_STALL_TIMEOUT_SECONDS,
    DEFAULT_WRITE_TPS,
    FakeModel,
    ModelClient,
    ModelResponse,
    ModelTimeoutError,
    TimeoutSettings,
    _logger,
    _parse_positive_float,
    _read_dotenv_values,
    load_timeout_settings,
)
from .models.hosted import (  # noqa: F401
    HostedOpenAIModel,
)
from .models.hosted_http import (  # noqa: F401
    _DEFAULT_UNREADABLE_RESET_SECONDS,
    _LIMIT_NUMS_RE,
    _RESET_DURATION_RE,
    HostedHttpError,
    HostedInvalidJsonError,
    HostedWaitTooLongError,
    RateLimitTooLargeError,
    _extract_error_message_for_probe,
    _extract_failed_generation,
    _extract_limit_info,
    _NoRedirectHandler,
    _parse_reset_seconds,
)
from .models.hosted_settings import (  # noqa: F401
    _DEFAULT_HOSTED_MAX_COMPLETION_TOKENS,
    _DEFAULT_HOSTED_MAX_RETRIES,
    _DEFAULT_HOSTED_MAX_WAIT_SECONDS,
    _DEFAULT_HOSTED_TIMEOUT_SECONDS,
    HOSTED_PROFILES,
    _merge_object_anyof,
    get_model_generation_settings,
    get_profile_max_completion_tokens,
    get_profile_probe_max_tokens,
    load_groq_backup_api_key,
    load_hosted_max_completion_tokens,
    load_hosted_model_settings,
    resolve_configured_model_host,
    resolve_configured_model_name,
    resolve_configured_provider_name,
    resolve_hosted_profile,
    resolve_longer_retry_timeout,
    to_hosted_reply_schema,
    validate_hosted_base_url,
)
from .models.local import (  # noqa: F401
    _ALLOWED_LOCAL_HOSTS,
    OllamaLocalModel,
    load_local_model_settings,
    validate_local_host_url,
)


