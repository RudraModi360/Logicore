"""Logicore context subsystem.

Canonical runtime context package after S14 removal of legacy shim imports.
"""

from logicore.runtime.context.manager import (
    ContextEngine,
    ContextManagementResult,
    ContextWindowManager,
    EngineResult,
)
from logicore.runtime.context.compression import (
    CompressionResult,
    CompressionService,
)
from logicore.runtime.context.masking import (
    MaskingResult,
    ToolOutputMaskingService,
)
from logicore.runtime.context.message_pipeline import MessagePipeline
from logicore.runtime.context.prompt_assembler import PromptAssembler
from logicore.runtime.context.token_budget import (
    TokenBudget,
    TokenCategory,
    TokenUsage,
)
from logicore.runtime.context.tool_output_distiller import ToolOutputDistiller
from logicore.runtime.context.token_estimator import (
    MODEL_CONTEXT_WINDOWS,
    TokenEstimator,
    estimate_message_tokens,
    estimate_tokens,
    get_model_context_window,
    get_tiktoken_counter,
)
from logicore.runtime.context.ledger import ContextLedger, Fact
from logicore.runtime.context.store import ContextStore
from logicore.runtime.context.render import (
    ContextContractError,
    build_provider_adapter,
    build_view,
    stable_memory_text,
    validate_view,
    volatile_tail_sections,
)
from logicore.runtime.context.units import Unit, UnitValidationError, build_units, validate_units
from logicore.runtime.context.compat import ContextEngineAdapter, ContextOwnershipAdapter
from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter

__all__ = [
    # Facade
    "ContextEngine",
    "EngineResult",
    # Pipeline
    "ContextWindowManager",
    "ContextManagementResult",
    # Token
    "TokenEstimator",
    "TokenBudget",
    "TokenCategory",
    "TokenUsage",
    # Compression
    "CompressionService",
    "CompressionResult",
    # Masking
    "ToolOutputMaskingService",
    "MaskingResult",
    # Utilities
    "PromptAssembler",
    "MessagePipeline",
    "ToolOutputDistiller",
    # Token estimator utilities
    "MODEL_CONTEXT_WINDOWS",
    "get_model_context_window",
    "get_tiktoken_counter",
    "estimate_tokens",
    "estimate_message_tokens",
    # Units (S4)
    "Unit",
    "UnitValidationError",
    "build_units",
    "validate_units",
    # Ledger / store (S4)
    "ContextLedger",
    "Fact",
    "ContextStore",
    # Render / adapters (S5)
    "ContextContractError",
    "build_provider_adapter",
    "build_view",
    "stable_memory_text",
    "validate_view",
    "volatile_tail_sections",
    # Compat adapters (previously imported but missing from __all__, which
    # also broke the logicore.context_engine barrel re-export).
    "ContextEngineAdapter",
    "ContextOwnershipAdapter",
    "ExperimentContextAdapter",
]
