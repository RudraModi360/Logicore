from typing import Optional, Dict, Any
from .base import LLMProvider, ProviderCapability
from logicore.config.settings import get_api_key
from logicore.providers.utils import (
    extract_openai_capabilities,
    is_official_groq_endpoint,
    normalize_openai_base_url,
)


class GroqProvider(LLMProvider):
    """Thin Groq SDK wrapper — config + client only.
    
    Uses OpenAI-compatible API. All message formatting, SDK calls,
    and response normalization are handled by OpenAIGateway in gateway.py.
    
    Also provides an OpenAI client for the Responses API (Groq SDK
    doesn't support responses endpoint).
    
    Supports custom endpoints for Groq-compatible servers:
        provider = GroqProvider(model_name="llama-3.3-70b", api_key="xxx", endpoint="http://localhost:8000")
    """
    provider_name = "groq"
    _capabilities = {
        ProviderCapability.CHAT,
        ProviderCapability.STREAMING,
        ProviderCapability.TOOLS,
        ProviderCapability.JSON_MODE,
    }

    def __init__(self, model_name: str, api_key: Optional[str] = None, endpoint: Optional[str] = None,
                 model_config: Optional[Dict[str, Any]] = None, **kwargs):
        from groq import Groq

        if not model_name:
            raise ValueError("GroqProvider requires a model id (model_name).")

        endpoint = endpoint or kwargs.pop("base_url", None)
        caps, _remaining = extract_openai_capabilities(kwargs, model_config)

        self.model_name = model_name
        self.api_key = api_key or get_api_key("groq")
        if not self.api_key:
            raise ValueError("Groq API key is required.")

        self.endpoint = normalize_openai_base_url(endpoint)
        official = is_official_groq_endpoint(self.endpoint)
        # The Responses API is a Groq-cloud feature; a custom Groq-compatible
        # endpoint almost certainly only implements Chat Completions. Only
        # declare Responses support for the official endpoint unless the
        # caller explicitly declares it.
        self.supports_responses_api = caps.get("supports_responses_api", official)
        self.supports_stream_options = caps.get("supports_stream_options", official)
        self.supports_tool_choice = caps.get("supports_tool_choice", official)
        if isinstance(caps.get("supports_vision"), bool):
            self.supports_vision = caps["supports_vision"]
        self.max_tokens_param = caps.get("max_tokens_param", "max_tokens")

        if self.endpoint:
            self.client = Groq(api_key=self.api_key, base_url=self.endpoint, timeout=120.0)
        else:
            self.client = Groq(api_key=self.api_key, timeout=120.0)

        # OpenAI client for Responses API (Groq SDK lacks responses endpoint)
        from openai import OpenAI
        base_url = self.endpoint or "https://api.groq.com/openai/v1"
        if not base_url.endswith("/v1") and official:
            base_url = f"{base_url}/v1"
        self._responses_client = OpenAI(
            api_key=self.api_key,
            base_url=base_url,
            timeout=120.0,
        )
        self.setup_model_profile(model_config)

    def get_model_name(self) -> str:
        return self.model_name
