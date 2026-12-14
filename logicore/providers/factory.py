"""
ProviderFactory: Extracted provider creation logic from Agent.

Centralizes provider instantiation and makes it extensible.
"""

from typing import Optional, Dict, Type
import logging

from logicore.providers.base import LLMProvider
from logicore.providers.utils import is_official_openai_endpoint

logger = logging.getLogger(__name__)

# Provider registry - maps provider names to their classes
_PROVIDER_REGISTRY: Dict[str, Type[LLMProvider]] = {}


def register_provider(name: str, provider_class: Type[LLMProvider]):
    """Register a custom provider class."""
    _PROVIDER_REGISTRY[name.lower()] = provider_class


def get_provider_names():
    """Get list of all registered provider names."""
    return list(_PROVIDER_REGISTRY.keys())


# Explicit aliases for generic OpenAI-compatible endpoints. These all route
# to CustomProvider; the endpoint's served model id is always required
# (no silent substitution), and endpoint capabilities default OFF in the
# gateway until declared (see providers.utils).
_OPENAI_COMPATIBLE_ALIASES = {
    "openai-compatible",
    "openai_compatible",
    "openai-compat",
    "compatible",
}

# Well-known compatible endpoints usable by alias alone (endpoint may still
# be overridden explicitly).
_COMPATIBLE_DEFAULT_ENDPOINTS = {
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "nim": "https://integrate.api.nvidia.com/v1",
    "nvidia-nim": "https://integrate.api.nvidia.com/v1",
    "llama-cpp": "http://127.0.0.1:8080/v1",
    "llamacpp": "http://127.0.0.1:8080/v1",
    "llama.cpp": "http://127.0.0.1:8080/v1",
    "vllm": "http://localhost:8000/v1",
    "lm-studio": "http://localhost:1234/v1",
    "lm_studio": "http://localhost:1234/v1",
}


def create_provider(
    provider_name: str,
    model: Optional[str] = None,
    api_key: Optional[str] = None,
    endpoint: Optional[str] = None,
    model_config: Optional[Dict] = None,
    base_url: Optional[str] = None,
    **kwargs,
) -> LLMProvider:
    """
    Factory method to create providers from strings.

    The returned provider instance will be wrapped by a ProviderGateway.

    Supported providers:
    - ollama: Local Ollama models
    - groq: Groq API
    - gemini: Google Gemini
    - azure: Azure OpenAI
    - openai: OpenAI API, or any OpenAI-compatible endpoint when
      ``endpoint`` is given (then ``model`` — the exact served id — is
      required; there is no default-model substitution)
    - custom: Custom provider with endpoint
    - openai-compatible / nvidia / llama-cpp / vllm / lm-studio: explicit
      aliases for generic OpenAI-compatible endpoints (CustomProvider)

    ``endpoint`` and ``base_url`` are aliases (endpoint wins). Extra
    ``**kwargs`` are forwarded to the provider constructor; recognized
    capability declarations (``supports_stream_options``,
    ``supports_tool_choice``, ``supports_responses_api``,
    ``max_tokens_param``) may also be carried in ``model_config`` and are
    consumed by the providers, never forwarded to SDK clients.

    ``model_config`` (optional dict: context_length / model_tier /
    masking_ratio / compression_ratio) is attached to the provider's
    ModelProfile so even a bare LLM connection carries its window config.

    To add a new provider:
    1. Create the provider class in logicore/providers/
    2. Register it: register_provider("myprovider", MyProvider)
    3. Or add it to the _PROVIDER_REGISTRY below
    """
    provider_name = (provider_name or "").strip().lower()
    endpoint = endpoint or base_url

    # Check custom registry first
    if provider_name in _PROVIDER_REGISTRY:
        cls = _PROVIDER_REGISTRY[provider_name]
        reg_kwargs: Dict = {"model_name": model}
        if api_key:
            reg_kwargs["api_key"] = api_key
        if endpoint:
            reg_kwargs["endpoint"] = endpoint
        if model_config is not None:
            reg_kwargs["model_config"] = model_config
        reg_kwargs.update(kwargs)
        return cls(**reg_kwargs)

    # Generic OpenAI-compatible endpoints (explicit names, no guessing).
    if provider_name in _OPENAI_COMPATIBLE_ALIASES or provider_name in _COMPATIBLE_DEFAULT_ENDPOINTS:
        from logicore.providers.custom_provider import CustomProvider

        resolved_endpoint = endpoint or _COMPATIBLE_DEFAULT_ENDPOINTS.get(provider_name)
        return CustomProvider(
            model_name=model,
            api_key=api_key,
            endpoint=resolved_endpoint,
            model_config=model_config,
            **kwargs,
        )

    # Built-in providers
    if provider_name == "ollama":
        from logicore.providers.ollama_provider import OllamaProvider
        return OllamaProvider(model_name=model or "gpt-oss:20b-cloud", endpoint=endpoint, model_config=model_config, **kwargs)

    elif provider_name == "groq":
        from logicore.providers.groq_provider import GroqProvider
        return GroqProvider(model_name=model or "llama-3.3-70b-versatile", api_key=api_key, endpoint=endpoint, model_config=model_config, **kwargs)

    elif provider_name == "gemini":
        from logicore.providers.gemini_provider import GeminiProvider
        return GeminiProvider(model_name=model or "gemini-pro", api_key=api_key, endpoint=endpoint, model_config=model_config, **kwargs)

    elif provider_name == "azure":
        from logicore.providers.azure_provider import AzureProvider
        if not model:
            raise ValueError(
                "Azure provider requires a model/deployment name. Pass "
                "model=<deployment-or-model> explicitly; there is no default."
            )
        return AzureProvider(model_name=model, api_key=api_key, endpoint=endpoint, model_config=model_config, **kwargs)

    elif provider_name == "openai":
        from logicore.providers.openai_provider import OpenAIProvider

        if endpoint and not is_official_openai_endpoint(endpoint) and not model:
            raise ValueError(
                "provider='openai' with a custom endpoint requires an explicit "
                "model id (the exact id the endpoint serves). Refusing to "
                "silently substitute a default model for a foreign endpoint."
            )
        return OpenAIProvider(model_name=model or "gpt-4", api_key=api_key, endpoint=endpoint, model_config=model_config, **kwargs)

    elif provider_name == "custom":
        from logicore.providers.custom_provider import CustomProvider
        return CustomProvider(model_name=model, api_key=api_key, endpoint=endpoint, model_config=model_config, **kwargs)

    else:
        supported = list(_PROVIDER_REGISTRY.keys()) + [
            "ollama", "groq", "gemini", "azure", "openai", "custom",
            "openai-compatible", "nvidia", "llama-cpp", "vllm", "lm-studio",
        ]
        raise ValueError(f"Unknown provider: {provider_name}. Supported: {supported}")
