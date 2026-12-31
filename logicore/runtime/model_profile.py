"""
logicore.runtime.model_profile.py
Model profiling and tier resolution across heterogeneous providers.

Resolves how large a model's context window is and how aggressively the
runtime should mask/compress for it. Resolution priority:

1. Explicit user ``model_config`` dictionary
2. Known registry lookup (KNOWN_REGISTRY)
3. Name-based heuristic (size / vendor tags in the model name)
4. Sane fallback (standard tier, 64k window) with a runtime notice
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, Literal, Optional

logger = logging.getLogger(__name__)

ModelTier = Literal["small", "standard", "large"]

NOTICE_PREFIX = "[ModelConfig] Notice:"

DEFAULT_TIER: ModelTier = "standard"
DEFAULT_CONTEXT_LENGTH = 64000

TIER_RATIOS: Dict[str, Dict[str, float]] = {
    "small": {"masking_ratio": 0.55, "compression_ratio": 0.75},
    "standard": {"masking_ratio": 0.65, "compression_ratio": 0.80},
    "large": {"masking_ratio": 0.70, "compression_ratio": 0.85},
}

SMALL_CONTEXT_LENGTH = 32768
LARGE_CONTEXT_LENGTH = 200000

SMALL_NAME_TAGS = ("0.5b", "0.8b", "1b", "3b", "7b", "8b", "mini")
LARGE_NAME_TAGS = ("pro", "sonnet", "opus", "large")

TIER_ALIASES: Dict[str, ModelTier] = {
    "small": "small",
    "tiny": "small",
    "medium": "standard",
    "mid": "standard",
    "standard": "standard",
    "big": "large",
    "large": "large",
    "xl": "large",
}

KNOWN_REGISTRY: Dict[str, Dict[str, Any]] = {
    # Small models (<32k or high-budget sensitivity)
    "gpt-4o-mini": {"context_length": 128000, "tier": "small"},
    "claude-3-haiku": {"context_length": 200000, "tier": "small"},
    "llama3:8b": {"context_length": 8192, "tier": "small"},
    "qwen2.5:7b": {"context_length": 32768, "tier": "small"},
    "qwen3.5:0.8b": {"context_length": 32768, "tier": "small"},

    # Standard models (32k - 128k)
    "gemma4:cloud": {"context_length": 128000, "tier": "standard"},
    "gpt-4o": {"context_length": 128000, "tier": "standard"},
    "nemotron-3-ultra:cloud": {"context_length": 128000, "tier": "standard"},

    # Large models (>128k)
    "claude-3-5-sonnet": {"context_length": 200000, "tier": "large"},
    "gemini-1.5-pro": {"context_length": 1000000, "tier": "large"},
    "gemini-1.5-flash": {"context_length": 1000000, "tier": "large"},
    "gemini-2.5-pro": {"context_length": 1000000, "tier": "large"},
    "gemini-2.5-flash": {"context_length": 1000000, "tier": "large"},
}


def normalize_tier(value: Any) -> ModelTier:
    if not isinstance(value, str):
        return DEFAULT_TIER
    return TIER_ALIASES.get(value.strip().lower(), DEFAULT_TIER)


def _name_keys(model_name: str) -> list:
    name = (model_name or "").strip().lower()
    if not name:
        return []
    tail = name.split("/")[-1]
    keys = [name, tail]
    if ":" in tail:
        keys.append(tail.split(":")[0])
    seen = set()
    return [k for k in keys if not (k in seen or seen.add(k))]


def _registry_lookup(model_name: str) -> Optional[Dict[str, Any]]:
    for key in _name_keys(model_name):
        meta = KNOWN_REGISTRY.get(key)
        if meta:
            return meta
    return None


def _window_from_name(model_name: str) -> Optional[int]:
    meta = _registry_lookup(model_name)
    if meta:
        return int(meta["context_length"])
    return None


def _heuristic_tier(model_name: str) -> Optional[ModelTier]:
    for key in _name_keys(model_name):
        if any(tag in key for tag in SMALL_NAME_TAGS):
            return "small"
        if any(tag in key for tag in LARGE_NAME_TAGS):
            return "large"
    return None


@dataclass
class ModelProfile:
    """Resolved capabilities and tuning ratios for one model."""

    tier: ModelTier = DEFAULT_TIER
    context_length: int = DEFAULT_CONTEXT_LENGTH
    masking_ratio: float = 0.60
    compression_ratio: float = 0.80
    model_name: str = ""
    source: str = "fallback"
    model_config: Dict[str, Any] = field(default_factory=dict)

    # Window-derived tuning ratios (all expressed as fractions of the context
    # window unless noted). Overridable via model_config.
    min_prunable_ratio: float = 0.125
    distillation_threshold_ratio: float = 0.10
    distillation_excerpt_divisor: int = 40
    preserve_recent_ratio: float = 0.30
    preserve_recent_count: int = 10
    reserved_response_ratio: float = 0.25
    reserved_response_cap: int = 4096
    hard_limit_margin: float = 0.05
    system_prompt_ratio: float = 0.15
    system_prompt_cap: int = 16000

    # Optional absolute overrides (set via model_config); when set, they
    # replace the ratio-derived value entirely.
    min_prunable_tokens_abs: Optional[int] = None
    distillation_threshold_tokens_abs: Optional[int] = None

    @classmethod
    def _build(
        cls,
        tier: Any,
        context_length: int,
        model_name: str = "",
        source: str = "fallback",
        model_config: Optional[Dict[str, Any]] = None,
    ) -> "ModelProfile":
        tier = normalize_tier(tier)
        ratios = TIER_RATIOS[tier]
        return cls(
            tier=tier,
            context_length=int(context_length),
            masking_ratio=ratios["masking_ratio"],
            compression_ratio=ratios["compression_ratio"],
            model_name=model_name,
            source=source,
            model_config=dict(model_config or {}),
            preserve_recent_count=max(5, min(40, int(context_length) // 4000)),
        )

    @classmethod
    def resolve(
        cls,
        model_name: str,
        model_config: Optional[Dict[str, Any]] = None,
    ) -> "ModelProfile":
        """
        Resolve model profile with priority:
        1. Explicit user model_config dictionary
        2. Known registry lookup
        3. Name-based heuristic
        4. Sane fallback (standard tier, 64k window) with runtime notification
        """
        name = (model_name or "").strip()

        if model_config and isinstance(model_config, dict) and model_config:
            tier = normalize_tier(model_config.get("model_tier", DEFAULT_TIER))
            context_length = model_config.get("context_length")
            if not isinstance(context_length, int) or context_length <= 0:
                context_length = _window_from_name(name) or DEFAULT_CONTEXT_LENGTH
            profile = cls._build(
                tier, context_length, model_name=name,
                source="config", model_config=model_config,
            )
            override_mask = model_config.get("masking_ratio")
            override_comp = model_config.get("compression_ratio")
            if isinstance(override_mask, (int, float)) and 0.0 < float(override_mask) < 1.0:
                profile.masking_ratio = float(override_mask)
            if isinstance(override_comp, (int, float)) and 0.0 < float(override_comp) < 1.0:
                profile.compression_ratio = float(override_comp)

            # Window-derived ratio overrides (model_config wins over tier defaults)
            for key, attr in [
                ("min_prunable_ratio", "min_prunable_ratio"),
                ("distillation_threshold_ratio", "distillation_threshold_ratio"),
                ("distillation_excerpt_divisor", "distillation_excerpt_divisor"),
                ("preserve_recent_ratio", "preserve_recent_ratio"),
                ("reserved_response_ratio", "reserved_response_ratio"),
                ("hard_limit_margin", "hard_limit_margin"),
                ("system_prompt_ratio", "system_prompt_ratio"),
            ]:
                val = model_config.get(key)
                if isinstance(val, (int, float)) and 0.0 < float(val) < 1.0:
                    setattr(profile, attr, float(val))

            # Absolute overrides (model_config wins over ratio-derived defaults)
            for key, attr in [
                ("preserve_recent_count", "preserve_recent_count"),
                ("reserved_response_cap", "reserved_response_cap"),
                ("system_prompt_cap", "system_prompt_cap"),
                ("system_prompt_max_tokens", "system_prompt_cap"),
                ("min_prunable_tokens", "min_prunable_tokens_abs"),
                ("distillation_threshold_tokens", "distillation_threshold_tokens_abs"),
                ("distillation_excerpt_divisor", "distillation_excerpt_divisor"),
                ("hard_limit_margin", None),
            ]:
                if attr is None:
                    continue
                val = model_config.get(key)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                    setattr(profile, attr, int(val))
            return profile

        meta = _registry_lookup(name)
        if meta:
            return cls._build(
                meta["tier"], int(meta["context_length"]),
                model_name=name, source="registry",
            )

        tier = _heuristic_tier(name)
        if tier == "small":
            return cls._build(
                tier, SMALL_CONTEXT_LENGTH, model_name=name, source="heuristic",
            )
        if tier == "large":
            return cls._build(
                tier, LARGE_CONTEXT_LENGTH, model_name=name, source="heuristic",
            )

        logger.info(
            "%s No explicit model_config provided for '%s'. "
            "Defaulting to standard tier (%dk context). "
            "Pass model_config={'context_length': ..., 'model_tier': ...} for custom optimization.",
            NOTICE_PREFIX,
            name,
            DEFAULT_CONTEXT_LENGTH // 1000,
        )
        return cls._build(
            DEFAULT_TIER, DEFAULT_CONTEXT_LENGTH, model_name=name, source="fallback",
        )

    @classmethod
    def from_tier(
        cls,
        tier: Any,
        context_length: Optional[int] = None,
        model_name: str = "",
    ) -> "ModelProfile":
        tier = normalize_tier(tier)
        if context_length is None:
            meta = _registry_lookup(model_name)
            context_length = int(meta["context_length"]) if meta else (
                SMALL_CONTEXT_LENGTH if tier == "small"
                else LARGE_CONTEXT_LENGTH if tier == "large"
                else DEFAULT_CONTEXT_LENGTH
            )
        return cls._build(tier, context_length, model_name=model_name, source="config")

    def compression_threshold_tokens(self) -> int:
        """Tokens at which history summarization should fire for this window."""
        return max(1000, int(self.context_length * self.compression_ratio))

    def protection_threshold_tokens(self) -> int:
        """
        Recent tool-output budget kept verbatim by the masking engine; older
        prunable outputs beyond this are maskable. Derived from the window so
        small models mask sooner in absolute terms.
        """
        return max(1000, int(self.context_length * (1.0 - self.masking_ratio)))

    def min_prunable_tokens(self) -> int:
        if self.min_prunable_tokens_abs is not None:
            return max(500, self.min_prunable_tokens_abs)
        return max(500, int(self.context_length * self.min_prunable_ratio))

    def distillation_threshold_tokens(self) -> int:
        if self.distillation_threshold_tokens_abs is not None:
            return max(500, self.distillation_threshold_tokens_abs)
        return max(500, int(self.context_length * self.distillation_threshold_ratio))

    def distillation_excerpt_chars(self) -> int:
        return max(200, self.context_length // max(1, self.distillation_excerpt_divisor))

    def reserved_response_tokens(self) -> int:
        return min(self.reserved_response_cap,
                   int(self.context_length * self.reserved_response_ratio))

    def hard_limit_tokens(self) -> int:
        return int((self.context_length - self.reserved_response_tokens())
                   * (1.0 - self.hard_limit_margin))

    def system_prompt_max_tokens(self) -> int:
        return min(self.system_prompt_cap,
                   int(self.context_length * self.system_prompt_ratio))

    def apply_to_context(self, context_config: Any) -> Any:
        """Write this profile into a ContextConfig (mutates and returns it)."""
        context_config.max_context_tokens = self.context_length
        context_config.compression_threshold_ratio = self.compression_ratio
        context_config.compression_threshold_tokens = self.compression_threshold_tokens()
        context_config.protection_threshold_tokens = self.protection_threshold_tokens()
        context_config.min_prunable_tokens = self.min_prunable_tokens()
        context_config.distillation_threshold_tokens = self.distillation_threshold_tokens()
        context_config.distillation_excerpt_divisor = self.distillation_excerpt_divisor
        context_config.preserve_recent_ratio = self.preserve_recent_ratio
        context_config.preserve_recent_count = self.preserve_recent_count
        context_config.reserved_response_cap = self.reserved_response_cap
        context_config.reserved_response_ratio = self.reserved_response_ratio
        context_config.hard_limit_margin = self.hard_limit_margin
        context_config.system_prompt_max_tokens = self.system_prompt_max_tokens()
        context_config.system_prompt_max_tokens_ratio = self.system_prompt_ratio
        return context_config

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_name": self.model_name,
            "tier": self.tier,
            "context_length": self.context_length,
            "masking_ratio": self.masking_ratio,
            "compression_ratio": self.compression_ratio,
            "min_prunable_ratio": self.min_prunable_ratio,
            "distillation_threshold_ratio": self.distillation_threshold_ratio,
            "preserve_recent_ratio": self.preserve_recent_ratio,
            "preserve_recent_count": self.preserve_recent_count,
            "reserved_response_ratio": self.reserved_response_ratio,
            "reserved_response_cap": self.reserved_response_cap,
            "hard_limit_margin": self.hard_limit_margin,
            "system_prompt_ratio": self.system_prompt_ratio,
            "system_prompt_cap": self.system_prompt_cap,
            "compression_threshold_tokens": self.compression_threshold_tokens(),
            "protection_threshold_tokens": self.protection_threshold_tokens(),
            "min_prunable_tokens": self.min_prunable_tokens(),
            "distillation_threshold_tokens": self.distillation_threshold_tokens(),
            "hard_limit_tokens": self.hard_limit_tokens(),
            "system_prompt_max_tokens": self.system_prompt_max_tokens(),
            "source": self.source,
            "model_config": dict(self.model_config),
        }
