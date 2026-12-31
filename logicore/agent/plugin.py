"""Unified plugin protocol for attaching modular subsystems to an Agent.

Any object implementing ``attach_to(agent)`` (and optionally ``detach_from(agent)``
and ``close()``) can be attached via ``agent.use(plugin)`` and detached via
``agent.unuse(plugin)``.

Built-in conforming subsystems include:
- ``logicore.storage.StorageManager`` (and bare ``DatabaseBackend`` / ``MediaBackend``)
- ``logicore.memory.PersistentMemory``
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class AgentPlugin(Protocol):
    """Runtime-checkable contract for modular Agent plugins."""

    def attach_to(self, agent: Any) -> Any:
        """Attach this plugin to ``agent``."""
        ...

    def detach_from(self, agent: Any) -> Any:
        """Detach this plugin from ``agent``."""
        ...
