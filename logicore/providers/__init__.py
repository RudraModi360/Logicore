from .base import LLMProvider, ProviderCapability
from .factory import create_provider, register_provider, get_provider_names
from logicore.gateway.gateway import (
    ProviderGateway, 
    NormalizedMessage, 
    get_gateway_for_provider,
    ResilientGateway,
    get_resilient_gateway,
)
from .availability import (
    ModelAvailabilityService,
    HealthState,
    FailureCategory,
    ProviderHealth,
    AvailabilityConfig,
)
from .policies import (
    RetryPolicy,
    RetryAttempt,
    RetryIterator,
    FallbackResolver,
    with_retry,
    DEFAULT_RETRY_POLICY,
    AGGRESSIVE_RETRY_POLICY,
    CONSERVATIVE_RETRY_POLICY,
    NO_RETRY_POLICY,
)

_LAZY_PROVIDERS = {
    "OllamaProvider": ".ollama_provider",
    "GroqProvider": ".groq_provider",
    "GeminiProvider": ".gemini_provider",
    "AzureProvider": ".azure_provider",
    "OpenAIProvider": ".openai_provider",
    "CustomProvider": ".custom_provider",
}


def __getattr__(name: str):
    module_path = _LAZY_PROVIDERS.get(name)
    if module_path is not None:
        import importlib
        mod = importlib.import_module(module_path, __name__)
        val = getattr(mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    # Providers
    "OllamaProvider",
    "GroqProvider",
    "GeminiProvider",
    "AzureProvider",
    "OpenAIProvider",
    "CustomProvider",
    "LLMProvider",
    "ProviderCapability",
    # Factory
    "create_provider",
    "register_provider",
    "get_provider_names",
    # Gateway
    "ProviderGateway",
    "NormalizedMessage",
    "get_gateway_for_provider",
    "ResilientGateway",
    "get_resilient_gateway",
    # Availability
    "ModelAvailabilityService",
    "HealthState",
    "FailureCategory",
    "ProviderHealth",
    "AvailabilityConfig",
    # Policies
    "RetryPolicy",
    "RetryAttempt",
    "RetryIterator",
    "FallbackResolver",
    "with_retry",
    "DEFAULT_RETRY_POLICY",
    "AGGRESSIVE_RETRY_POLICY",
    "CONSERVATIVE_RETRY_POLICY",
    "NO_RETRY_POLICY",
]
