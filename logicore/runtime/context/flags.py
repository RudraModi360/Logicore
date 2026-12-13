"""Runtime flags for the context subsystem (S0 skeleton)."""

from __future__ import annotations

import os
from typing import Any

VALID_MODES = ("active", "shadow", "off")


def context_mode(default: str = "off") -> str:
    """Return the active context mode, validating it."""
    value = os.environ.get("LOGICORE_CONTEXT_MODE", default) or default
    if value not in VALID_MODES:
        return default
    return value


def set_context_mode(mode: str) -> str:
    """Set the process-wide context mode (validated)."""
    if mode not in VALID_MODES:
        raise ValueError(f"invalid context mode: {mode!r}; expected one of {VALID_MODES}")
    os.environ["LOGICORE_CONTEXT_MODE"] = mode
    return mode


def should_use_context(policy_mode: str, flags: Any = None) -> bool:
    """Resolve whether the v2 context path should run (S0 helper)."""
    mode = flags.mode if flags is not None else context_mode()
    return mode in ("active", "shadow")
