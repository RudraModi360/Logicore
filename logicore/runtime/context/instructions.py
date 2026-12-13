"""Context v2 instructions: typed hints replacing ad-hoc system-message hints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

INSTRUCTION_KINDS = ("correction", "retry", "routing", "operational", "reasoning", "retrieval", "safety", "other")
INSTRUCTION_SCOPES = ("step", "turn", "session")


@dataclass(frozen=True)
class Instruction:
    id: str
    kind: str
    text: str
    scope: str = "turn"
    source: str = "agent"
    priority: int = 0
    created_at: float = 0.0
    expires_at: Optional[float] = None
    dedupe_key: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "text": self.text,
            "scope": self.scope,
            "source": self.source,
            "priority": self.priority,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "dedupe_key": self.dedupe_key,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "Instruction":
        data = data or {}
        return cls(
            id=str(data.get("id") or ""),
            kind=str(data.get("kind") or "other"),
            text=str(data.get("text") or ""),
            scope=str(data.get("scope") or "turn"),
            source=str(data.get("source") or "agent"),
            priority=int(data.get("priority") or 0),
            created_at=float(data.get("created_at") or 0.0),
            expires_at=None if data.get("expires_at") is None else float(data.get("expires_at")),
            dedupe_key=data.get("dedupe_key"),
        )


def rank_instructions(items: List[Instruction], priority_order: Optional[List[str]] = None) -> List[Instruction]:
    """Return instructions sorted by priority (and kind priority order)."""
    order = priority_order or ["safety", "correction", "retry", "routing", "operational", "reasoning", "retrieval", "other"]
    def key(item: Instruction):
        kind_rank = order.index(item.kind) if item.kind in order else len(order)
        return kind_rank, -int(item.priority)
    return sorted(items, key=key)
