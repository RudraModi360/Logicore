"""Context v2 mirror: observer that copies legacy writes into a shadow store."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from logicore.runtime.context.store import ContextStore


class MirrorStore:
    """Shadow copy of legacy context writes; never read by production before S11."""

    def __init__(self, shadow_store: Optional[Any] = None) -> None:
        self.shadow_store = shadow_store or ContextStore()
        self.messages: List[Dict[str, Any]] = []
        self.enabled: bool = True

    def observe(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        observed = [dict(m) for m in (messages or []) if isinstance(m, dict)]
        if self.enabled:
            self.messages.extend(observed)
            for message in observed:
                self.shadow_store.append_raw(message)
        return observed

    def transcript(self) -> List[Dict[str, Any]]:
        return [dict(m) for m in self.messages]

    def clear(self) -> None:
        self.messages = []
        self.shadow_store.reset()
