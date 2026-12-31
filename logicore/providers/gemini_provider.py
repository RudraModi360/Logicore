from typing import Optional, Dict, Any
from .base import LLMProvider, ProviderCapability
from logicore.config.settings import get_api_key
from logicore.providers.utils import normalize_openai_base_url


class GeminiProvider(LLMProvider):
    """Thin Google Gemini SDK wrapper — config + client only.
    
    All message formatting, SDK calls, and response normalization
    are handled by GeminiGateway in gateway.py.
    
    Supports custom endpoints for Gemini-compatible servers:
        provider = GeminiProvider(model_name="gemini-pro", api_key="xxx", endpoint="http://localhost:8000")
    """
    provider_name = "gemini"
    _capabilities = {
        ProviderCapability.CHAT,
        ProviderCapability.STREAMING,
        ProviderCapability.TOOLS,
        ProviderCapability.VISION,
        ProviderCapability.JSON_MODE,
    }

    def __init__(self, model_name: str, api_key: Optional[str] = None, endpoint: Optional[str] = None,
                 model_config: Optional[Dict[str, Any]] = None, **kwargs):
        from google import genai

        self.model_name = model_name
        self.api_key = api_key or get_api_key("gemini")
        if not self.api_key:
            raise ValueError("Gemini/Google API key is required.")
        
        self.endpoint = normalize_openai_base_url(endpoint)
        # Bound every request (incl. streams) — previously unbounded, so a
        # stalled Gemini stream could hang the agent forever.
        from google.genai import types
        http_options = types.HttpOptions(timeout=180_000)
        if self.endpoint:
            http_options = types.HttpOptions(base_url=self.endpoint, timeout=180_000)
        self.client = genai.Client(api_key=self.api_key, http_options=http_options)
        self.setup_model_profile(model_config)

    def get_model_name(self) -> str:
        return self.model_name
