from typing import Optional, Dict, Any
from .base import LLMProvider, ProviderCapability
from logicore.config.settings import get_api_key
from logicore.config.env import _raw
from logicore.providers.utils import extract_openai_capabilities, normalize_openai_base_url


class CustomProvider(LLMProvider):
    """Thin wrapper for any OpenAI-compatible API endpoint.

    Works with vLLM, LM Studio, text-generation-webui, Ollama (OpenAI mode),
    LocalAI, LiteLLM, and any other server exposing an OpenAI-compatible
    ``/v1/chat/completions`` endpoint.

    All message formatting, SDK calls, and response normalization are handled
    by OpenAIGateway in gateway.py (reused since the wire format is identical).

    Usage:
        provider = CustomProvider(
            model_name="qwen3:0.6b",
            api_key="not-needed",
            endpoint="http://localhost:1234/v1",
        )
        agent = Agent(provider=provider)

    Environment variables (fallback):
        CUSTOM_PROVIDER_MODEL       – model name
        CUSTOM_PROVIDER_API_KEY     – API key (optional for local servers)
        CUSTOM_PROVIDER_ENDPOINT    – base URL including /v1 if applicable
        CUSTOM_PROVIDER_CTX_WINDOW  – context window size (optional, for context management)
    """
    provider_name = "custom"
    _capabilities = {
        ProviderCapability.CHAT,
        ProviderCapability.STREAMING,
        ProviderCapability.TOOLS,
        ProviderCapability.JSON_MODE,
    }

    def __init__(
        self,
        model_name: Optional[str] = None,
        api_key: Optional[str] = None,
        endpoint: Optional[str] = None,
        context_window: Optional[int] = None,
        model_config: Optional[Dict[str, Any]] = None,
        **kwargs,
    ):
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError(
                "openai package is required for CustomProvider. "
                "Run: pip install openai"
            )

        self.model_name = (
            model_name
            or _raw("CUSTOM_PROVIDER_MODEL")
            or _raw("CUSTOM_MODEL_NAME")
        )
        if not self.model_name:
            raise ValueError(
                "model_name is required. Pass it directly or set "
                "CUSTOM_PROVIDER_MODEL / CUSTOM_MODEL_NAME env var."
            )

        self.api_key = (
            api_key
            or get_api_key("custom")
            or "not-needed"
        )

        self.endpoint = (
            endpoint
            or _raw("CUSTOM_PROVIDER_ENDPOINT")
            or _raw("CUSTOM_MODEL_ENDPOINT")
        )
        if not self.endpoint:
            raise ValueError(
                "endpoint is required. Pass it directly or set "
                "CUSTOM_PROVIDER_ENDPOINT / CUSTOM_MODEL_ENDPOINT env var."
            )
        # Normalize once (strip a pasted /chat/completions suffix etc.) and
        # detect Ollama from the *resolved* endpoint — including env-sourced
        # values, which the previous check (on the raw argument) missed.
        self.endpoint = normalize_openai_base_url(self.endpoint)
        ep_lower = self.endpoint.lower()
        self._is_ollama = "11434" in ep_lower or "ollama" in ep_lower

        # Context window for context management (optional, auto-detected if not set)
        _raw_ctx = _raw("CUSTOM_PROVIDER_CTX_WINDOW", "0")
        try:
            _parsed_ctx = int(_raw_ctx) if _raw_ctx and str(_raw_ctx).strip() else 0
        except (ValueError, TypeError):
            _parsed_ctx = 0
        self.context_window = context_window or _parsed_ctx or None

        # Capability declarations: generic compatible servers reject
        # `stream_options` / `tool_choice` / Responses-API terms unless they
        # explicitly support them, so all of these default OFF here and are
        # only sent when declared (constructor kwargs or model_config keys:
        # supports_stream_options / supports_tool_choice /
        # supports_responses_api / max_tokens_param).
        caps, kwargs = extract_openai_capabilities(kwargs, model_config)
        self.supports_stream_options = caps.get("supports_stream_options", False)
        self.supports_tool_choice = caps.get("supports_tool_choice", False)
        self.supports_responses_api = caps.get("supports_responses_api", False)
        self.max_tokens_param = caps.get("max_tokens_param", "max_tokens")

        # Build the OpenAI client pointed at the custom server.
        # Some local servers accept any API key, so we default to "not-needed".
        self.client = OpenAI(
            api_key=self.api_key,
            base_url=self.endpoint,
            timeout=120.0,  # 2-minute timeout to prevent indefinite hangs
            **kwargs,
        )

        self.setup_model_profile(model_config)

    def get_model_name(self) -> str:
        return self.model_name

    def get_context_window(self) -> Optional[int]:
        """Get context window size if explicitly configured."""
        return self.context_window
