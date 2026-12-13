"""Context capability descriptors and registry inputs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class ProviderCapabilities:
    kind: str
    system_mode: str = "single_first"
    system_role: str = "system"
    tool_call_style: str = "openai"
    supports_multiple_system: bool = False
    coerce_tool_role: bool = False
    drop_empty_content: bool = True
    developer_role: bool = False
    tool_schema_multiplier: float = 1.0
    image_token_model: str = "fixed"


@dataclass(frozen=True)
class ModelCapabilities:
    model_id: str
    provider_kind: str
    tier: str
    context_window: int
    max_output_tokens: Optional[int]
    tokenizer: str
    supports_tools: bool


def build_model_capabilities(
    *,
    provider: Optional[Any] = None,
    model: Optional[str] = None,
    model_config: Optional[Dict[str, Any]] = None,
    policy: Optional[Any] = None,
) -> ModelCapabilities:
    """Build model capability facts from provider/model/config/policy.

    Capability inputs are facts, not behavior decisions; stages must read the
    resolved policy for thresholds.
    """
    provider_kind = getattr(provider, "provider_name", None) or (model_config or {}).get("provider_kind") or "openai"
    model_id = model or getattr(provider, "model_name", "default") or "default"
    window = None
    max_output_tokens = None
    tokenizer = "auto"
    supports_tools = True
    if model_config:
        maybe_window = model_config.get("context_length")
        if isinstance(maybe_window, int) and maybe_window > 0:
            window = maybe_window
        max_output_tokens = model_config.get("max_output_tokens") or None
        tokenizer = model_config.get("tokenizer") or "auto"
        supports_tools = bool(model_config.get("supports_tools", True))
    if window is None:
        window = 128_000
    return ModelCapabilities(
        model_id=str(model_id),
        provider_kind=str(provider_kind),
        tier=str((model_config or {}).get("model_tier") or "standard"),
        context_window=int(window),
        max_output_tokens=max_output_tokens,
        tokenizer=str(tokenizer),
        supports_tools=bool(supports_tools),
    )


def build_provider_capabilities(provider: Optional[Any] = None, provider_kind: Optional[str] = None) -> ProviderCapabilities:
    """Build provider capability facts; OpenAI-compatible defaults."""
    kind = str(provider_kind or (getattr(provider, "provider_name", None) or "openai")).lower()
    if provider is None:
        return ProviderCapabilities(kind=kind)
    system_mode = getattr(provider, "context_system_mode", None) or "single_first"
    tool_call_style = getattr(provider, "context_tool_call_style", None) or "openai"
    return ProviderCapabilities(
        kind=kind,
        system_mode=str(system_mode),
        tool_call_style=str(tool_call_style),
        supports_multiple_system=bool(getattr(provider, "context_supports_multiple_system", False)),
        coerce_tool_role=bool(getattr(provider, "context_coerce_tool_role", False)),
        drop_empty_content=bool(getattr(provider, "context_drop_empty_content", True)),
        developer_role=bool(getattr(provider, "context_developer_role", False)),
        tool_schema_multiplier=float(getattr(provider, "context_tool_schema_multiplier", 1.0)),
        image_token_model=str(getattr(provider, "context_image_token_model", "fixed")),
    )
