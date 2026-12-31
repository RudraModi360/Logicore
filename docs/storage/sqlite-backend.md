# SQLite Backend (`SqliteBackend`)

`SqliteBackend` (`logicore.storage.db.sqlite`) is Logicore's built-in, zero-dependency `DatabaseBackend` implementation. It stores sessions, JSON message histories, metadata, execution logs, token/cost telemetry, and snapshot crash-recovery markers in a local WAL-mode SQLite file (or in-memory `:memory:` database).

---

## Installation

Uses Python's built-in `sqlite3` module—no additional packages required:

```bash
pip install logicore
```

---

## Configuration Reference

### Constructor Parameters (`SqliteBackend.__init__`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `db_path` | `str \| Path` | *(required)* | Path to the `.db` / `.sqlite` file (parent directories are created automatically on `initialize()`), or `":memory:"` for an ephemeral in-memory database. |

### Config Classes (`DatabaseConfig` & `StorageConfig`)

| Class / Field | Type | Default | Description |
|---|---|---|---|
| `DatabaseConfig.url` | `str` | `sqlite:///<storage_root>/database/logicore.db` | Accepts `sqlite:///...`, `sqlite:///:memory:`, or a plain filesystem path (coerced to `sqlite:///`). Rejects non-SQLite schemes (`postgresql://`, etc.) with `ValueError`. |
| `StorageManager.from_backends(db=..., auto_initialize=True)` | factory | `auto_initialize=True` | Initializes only the supplied `SqliteBackend` without creating media or snapshot folders. |
| `create_storage(root=..., db=..., enable_snapshot_sync=False)` | helper | `enable_snapshot_sync=False` | Creates `<root>/database/logicore.db` and `<root>/assets/`. |

### Environment Variables

| Variable | Default | Effect |
|---|---|---|
| `LOGICORE_STORAGE_ROOT` | `~/.logicore` | Base directory when using `StorageConfig.from_env()`. |
| `LOGICORE_STORAGE_DB_URL` | `sqlite:///<root>/database/logicore.db` | SQLite URL override read by `StorageConfig.from_env()`. |

---

## Configuration Parameters & Schema Internals

### SQLite Connection & Concurrency Tuning

On `initialize()`, `SqliteBackend` configures:
- **`sqlite3.connect(target, check_same_thread=False)`** with `sqlite3.Row` row factory.
- **`threading.RLock()`** (`self._lock`) serializing all connection operations safely across threads (`Agent._persist_session_async`, `SnapshotWorker`, and caller threads).
- **`PRAGMA busy_timeout=5000`** (5-second lock wait before raising `OperationalError`).
- **`PRAGMA journal_mode=WAL`** (enabled for file-backed databases; skipped for `:memory:`).
- **`PRAGMA foreign_keys=ON`** (enforces `ON DELETE CASCADE` from `sessions` to `session_telemetry`).

### Database Schema (`CURRENT_SCHEMA_VERSION = 2`)

| Table | Primary Key | Columns | Purpose |
|---|---|---|---|
| `schema_version` | `version INTEGER` | `version`, `applied_at` | Tracks applied migrations (auto-migrates v1 → v2 by adding `estimated_cost_usd` and `cost_status` to `session_telemetry`). |
| `sessions` | `session_id TEXT` | `session_id`, `session_messages` *(JSON)*, `snapshot_path`, `created_at`, `updated_at`, `description`, `has_attachments` *(0/1)*, `provider`, `model`, `revision` *(starts at 1)*, `context` *(JSON metadata + `_execution_log` + `_vfs_files`)* | Canonical session state. Indexed by `idx_sessions_updated ON sessions(updated_at DESC)`. |
| `session_telemetry` | `session_id TEXT` *(FK → `sessions` CASCADE)* | `session_id`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `tool_calls`, `api_calls`, `estimated_cost_usd`, `cost_status` | Stores additive (`save_telemetry`) or authoritative (`upsert_telemetry`) session counters. |
| `pending_syncs` | `session_id TEXT` | `session_id`, `enqueued_at` | Crash-recovery journal for `SnapshotWorker`. |

