"""Context factory helpers (S2 wiring façade)."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from logicore.runtime.context.capabilities import ProviderCapabilities, build_model_capabilities, build_provider_capabilities
from logicore.runtime.context.policy import ContextV2Policy
from logicore.runtime.context.policy_resolver import PolicyResolver


def build_context_capabilities(*, provider: Optional[Any], model: Optional[str], model_config: Optional[Dict[str, Any]], policy: Optional[ContextV2Policy]) -> Dict[str, Any]:
    """Return a capability facts dict consumed by the engine/render stages."""
    provider_caps = build_provider_capabilities(provider=provider, provider_kind=getattr(provider, "provider_name", None) if provider is not None else None)
    model_caps = build_model_capabilities(provider=provider, model=model, model_config=model_config, policy=policy)
    return {"provider": provider_caps, "model": model_caps, "resolver": PolicyResolver()}


def build_context_engine(*, policy: ContextV2Policy, services: Optional[Dict[str, Any]] = None, engine_factory: Optional[Callable[..., Any]] = None) -> Any:
    """Return a context engine instance; default wiring is added at S3/S6."""
    raise NotImplementedError("context engine wiring lands at S6")
