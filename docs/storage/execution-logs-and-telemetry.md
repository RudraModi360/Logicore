# Execution Logs, Telemetry & Session Restoration

When any `DatabaseBackend` is attached to an `Agent`, `StorageBridge` (`logicore/agent/storage_bridge.py`) automatically persists **conversation history**, **bounded execution logs**, **authoritative token/cost telemetry**, and **VFS file references** after every turn—and restores them transparently when a session is resumed across process restarts.

---

## Installation

Built into `logicore.storage`—no extra packages required:

```bash
pip install logicore
```

---

## Configuration Reference

### Execution Log Methods (`StorageManager` & `DatabaseBackend`)

| Method | Signature | Description |
|---|---|---|
| `save_execution_log` | `(session_id: str, entries: List[str], *, max_entries: int = 200) -> None` | Persists the last `max_entries` log lines for `session_id` (`max_entries=0` stores all entries without trimming). |
| `load_execution_log` | `(session_id: str) -> List[str]` | Restores persisted execution log entries as a list of strings (returns `[]` if absent). |

### Telemetry Methods (`StorageManager` & `DatabaseBackend`)

| Method | Signature | Semantics |
|---|---|---|
| `save_telemetry` | `(session_id, input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0, reasoning_tokens=0, tool_calls=0, api_calls=0, estimated_cost_usd=0, cost_status="unknown")` | **Additive** delta update (`existing + new`). `cost_status` promotes `'actual' > 'estimated' > 'unknown'`. |
| `upsert_telemetry` | *(same parameters as `save_telemetry`)* | **Authoritative replace**—overwrites stored totals with current per-session cumulative usage (prevents quadratic double-counting across repeated turn saves). |
| `load_telemetry` | `(session_id: str) -> Optional[Dict[str, Any]]` | Loads raw stored telemetry counters. |
| `get_telemetry_summary` | `(session_id: str) -> Dict[str, Any]` | Computes `total_input` (`input + cache_read + cache_write`), `total_output` (`output + reasoning`), and `total_tokens` safely with `.get(..., 0)` defaults. |

### Commit Hooks (`StorageManager.on_commit`)

| Method | Signature | Description |
|---|---|---|
| `on_commit` | `(callback: Callable[[str], None]) -> None` | Registers a callback invoked on a background daemon thread with `session_id` after every `save_session()`. |

---

## Configuration Parameters & Persistence Internals

### Default Execution Log Storage (`_execution_log`)

- `StorageBridge` enforces `MAX_PERSISTED_EXECUTION_LOG_ENTRIES = 200` on every automatic turn persist.
- By default, `DatabaseBackend.save_execution_log()` stores `_execution_log` inside the session's JSON `context` metadata column—so minimal custom cloud databases inherit execution-log persistence with zero extra schema work.
- Override `save_execution_log()` and `load_execution_log()` on your `DatabaseBackend` subclass if you prefer a dedicated `execution_logs` SQL table or external log sink.

### Automatic Session Restoration (`StorageBridge.restore_session_from_storage`)

When `agent.get_session(session_id)` or `agent.chat(..., session_id=...)` runs for a session not yet in memory:
1. Loads persisted messages via `storage.load_session(session_id)`.
2. **Applies the current agent's `default_system_message`** as message 0 so updated system prompts take effect immediately, while preserving any prior `"Previous Conversation Summary"` system compaction messages.
3. Loads `storage.load_session_metadata(session_id)`:
   - Restores `_vfs_files` from `MediaBackend` into `session.files` (UTF-8 decode with fallback).
   - Restores `_execution_log` into `agent._execution_logs[session_id]`.
   - Merges remaining metadata (`tags`, `last_tool_directory`, etc.) into `session.metadata`.

---

## Synchronous vs. Async Persistence

- **Inside `Agent.chat()` / `Agent.stream_run()`**: Persistence runs asynchronously off the event loop via `asyncio.shield(asyncio.to_thread(self._persist_session, ...))` inside the per-session `asyncio.Lock`. Even if a streaming consumer disconnects mid-turn, the shielded write finishes cleanly before the session lock releases.
- **Direct calls on `StorageManager`**: `save_execution_log()`, `load_execution_log()`, `upsert_telemetry()`, and `get_telemetry_summary()` are synchronous; wrap in `await asyncio.to_thread(...)` if calling them directly from high-concurrency async handlers.

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| Automatic per-turn message & metadata persistence | Supported | Triggered at the end of `Agent.chat()` and `Agent.stream_run()`. |
| Bounded execution log persistence | Supported | Defaults to last `200` entries per session; customizable via `max_entries`. |
| Authoritative cost & token telemetry | Supported | Tracks `input`, `output`, `cache_read`, `cache_write`, `reasoning`, `tool_calls`, `api_calls`, `estimated_cost_usd`, and `cost_status`. |
| Cross-restart VFS file restoration | Supported | SHA-256 hash-deduped on save; restored into `session.files` on load. |
| Post-commit notification hooks | Supported | `storage.on_commit(cb)` runs in daemon threads without blocking saves. |
| Dedicated SQL logs table out-of-the-box | **Unsupported by default** | Stored in `sessions.context["_execution_log"]` by default; override `save_execution_log` / `load_execution_log` for a dedicated table. |

---

## Usage Recipes

### 1. Resuming a Session & Inspecting Execution Logs + Telemetry

```python
import asyncio
from logicore import Agent
from logicore.storage import SqliteBackend, StorageManager

async def main():
    storage = StorageManager.from_backends(db=SqliteBackend("./data/sessions.db"))
    agent = Agent(provider="ollama", model="qwen3:8b").use(storage)

    # Resumes existing session history, metadata, and execution logs automatically
    reply = await agent.chat("What was our codename?", session_id="proj-1")
    print("Reply:", reply)

    print("Telemetry summary:", storage.get_telemetry_summary("proj-1"))
    print("Persisted log lines:", len(storage.load_execution_log("proj-1")))
    await agent.cleanup()

asyncio.run(main())
```

### 2. Post-Commit Hook (`on_commit`) for Real-Time Audit Streaming

```python
from logicore.storage import SqliteBackend, StorageManager

storage = StorageManager.from_backends(db=SqliteBackend("./data/sessions.db"))

def notify_audit_pipeline(session_id: str) -> None:
    summary = storage.get_telemetry_summary(session_id)
    logs = storage.load_execution_log(session_id)
    print(f"[audit] session={session_id} tokens={summary['total_tokens']} log_entries={len(logs)}")

storage.on_commit(notify_audit_pipeline)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Telemetry counters grow quadratically on custom DBs | Custom `DatabaseBackend` uses additive `save_telemetry()` without overriding `upsert_telemetry()`. | Override `upsert_telemetry()` to replace totals atomically instead of adding. |
| `load_execution_log()` returns `[]` after `save_execution_log()` | Session did not exist in the DB yet (default implementation no-ops when `session_exists()` is `False`). | Call `save_session()` or `create_session()` before saving standalone execution logs. |
| Restored session uses a new system prompt instead of the old one | Intentional behavior in `StorageBridge.restore_session_from_storage()`. | The current `agent.default_system_message` is always applied on restore so prompt/tool updates take effect cleanly. |
| Execution logs truncated to 200 entries | Default `MAX_PERSISTED_EXECUTION_LOG_ENTRIES = 200`. | Call `storage.save_execution_log(sid, entries, max_entries=0)` for unbounded storage or override `save_execution_log()` to stream into an external log store. |
