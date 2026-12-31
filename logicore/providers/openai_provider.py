from typing import Optional, Dict, Any
from .base import LLMProvider, ProviderCapability
from logicore.config.settings import get_api_key
from logicore.providers.utils import (
    extract_openai_capabilities,
    is_official_openai_endpoint,
    normalize_openai_base_url,
)


class OpenAIProvider(LLMProvider):
    """Thin OpenAI SDK wrapper — config + client only.

    All message formatting, SDK calls, and response normalization
    are handled by OpenAIGateway in gateway.py.

    Supports custom endpoints for OpenAI-compatible servers (vLLM, LM Studio, etc.):
        provider = OpenAIProvider(model_name="<served-model-id>", api_key="xxx",
                                  endpoint="http://localhost:8000/v1")

    Endpoint capabilities (see providers.utils): for the official OpenAI
    endpoint the gateway may send ``stream_options``/``tool_choice``; for
    any other endpoint they are **off** unless declared via
    ``supports_stream_options=True`` / ``supports_tool_choice=True``
    constructor kwargs or the same keys in ``model_config``. ``base_url``
    is accepted as an alias for ``endpoint``.
    """
    provider_name = "openai"
    _capabilities = {
        ProviderCapability.CHAT,
        ProviderCapability.STREAMING,
        ProviderCapability.TOOLS,
        ProviderCapability.VISION,
        ProviderCapability.JSON_MODE,
    }

    def __init__(self, model_name: str, api_key: Optional[str] = None, endpoint: Optional[str] = None,
                 model_config: Optional[Dict[str, Any]] = None, **kwargs):
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError("openai package not installed. Run: pip install openai")

        if not model_name:
            raise ValueError(
                "OpenAIProvider requires a model id (model_name). For a custom "
                "endpoint this must be the exact id the server serves — there is "
                "no default substitution."
            )

        endpoint = endpoint or kwargs.pop("base_url", None)
        caps, kwargs = extract_openai_capabilities(kwargs, model_config)

        self.model_name = model_name
        self.api_key = api_key or get_api_key("openai")
        if not self.api_key:
            raise ValueError("OpenAI API key is required. Set api_key or OPENAI_API_KEY env var.")

        self.endpoint = normalize_openai_base_url(endpoint)
        self._is_official_openai = is_official_openai_endpoint(self.endpoint)
        # Capability declarations consumed by OpenAIGateway at call time.
        self.supports_stream_options = caps.get("supports_stream_options", self._is_official_openai)
        self.supports_tool_choice = caps.get("supports_tool_choice", self._is_official_openai)
        self.supports_responses_api = caps.get("supports_responses_api", self._is_official_openai)
        self.max_tokens_param = caps.get("max_tokens_param", "max_tokens")

        client_kwargs = {"api_key": self.api_key, "timeout": 120.0}
        if self.endpoint:
            client_kwargs["base_url"] = self.endpoint
        self.client = OpenAI(**{**client_kwargs, **kwargs})
        self._responses_client = self.client
        self.setup_model_profile(model_config)

    def get_model_name(self) -> str:
        return self.model_name
