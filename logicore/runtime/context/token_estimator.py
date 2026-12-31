"""Canonical import path for the shared token-counting utility.

The implementation lives in :mod:`logicore.runtime.token_estimation`.  This
module preserves the historical ``logicore.runtime.context.token_estimator``
import path for callers and for the legacy package.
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
