import logging
from typing import Optional, Dict, Any
from .base import LLMProvider, ProviderCapability
from logicore.config.settings import get_api_key
from logicore.config.env import _raw
from logicore.providers.utils import extract_openai_capabilities

logger = logging.getLogger("logicore.providers.azure")


class AzureProvider(LLMProvider):
    """Thin Azure AI SDK wrapper — config + client only.
    
    Supports:
    1. Azure OpenAI (GPT models)
    2. Azure AI Foundry - Anthropic (Claude models)
    3. Azure AI Inference (Llama, Mistral, Phi via MaaS)
    
    Auto-detects backend type from endpoint/model name.
    All chat/streaming logic handled by AzureGateway in gateway.py.
    """
    provider_name = "azure"
    _capabilities = {
        ProviderCapability.CHAT,
        ProviderCapability.STREAMING,
        ProviderCapability.TOOLS,
        ProviderCapability.VISION,
        ProviderCapability.JSON_MODE,
    }

    MODEL_TYPE_OPENAI = "openai"
    MODEL_TYPE_ANTHROPIC = "anthropic"
    MODEL_TYPE_INFERENCE = "inference"
    MODEL_TYPE_RESPONSES = "responses"

    def __init__(
        self,
        model_name: str,
        api_key: Optional[str] = None,
        endpoint: Optional[str] = None,
        api_version: Optional[str] = None,
        model_type: Optional[str] = None,
        model_config: Optional[Dict[str, Any]] = None,
        **kwargs
    ):
        if not model_name:
            raise ValueError(
                "Azure deployment/model_name is required (for Azure OpenAI this "
                "is the deployment name, sent verbatim as the request model)."
            )
        self.deployment_name = model_name
        self.model_name = model_name
        self.api_key = api_key or get_api_key("azure")
        self.endpoint = (endpoint or _raw("AZURE_ENDPOINT") or _raw("AZURE_OPENAI_ENDPOINT", "")).rstrip("/")
        caps, kwargs = extract_openai_capabilities(kwargs, model_config)
        self.kwargs = kwargs
        # Capability declarations for AzureGateway. `supports_stream_options`
        # None means "derive from api_version" (>= 2023-09-01-preview) there.
        self.supports_stream_options = caps.get("supports_stream_options", None)
        self.supports_tool_choice = caps.get("supports_tool_choice", True)
        self.supports_responses_api = caps.get("supports_responses_api", False)
        if isinstance(caps.get("supports_vision"), bool):
            self.supports_vision = caps["supports_vision"]
        self.max_tokens_param = caps.get("max_tokens_param", "max_tokens")

        if not self.api_key:
            raise ValueError("Azure API key is required. Provide api_key or set AZURE_API_KEY env var.")
        if not self.endpoint:
            raise ValueError("Azure Endpoint is required. Provide endpoint or set AZURE_ENDPOINT env var.")

        self.model_type = self._detect_model_type(model_type, model_name, self.endpoint)
        self.api_version = api_version or self._get_default_api_version()

        self.client = None
        self._init_client()
        self.setup_model_profile(model_config)

        logger.info(f"Initialized Azure {self.model_type} provider for deployment: {self.deployment_name}")

    def _detect_model_type(self, explicit_type: Optional[str], model_name: str, endpoint: str) -> str:
        """Heuristic-based detection of Azure deployment type."""
        if explicit_type:
            return explicit_type.lower()

        endpoint_lower = endpoint.lower()
        model_name_lower = model_name.lower()

        if "/openai/v1/responses" in endpoint_lower or endpoint_lower.endswith("/responses"):
            return self.MODEL_TYPE_RESPONSES
        if "/openai/v1" in endpoint_lower and "openai.azure.com" not in endpoint_lower:
            return self.MODEL_TYPE_RESPONSES
        if "anthropic" in endpoint_lower or "claude" in model_name_lower:
            return self.MODEL_TYPE_ANTHROPIC
        elif "openai.azure.com" in endpoint_lower or "gpt" in model_name_lower:
            return self.MODEL_TYPE_OPENAI
        elif "/models" in endpoint_lower or "inference" in endpoint_lower:
            return self.MODEL_TYPE_INFERENCE

        return self.MODEL_TYPE_OPENAI

    def _get_default_api_version(self) -> str:
        if self.model_type == self.MODEL_TYPE_OPENAI:
            return "2024-10-21"
        elif self.model_type == self.MODEL_TYPE_ANTHROPIC:
            return "2023-06-01"
        return "2024-05-01-preview"

    def _init_client(self):
        """Initialize the underlying SDK client based on self.model_type."""
        if self.model_type == self.MODEL_TYPE_ANTHROPIC:
            try:
                from anthropic import AnthropicFoundry
                base_url = self.endpoint
                if "/v1" in base_url:
                    base_url = base_url.split("/v1")[0]
                base_url = base_url.rstrip("/")
                self.client = AnthropicFoundry(api_key=self.api_key, base_url=base_url, timeout=120.0)
            except ImportError:
                logger.warning("Anthropic SDK not installed. Claude deployments may fail.")

        elif self.model_type == self.MODEL_TYPE_OPENAI:
            try:
                from openai import AzureOpenAI
                base_url = self.endpoint
                if "/openai/" in base_url:
                    base_url = base_url.split("/openai/")[0]
                self.client = AzureOpenAI(
                    api_key=self.api_key,
                    api_version=self.api_version,
                    azure_endpoint=base_url,
                    timeout=120.0,
                )
            except ImportError:
                logger.warning("OpenAI SDK not installed. OpenAI deployments may fail.")

        elif self.model_type == self.MODEL_TYPE_RESPONSES:
            try:
                from openai import OpenAI
                from logicore.providers.utils import normalize_openai_base_url
                base_v1 = normalize_openai_base_url(self.endpoint)
                self.supports_responses_api = True
                self.client = OpenAI(
                    api_key=self.api_key,
                    base_url=base_v1,
                    default_headers={"api-key": self.api_key},
                    timeout=120.0,
                )
                self._responses_client = self.client
            except ImportError:
                logger.warning("OpenAI SDK not installed. Azure Responses deployments may fail.")

        elif self.model_type == self.MODEL_TYPE_INFERENCE:
            try:
                from openai import AzureOpenAI
                base_ep = self.endpoint
                if "/openai/v1" in base_ep:
                    base_ep = base_ep.split("/openai/v1")[0]
                self.client = AzureOpenAI(
                    api_key=self.api_key,
                    api_version=self.api_version,
                    azure_endpoint=base_ep,
                    timeout=120.0,
                )
            except ImportError:
                logger.warning("OpenAI SDK not installed. Inference deployments may fail.")

    def get_model_name(self) -> str:
        return self.deployment_name
