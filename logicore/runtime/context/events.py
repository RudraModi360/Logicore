"""Context event types and sinks (S0 skeleton)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ContextEvent:
    session_id: str = ""
    stage: str = ""
    action: str = ""
    tokens_before: int | None = None
    tokens_after: int | None = None
    unit_ids: list[str] = field(default_factory=list)
    policy_hash: str = ""
    message: str = ""


class EventSink(Protocol):
    def emit(self, event: ContextEvent) -> None: ...


class NullSink:
    def emit(self, event: ContextEvent) -> None:
        return None


class MemorySink:
    def __init__(self) -> None:
        self.events: list[ContextEvent] = []

    def emit(self, event: ContextEvent) -> None:
        self.events.append(event)

    def clear(self) -> None:
        self.events.clear()


class TelemetrySink:
    def __init__(self, handler) -> None:
        self._handler = handler

    def emit(self, event: ContextEvent) -> None:
        self._handler(event)
        return None
