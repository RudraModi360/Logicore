"""Logicore context subsystem (Gen 3 Experiment Context + shared utilities)."""

from logicore.runtime.context.compat import ContextEngineAdapter
from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter
from logicore.runtime.context.prompt_assembler import PromptAssembler
from logicore.runtime.context.token_estimator import (
    MODEL_CONTEXT_WINDOWS,
    TokenEstimator,
    estimate_message_tokens,
    estimate_tokens,
    get_model_context_window,
    get_tiktoken_counter,
)

__all__ = [
    # Gen 3 Adapters
    "ContextEngineAdapter",
    "ExperimentContextAdapter",
    # Shared Utilities
    "PromptAssembler",
    "TokenEstimator",
    "MODEL_CONTEXT_WINDOWS",
    "get_model_context_window",
    "get_tiktoken_counter",
    "estimate_tokens",
    "estimate_message_tokens",
]
