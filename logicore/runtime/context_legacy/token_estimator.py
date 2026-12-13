"""Compatibility shim for the shared token-counting utility.

The implementation now lives in :mod:`logicore.runtime.token_estimation` so
that both the legacy package and the new context package can use one copy
without a circular dependency.

This module is deleted together with the rest of ``context_legacy`` at S14.
"""

from logicore.runtime.token_estimation import (
    MODEL_CONTEXT_WINDOWS,
    TokenEstimator,
    estimate_message_tokens,
    estimate_tokens,
    get_model_context_window,
    get_tiktoken_counter,
)

__all__ = [
    "TokenEstimator",
    "MODEL_CONTEXT_WINDOWS",
    "get_model_context_window",
    "get_tiktoken_counter",
    "estimate_tokens",
    "estimate_message_tokens",
]
