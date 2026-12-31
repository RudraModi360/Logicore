"""
RuntimeConfig: Centralized configuration for the agentic runtime.

This module consolidates all thresholds previously scattered across the codebase:
- logicore/agents/agent.py: max_iterations=40, 36000 chars prompt cap, 12000 chars tool result
- logicore/context_engine: context window management with masking/compression/truncation
- logicore/agents/agent.py: 1s retry delay, HTTP timeout 20s
- And 8+ other hardcoded values

All values are configurable via:
1. Environment variables in ``.env`` (highest priority)
2. Default values (lowest priority)

Usage:
    from logicore.runtime.config import RuntimeConfig
    
    # Use defaults
    config = RuntimeConfig()
    
    # Override specific values
    config = RuntimeConfig(
        max_turns=60,
        loop_detection=LoopDetectionConfig(tool_threshold=3)
    )
    
    # Load from environment/TOML
    config = RuntimeConfig.from_settings()
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional
from enum import Enum

# All environment access flows through the single config gateway.
from logicore.config.env import _raw



def _get_canonical_model_windows() -> Dict[str, int]:
    """Get model context windows from the canonical source."""
    from logicore.runtime.context.token_estimator import MODEL_CONTEXT_WINDOWS
    return dict(MODEL_CONTEXT_WINDOWS)


class RecoveryEscalationLevel(Enum):
    """Escalation levels for loop recovery."""
    GUIDANCE = 1      # Inject "try a different approach" message
    TOOL_COOLDOWN = 2 # Temporarily disable the repeated tool
    TERMINATE = 3     # Stop execution with explanation


@dataclass
class LoopDetectionConfig:
    """Configuration for loop detection subsystem."""
    
    # Enable/disable loop detection
    enabled: bool = True
    
    # Consecutive identical tool call threshold (gemini-cli default: 5)
    tool_call_threshold: int = 5
    
    # Content chunk repetition threshold (gemini-cli default: 10)
    content_repetition_threshold: int = 10
    
    # Content chunk size for repetition analysis (gemini-cli default: 50)
    content_chunk_size: int = 50
    
    # Max history length for content analysis (gemini-cli default: 5000)
    max_content_history: int = 5000
    
    # LLM-based loop check: activate after N turns (gemini-cli default: 30)
    llm_check_after_turns: int = 20  # Lower for Logicore's shorter contexts
    
    # LLM-based loop check interval (turns between checks)
    llm_check_interval: int = 10
    
    # Min/max LLM check intervals (dynamic adjustment based on confidence)
    llm_check_min_interval: int = 5
    llm_check_max_interval: int = 15
    
    # LLM confidence threshold for loop detection (0.0-1.0)
    llm_confidence_threshold: float = 0.9
    
    # Stagnant state detection: no progress for N turns
    stagnant_turns_threshold: int = 5
    
    # Tool result similarity threshold for embedding-based detection (0.0-1.0)
    result_similarity_threshold: float = 0.95
    
    # Use LLM-based semantic loop detection as fallback
    use_llm_fallback: bool = True
    
    # Recovery escalation policy
    escalation_levels: List[RecoveryEscalationLevel] = field(
        default_factory=lambda: [
            RecoveryEscalationLevel.GUIDANCE,
            RecoveryEscalationLevel.TOOL_COOLDOWN,
            RecoveryEscalationLevel.TERMINATE,
        ]
    )
    
    # Max recovery attempts before escalation
    max_recovery_attempts_per_level: int = 2


@dataclass
class ContextConfig:
    """Configuration for context window management."""
    
    # Maximum context window tokens (model-specific override available)
    max_context_tokens: int = 128000
    
    # Compression threshold as ratio of model context window (0.0-1.0)
    # e.g., 0.8 = compress when context reaches 80% of model's limit
    compression_threshold_ratio: float = 0.8
    
    # Fallback absolute token threshold (if model context unknown)
    compression_threshold_tokens: int = 100000
    
    # Fraction of history to preserve during compression (0.0-1.0)
    preserve_recent_ratio: float = 0.3
    
    # Number of recent messages to always preserve
    preserve_recent_count: int = 10
    
    # Tool output masking: protect recent N tokens from pruning
    protection_threshold_tokens: int = 20000
    
    # Tool output masking: trigger pruning when prunable tokens exceed N
    min_prunable_tokens: int = 10000

    # Tool output masking: tools whose outputs are never masked (history backstop;
    # the distiller keeps its own config-driven exempt set - insertion-time and
    # history-time stages have different semantics)
    masking_exempt_tools: List[str] = field(
        default_factory=lambda: ["ask_user", "human_feedback", "get_user_input", "confirm"]
    )

    # Reserved tokens reserved for model response generation
    reserved_response_cap: int = 4096
    reserved_response_ratio: float = 0.25

    # Hard limit safety margin: enforced prompt cap = (window - reserve) * (1 - margin)
    hard_limit_margin: float = 0.05

    # Protect the most recent turn from masking
    protect_latest_turn: bool = True
    
    # Max token budget for function responses in preserved history
    function_response_token_budget: int = 50000
    
    # Tool output distillation: summarize/offload outputs larger than N tokens.
    # The distiller runs at the smaller of this absolute cap and the
    # window-scaled threshold (window // 10, min 500 tokens).
    distillation_threshold_tokens: int = 8000

    # Window-relative excerpt divisor for distilled stubs (chars = window // divisor).
    distillation_excerpt_divisor: int = 40

    # Tool output distillation: tools whose results are never distilled
    # (insertion-time stage). read_file must pass so the agent sees the value
    # it just fetched; masking (history backstop) keeps its own separate set.
    distill_exempt_tools: List[str] = field(
        default_factory=lambda: ["read_file", "ask_user", "human_feedback", "get_user_input", "confirm"]
    )

    # System prompt max tokens (truncate if exceeded). Token-based cap so the
    # framework measures the same unit the LLM counts, eliminating the
    # char-vs-token mismatch that caused premature 40k "token" truncation.
    # Expressed as a fraction of the model context window (see
    # system_prompt_max_tokens_ratio) with a sane absolute floor.
    system_prompt_max_tokens: int = 16000

    # Fraction of the model context window the system prompt may occupy.
    system_prompt_max_tokens_ratio: float = 0.15

    # Backwards-compat alias: char-based capping was removed. Retained so
    # external readers/serializers that expect the old key do not break.
    @property
    def system_prompt_max_chars(self) -> int:
        return self.system_prompt_max_tokens


@dataclass
class ToolConfig:
    """Configuration for tool execution."""
    
    # Max tool output characters to include in context
    max_output_chars: int = 12000
    
    # Max tool output tokens (for token-based truncation)
    max_output_tokens: int = 3000
    
    # Tool result cache TTL in seconds (0 = no caching)
    cache_ttl_seconds: int = 300
    
    # Tool execution timeout in seconds
    execution_timeout_seconds: int = 300
    
    # Default cooldown period after loop detection (seconds)
    default_cooldown_seconds: int = 30
    
    # Enable execution deduplication
    enable_deduplication: bool = True
    
    # Deduplication window (consider duplicate if same call within N seconds)
    dedup_window_seconds: int = 5
    
    # --- Layer 1: Persistent Result Cache ---
    result_cache_max_entries: int = 500
    result_cache_ttl_seconds: int = 600
    
    # --- Layer 3: File State Cache ---
    file_cache_max_entries: int = 100
    file_cache_max_bytes: int = 25 * 1024 * 1024  # 25MB


@dataclass 
class RetryConfig:
    """Configuration for retry behavior."""
    
    # Max retry attempts for LLM calls
    max_attempts: int = 3
    
    # Base delay for exponential backoff (milliseconds)
    base_delay_ms: int = 1000
    
    # Use exponential backoff (vs linear)
    use_exponential_backoff: bool = True
    
    # Max delay cap (milliseconds)
    max_delay_ms: int = 30000
    
    # Jitter factor (0.0-1.0) to add randomness
    jitter_factor: float = 0.1
    
    # Retry on these error patterns (case-insensitive)
    retryable_patterns: List[str] = field(
        default_factory=lambda: [
            "empty",
            "tool calls",
            "model output must contain",
            "output text or tool calls",
            "unexpected",
            "internal server error",
            "status code: -1",
            "status code: 500",
            "status code: 502",
            "status code: 503",
            "timeout",
            "connection",
        ]
    )


@dataclass
class TelemetryConfig:
    """Configuration for telemetry and observability."""
    
    # Enable telemetry collection
    enabled: bool = True


from logicore.runtime.reasoning.config import ReasoningConfig, ReasoningLevel


@dataclass
class PlannerConfig:
    """Configuration for plan mode subsystem."""
    
    # Enable plan mode
    enabled: bool = True
    
    # Require approval for plans
    require_approval: bool = True
    
    # Auto-enter plan mode for complex tasks
    auto_plan_threshold: int = 5  # Number of steps that trigger auto-plan
    
    # Storage directory for plans (resolved through logicore.config)
    storage_dir: str = field(default_factory=lambda: str(_default_plans_dir()))


def _default_plans_dir() -> str:
    from logicore.config.settings import settings
    return str(settings.paths.plans_dir)


@dataclass
class RuntimeConfig:
    """
    Master configuration for the agentic runtime.
    
    Consolidates all thresholds previously hardcoded across the codebase.
    All values can be overridden via environment variables in ``.env``.
    """
    
    # Maximum turns per chat session
    max_turns: int = 40
    
    # Maximum message history length (prevent unbounded growth)
    max_history_messages: int = 100
    
    # HTTP request timeout (seconds)
    http_timeout_seconds: float = 20.0
    
    # Enable debug logging
    debug: bool = False
    
    # Sub-configurations
    loop_detection: LoopDetectionConfig = field(default_factory=LoopDetectionConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    tool: ToolConfig = field(default_factory=ToolConfig)
    retry: RetryConfig = field(default_factory=RetryConfig)
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    reasoning: ReasoningConfig = field(default_factory=ReasoningConfig)
    planner: PlannerConfig = field(default_factory=PlannerConfig)

    
    # Model-specific context windows (canonical source: context_engine.token_estimator)
    model_context_windows: Dict[str, int] = field(default_factory=lambda: _get_canonical_model_windows())

    # Active ModelProfile (Plan 01). Set via apply_model_profile(); when present
    # it overrides the generic window lookups so context management adapts to
    # the specific model this runtime was built for.
    model_profile: Optional[Any] = None

    def apply_model_profile(self, profile: Any) -> Any:
        """Store the ModelProfile and write its ratios/windows into self.context."""
        self.model_profile = profile
        if profile is not None:
            profile.apply_to_context(self.context)
        return profile

    def get_model_context_window(self, model_name: str, provider=None) -> int:
        """Get context window size for a model, with fallback to default."""
        if self.model_profile is not None:
            return int(self.model_profile.context_length)
        from logicore.runtime.context.token_estimator import get_model_context_window
        return get_model_context_window(model_name, provider)
    
    def get_compression_threshold_for_model(self, model_name: str, provider=None) -> int:
        """Calculate compression threshold based on model's context window."""
        context_window = self.get_model_context_window(model_name, provider)
        threshold = int(context_window * self.context.compression_threshold_ratio)
        return max(threshold, 1000)  # Minimum 1000 tokens
    
    @classmethod
    def from_settings(cls) -> "RuntimeConfig":
        """
        Load configuration from logicore settings and environment.
        
        Uses the new centralized settings from logicore.config.settings,
        with environment variable overrides still supported.
        
        Priority: Environment > Settings (TOML/defaults) > Hardcoded defaults
        """
        from logicore.config.settings import settings

        def get_env_int(key: str, default: int) -> int:
            val = _raw(key)
            if val:
                try:
                    return int(val)
                except ValueError:
                    logger.debug("Ignored exception in logicore/runtime/config.py:%d", 368, exc_info=True)
            return default

        def get_env_float(key: str, default: float) -> float:
            val = _raw(key)
            if val:
                try:
                    return float(val)
                except ValueError:
                    logger.debug("Ignored exception in logicore/runtime/config.py:%d", 377, exc_info=True)
            return default

        def get_env_bool(key: str, default: bool) -> bool:
            val = _raw(key)
            if val:
                return val.lower() in ("true", "1", "yes", "on")
            return default

        def get_env_list(key: str, default: List[str]) -> List[str]:
            val = _raw(key)
            if val:
                return [t.strip() for t in val.split(",") if t.strip()]
            return default
        
        # Map settings fields to RuntimeConfig
        return cls(
            max_turns=get_env_int("LOGICORE_MAX_TURNS", getattr(settings, "RUNTIME_MAX_TURNS", settings.MAX_ITERATIONS)),
            max_history_messages=get_env_int("LOGICORE_MAX_HISTORY", getattr(settings, "CONTEXT_MAX_HISTORY_MESSAGES", 100)),
            http_timeout_seconds=get_env_float("LOGICORE_HTTP_TIMEOUT", getattr(settings, "RUNTIME_DEFAULT_TIMEOUT_MS", 30000) / 1000),
            debug=get_env_bool("LOGICORE_DEBUG", settings.DEBUG),
            loop_detection=LoopDetectionConfig(
                enabled=get_env_bool("LOGICORE_LOOP_DETECTION_ENABLED", getattr(settings, "LOOP_DETECTION_ENABLED", True)),
                tool_call_threshold=get_env_int("LOGICORE_LOOP_TOOL_THRESHOLD", getattr(settings, "LOOP_TOOL_THRESHOLD", 5)),
                content_repetition_threshold=get_env_int("LOGICORE_LOOP_CONTENT_THRESHOLD", getattr(settings, "LOOP_CONTENT_THRESHOLD", 10)),
                llm_check_after_turns=get_env_int("LOGICORE_LOOP_LLM_CHECK_AFTER", 20),
                use_llm_fallback=get_env_bool("LOGICORE_LOOP_LLM_FALLBACK", getattr(settings, "LOOP_LLM_FALLBACK", True)),
            ),
            context=ContextConfig(
                max_context_tokens=get_env_int("LOGICORE_CONTEXT_MAX_TOKENS", getattr(settings, "CONTEXT_MAX_TOKENS", 128000)),
                compression_threshold_ratio=get_env_float("LOGICORE_COMPRESSION_RATIO", getattr(settings, "CONTEXT_COMPRESS_THRESHOLD", 0.85)),
                compression_threshold_tokens=get_env_int("LOGICORE_COMPRESSION_TOKENS", 100000),
                protection_threshold_tokens=get_env_int("LOGICORE_PROTECTION_TOKENS", 20000),
                min_prunable_tokens=get_env_int("LOGICORE_MIN_PRUNABLE_TOKENS", getattr(settings, "CONTEXT_TOOL_OUTPUT_MASK_THRESHOLD", 10000)),
                reserved_response_cap=get_env_int("LOGICORE_RESERVED_RESPONSE_CAP", 4096),
                reserved_response_ratio=get_env_float("LOGICORE_RESERVED_RESPONSE_RATIO", 0.25),
                masking_exempt_tools=get_env_list(
                    "LOGICORE_MASKING_EXEMPT_TOOLS",
                    ["ask_user", "human_feedback", "get_user_input", "confirm"],
                ),
                distill_exempt_tools=get_env_list(
                    "LOGICORE_DISTILL_EXEMPT_TOOLS",
                    ["read_file", "ask_user", "human_feedback", "get_user_input", "confirm"],
                ),
                hard_limit_margin=get_env_float("LOGICORE_HARD_LIMIT_MARGIN", 0.05),
            ),
            tool=ToolConfig(
                max_output_chars=get_env_int("LOGICORE_TOOL_MAX_OUTPUT", 12000),
                cache_ttl_seconds=get_env_int("LOGICORE_TOOL_CACHE_TTL", 300),
                execution_timeout_seconds=get_env_int("LOGICORE_TOOL_TIMEOUT", getattr(settings, "TOOL_EXECUTION_TIMEOUT", 60)),
                default_cooldown_seconds=get_env_int("LOGICORE_TOOL_COOLDOWN", getattr(settings, "TOOL_DEFAULT_COOLDOWN", 60)),
                enable_deduplication=get_env_bool("LOGICORE_TOOL_DEDUP", getattr(settings, "TOOL_ENABLE_DEDUPLICATION", True)),
                result_cache_max_entries=get_env_int("LOGICORE_DEDUP_RESULT_CACHE_MAX", getattr(settings, "TOOL_DEDUP_RESULT_CACHE_MAX", 500)),
                result_cache_ttl_seconds=get_env_int("LOGICORE_DEDUP_RESULT_CACHE_TTL", getattr(settings, "TOOL_DEDUP_RESULT_CACHE_TTL", 600)),
                file_cache_max_entries=get_env_int("LOGICORE_DEDUP_FILE_CACHE_MAX", getattr(settings, "TOOL_DEDUP_FILE_CACHE_MAX", 100)),
                file_cache_max_bytes=get_env_int("LOGICORE_DEDUP_FILE_CACHE_MAX_BYTES", getattr(settings, "TOOL_DEDUP_FILE_CACHE_MAX_BYTES", 25 * 1024 * 1024)),
            ),
            retry=RetryConfig(
                max_attempts=get_env_int("LOGICORE_RETRY_MAX_ATTEMPTS", getattr(settings, "RETRY_MAX_ATTEMPTS", 3)),
                base_delay_ms=get_env_int("LOGICORE_RETRY_BASE_DELAY", getattr(settings, "RETRY_BASE_DELAY_MS", 500)),
                use_exponential_backoff=get_env_bool("LOGICORE_RETRY_EXPONENTIAL", getattr(settings, "RETRY_EXPONENTIAL_BACKOFF", True)),
            ),
            telemetry=TelemetryConfig(
                enabled=get_env_bool("LOGICORE_TELEMETRY_ENABLED", getattr(settings, "TELEMETRY_ENABLED", True)),
            ),
        )
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize configuration to dictionary."""
        return {
            "max_turns": self.max_turns,
            "max_history_messages": self.max_history_messages,
            "http_timeout_seconds": self.http_timeout_seconds,
            "debug": self.debug,
            "model_profile": self.model_profile.to_dict() if self.model_profile is not None else None,
            "loop_detection": {
                "enabled": self.loop_detection.enabled,
                "tool_call_threshold": self.loop_detection.tool_call_threshold,
                "content_repetition_threshold": self.loop_detection.content_repetition_threshold,
                "llm_check_after_turns": self.loop_detection.llm_check_after_turns,
                "llm_check_interval": self.loop_detection.llm_check_interval,
                "llm_confidence_threshold": self.loop_detection.llm_confidence_threshold,
                "stagnant_turns_threshold": self.loop_detection.stagnant_turns_threshold,
            },
            "context": {
                "max_context_tokens": self.context.max_context_tokens,
                "compression_threshold_ratio": self.context.compression_threshold_ratio,
                "compression_threshold_tokens": self.context.compression_threshold_tokens,
                "preserve_recent_ratio": self.context.preserve_recent_ratio,
                "preserve_recent_count": self.context.preserve_recent_count,
                "protection_threshold_tokens": self.context.protection_threshold_tokens,
                "min_prunable_tokens": self.context.min_prunable_tokens,
                "masking_exempt_tools": self.context.masking_exempt_tools,
                "distill_exempt_tools": self.context.distill_exempt_tools,
                "reserved_response_cap": self.context.reserved_response_cap,
                "reserved_response_ratio": self.context.reserved_response_ratio,
                "hard_limit_margin": self.context.hard_limit_margin,
                "system_prompt_max_tokens": self.context.system_prompt_max_tokens,
                "system_prompt_max_tokens_ratio": self.context.system_prompt_max_tokens_ratio,
            },
            "tool": {
                "max_output_chars": self.tool.max_output_chars,
                "max_output_tokens": self.tool.max_output_tokens,
                "cache_ttl_seconds": self.tool.cache_ttl_seconds,
                "execution_timeout_seconds": self.tool.execution_timeout_seconds,
            },
            "retry": {
                "max_attempts": self.retry.max_attempts,
                "base_delay_ms": self.retry.base_delay_ms,
                "use_exponential_backoff": self.retry.use_exponential_backoff,
                "max_delay_ms": self.retry.max_delay_ms,
            },
            "telemetry": {
                "enabled": self.telemetry.enabled,
            },
        }
