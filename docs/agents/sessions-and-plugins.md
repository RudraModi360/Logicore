# Sessions, `RecoveryState` & Custom `AgentPlugin` Guide

This developer guide covers Logicore's per-session state model (`AgentSession` & `RecoveryState`) and the `@runtime_checkable AgentPlugin` protocol for building reusable modular extensions attached via `agent.use(plugin)`.

---

## `AgentSession` & `RecoveryState` (`logicore/agent/session.py`)

Every `session_id` managed by an `Agent` owns an isolated `AgentSession`:

| Attribute | Type | Description |
|---|---|---|
| `session_id` | `str` | Unique identifier (`"default"` unless specified or minted via `new_session=True`). |
| `messages` | `list[dict]` | Full conversation history starting with `{"role": "system", "content": ...}`. |
| `created_at` / `last_activity` | `datetime` | Creation and most recent message timestamps. |
| `metadata` | `dict[str, Any]` | Arbitrary session tags (`metadata["tags"]`) and custom state. |
| `files` | `dict[str, str]` | Virtual filesystem (VFS) mapping filename → content. |
| `corrections_made` | `list[dict]` | Recorded user corrections (`add_correction(correction_type, original, corrected, context)`). |
| `explored_topics` | `list[str]` | Deduplicated list of explored topics (`add_explored_topic(topic)`). |
| `tool_results_history` | `list[dict]` | Truncated (200-char) history of tool executions (`add_tool_result(...)`) for pattern detection. |
| `recovery_state` | `RecoveryState` | Per-turn self-healing flags (reset each turn via `reset_for_turn()`) plus session-level counters (`total_recovery_attempts`, `successful_recoveries`, `failed_recoveries`, `recovery_history`). |

### Managing Sessions on Any `Agent`

```python
# Create tagged sessions
sid = agent.create_session(tags={"user": "u_42", "env": "prod"})
found = agent.get_session_by_tags({"user": "u_42"})

# Inspect active sessions
print(agent.list_sessions())

# Clear history (keeps system prompt by default) or delete completely
agent.clear_session(sid)
agent.delete_session(sid)
```

> **Concurrency guard**: Calling `clear_session(sid)` or `delete_session(sid)` while a turn is actively running on `sid` raises `RuntimeError`.

---

## The `AgentPlugin` Protocol (`logicore/agent/plugin.py`)

`AgentPlugin` is a `@runtime_checkable Protocol` with two required methods and an optional `close()` hook called automatically during `await agent.cleanup()`:

```python
from typing import Any, Protocol, runtime_checkable

@runtime_checkable
class AgentPlugin(Protocol):
    def attach_to(self, agent: Any) -> Any: ...
    def detach_from(self, agent: Any) -> Any: ...
```

### What `agent.use(plugin)` Accepts

1. **Storage tiers**: `StorageManager`, bare `DatabaseBackend`, or bare `MediaBackend` (routed to `attach_storage()`).
2. **Built-in plugins**: `PersistentMemory` (sets `agent._memory = plugin` and injects its frozen index into the system prompt).
3. **Any custom `AgentPlugin`**: Calls `plugin.attach_to(agent)` and tracks it in `agent._plugins` so `agent.unuse(plugin)` calls `plugin.detach_from(agent)` and `await agent.cleanup()` calls `plugin.close()` (off-loop via `asyncio.to_thread`) if present.

---

## Building a Custom `AgentPlugin`

Example: an audit-logging plugin that hooks into `agent.set_callbacks()` on attach, detaches cleanly, and flushes its buffer on `close()`:

```python
from typing import Any, List, Dict


class AuditTrailPlugin:
    """Custom AgentPlugin that records every tool call and flushes on cleanup."""

    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []
        self._agent = None

    def attach_to(self, agent: Any) -> "AuditTrailPlugin":
        self._agent = agent
        agent.set_callbacks(
            on_tool_start=self._on_tool_start,
            on_tool_end=self._on_tool_end,
        )
        return self

    def detach_from(self, agent: Any) -> None:
        if self._agent is agent:
            agent.set_callbacks(on_tool_start=None, on_tool_end=None)
            self._agent = None

    def close(self) -> None:
        """Called off-loop by await agent.cleanup()."""
        # Flush self.records to disk, SIEM, or telemetry sink
        self.records.clear()

    def _on_tool_start(self, session_id: str, name: str, args: dict) -> None:
        self.records.append({"event": "start", "session_id": session_id, "tool": name, "args": args})

    def _on_tool_end(self, session_id: str, name: str, result: Any) -> None:
        self.records.append({"event": "end", "session_id": session_id, "tool": name})
```

### Attaching & Detaching

```python
from logicore import Agent
from logicore.agent.plugin import AgentPlugin

audit = AuditTrailPlugin()
assert isinstance(audit, AgentPlugin)  # @runtime_checkable verification

agent = Agent(provider="ollama", model="qwen3:8b").use(audit)
# ... run turns ...
agent.unuse(audit)     # Optional manual detach
await agent.cleanup()  # Automatically calls audit.close() if still attached
```