---

## Synchronous vs. Async Execution

`SqliteBackend` exposes a **synchronous** API protected by `threading.RLock()`.

> **If you are calling from an `async def` web server or coroutine:** `Agent.chat()` and `Agent.stream_run()` automatically run persistence off the event loop via `asyncio.shield(asyncio.to_thread(self._persist_session, ...))` while holding the per-session lock. If calling `storage.save_session(...)` directly inside an async route handler under heavy load, wrap the call with `await asyncio.to_thread(...)`.

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| Local file persistence (WAL mode) | Supported | Creates parent directories automatically; `busy_timeout=5000ms`. |
| In-memory testing (`":memory:"`) | Supported | Keeps single persistent connection alive until `close()`. |
| Thread-safe concurrent access | Supported | Serialized via `threading.RLock` + `check_same_thread=False`. |
| Automatic schema v1 → v2 migration | Supported | Runs idempotently inside `initialize()`. |
| Execution log & metadata persistence | Supported | Stored inside `sessions.context` JSON via `DatabaseBackend` defaults (`max_entries=200`). |
| Additive & authoritative telemetry | Supported | `save_telemetry()` adds deltas; `upsert_telemetry()` replaces totals atomically. |
| Non-SQLite URLs in `DatabaseConfig` | **Unsupported** | Passing `postgresql://` or `mysql://` raises `ValueError`; subclass `DatabaseBackend` instead (see [Custom Cloud Backends](./custom-cloud-backends.md)). |
| Multi-server / distributed writes | **Unsupported** | SQLite is single-host; use a custom cloud `DatabaseBackend` for multi-node deployments. |

---

## Usage Recipes

### 1. File-Backed SQLite with an `Agent`

```python
import asyncio
from logicore import Agent
from logicore.storage import SqliteBackend, StorageManager

async def main():
    storage = StorageManager.from_backends(db=SqliteBackend("./data/logicore.db"))
    agent = Agent(provider="ollama", model="qwen3:8b").use(storage)

    await agent.chat("Track sprint goal: ship v1.1 docs.", session_id="sprint-1")

    print("Schema version:", storage.get_schema_version())
    print("Sessions:", storage.list_sessions(limit=10))
    await agent.cleanup()

asyncio.run(main())
```

### 2. Zero-Disk In-Memory SQLite for Unit Tests

```python
from logicore.storage import SqliteBackend, StorageManager

with StorageManager.from_backends(db=SqliteBackend(":memory:")) as storage:
    storage.save_session(
        "test-1",
        messages=[{"role": "user", "content": "ping"}],
        provider="ollama",
        model="qwen3:8b",
        metadata={"tags": {"env": "ci"}},
    )
    assert storage.session_exists("test-1")
    assert storage.load_session_metadata("test-1") == {"tags": {"env": "ci"}}
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ValueError: Unsupported database URL ...` | Passed a non-SQLite URL to `DatabaseConfig(url=...)`. | Subclass `DatabaseBackend` and pass it to `StorageManager.from_backends(db=...)`. |
| `RuntimeError: Database not initialized` | Called `save_session()` on a `StorageManager` created with `auto_initialize=False` or media-only. | Call `storage.initialize()` or pass a `db=` backend to `StorageManager.from_backends(db=...)`. |
| `sqlite3.OperationalError: database is locked` | Another external process holds a long write lock beyond `5000ms`. | Keep transactions short, avoid opening the `.db` file in write-locked external viewers during runs, or move to a client/server `DatabaseBackend`. |
| Data disappears after `storage.close()` | Used `SqliteBackend(":memory:")`. | Pass a file path like `SqliteBackend("./data/sessions.db")` for durable persistence. |
