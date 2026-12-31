"""
Logicore Runtime: Production-Grade Agentic Execution Architecture

This package provides the core runtime components for bounded, observable,
and recoverable agent execution. Inspired by gemini-cli architecture patterns.

Components:
- RuntimeConfig: Centralized configuration (no hardcoded thresholds)
- ModelProfile: Model config & context profiling (tier/window/ratios per model)
- ContextEngineAdapter / ExperimentContextAdapter: Three-plane context management & compaction
- HookSystem: Lifecycle hooks for model calls and tool execution
- Reasoning: Configurable reasoning levels and thinking budgets
- Planner: Plan-before-execute workflow with approval gates
"""

from logicore.runtime.config import (
    RuntimeConfig, 
    LoopDetectionConfig, 
    ContextConfig, 
    ToolConfig, 
    RetryConfig, 
    TelemetryConfig,
    PlannerConfig,
)
from logicore.runtime.model_profile import ModelProfile, ModelTier
from logicore.runtime.context import ContextEngineAdapter, ExperimentContextAdapter

# New modules for complex reasoning and planning
from logicore.runtime.reasoning import (
    ReasoningLevel,
    ReasoningConfig,
    ReasoningController,
    REASONING_PRESETS,
    get_reasoning_system_prompt_addon,
)
from logicore.runtime.planner import (
    PlanService,
    Plan,
    PlanStep,
    PlanStatus,
    StepStatus,
)

# Hooks system for execution lifecycle customization
from logicore.runtime.hooks import (
    HookSystem,
    HookPoint,
    HookAction,
    HookContext,
    HookResult,
    HookRegistration,
    get_default_hook_system,
    set_default_hook_system,
)

# Thought parsing for reasoning analysis
from logicore.runtime.reasoning import (
    ThoughtParser,
    ThoughtAnalysis,
    ParsedThought,
    ThoughtType,
    parse_thoughts,
)

__all__ = [
    # Config
    "RuntimeConfig",
    "LoopDetectionConfig", 
    "ContextConfig",
    "ToolConfig",
    "RetryConfig",
    "TelemetryConfig",
    "ReasoningConfig",
    "PlannerConfig",
    # Model profiling
    "ModelProfile",
    "ModelTier",
    # Context
    "ContextEngineAdapter",
    "ExperimentContextAdapter",
    # Reasoning
    "ReasoningLevel",
    "ReasoningConfig",
    "ReasoningController",
    "REASONING_PRESETS",
    "get_reasoning_system_prompt_addon",
    # Thought Parsing
    "ThoughtParser",
    "ThoughtAnalysis",
    "ParsedThought",
    "ThoughtType",
    "parse_thoughts",
    # Hooks
    "HookSystem",
    "HookPoint",
    "HookAction",
    "HookContext",
    "HookResult",
    "HookRegistration",
    "get_default_hook_system",
    "set_default_hook_system",
    # Planner
    "PlanService",
    "Plan",
    "PlanStep",
    "PlanStatus",
    "StepStatus",
]
