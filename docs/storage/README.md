# Storage: SQLite, Logs, Media & Cloud

Logicore's storage subsystem (`logicore.storage`) is **100% opt-in and modular**. Until you attach a storage backend via `agent.use(...)` or `agent.attach_storage(...)`, Logicore performs zero database writes, creates zero local directories, and spawns zero background threads.

---

## Supported Storage Tiers & Backends

| Tier | Built-In Implementation | Abstract Interface | Required Methods (Custom) | Documentation |
|---|---|---|---|---|
| **Database** *(canonical source of truth)* | `SqliteBackend` *(WAL-mode SQLite + `:memory:`)* | `DatabaseBackend` | **9** core methods *(14 optional helpers with safe defaults)* | [sqlite-backend.md](./sqlite-backend.md) |
| **Media** *(binary attachments & VFS files)* | `LocalMediaBackend` *(atomic, traversal-safe)* | `MediaBackend` | **4** core methods (`put`, `get`, `delete`, `exists`) | [media-and-snapshots.md](./media-and-snapshots.md) |
| **Snapshots** *(optional async JSON manifests)* | `FilesystemSnapshotBackend` + `SnapshotWorker` | `SnapshotBackend` | **6** methods | [media-and-snapshots.md](./media-and-snapshots.md) |
| **Execution Logs & Telemetry** | Built into `DatabaseBackend` + `StorageBridge` | `DatabaseBackend` | **0** extra *(override `save_execution_log` / `upsert_telemetry` if needed)* | [execution-logs-and-telemetry.md](./execution-logs-and-telemetry.md) |
| **Custom Cloud Stores** *(Postgres, Supabase, S3, GCS, Mongo, etc.)* | User subclasses + registry factories | `DatabaseBackend` / `MediaBackend` | 9 (DB) / 4 (Media) | [custom-cloud-backends.md](./custom-cloud-backends.md) |

---

## Architecture & Internals

Read **[Storage Architecture & Internals](./architecture.md)** for the full 3-tier persistence pipeline (`Agent → StorageBridge → StorageManager → DatabaseBackend / MediaBackend / SnapshotWorker`), symmetric `.use()` / `.unuse()` wiring, strict `isinstance` validation, `on_commit` callbacks, path-traversal safety utilities, and environment variables.

---

## Detailed Guides

- **[SQLite Backend (`SqliteBackend`)](./sqlite-backend.md)** — WAL-mode SQLite, `:memory:` testing, schema v2 tables & auto-migrations, thread safety (`RLock`), and `DatabaseConfig`.
- **[Media & Async Snapshots (`LocalMediaBackend`, `FilesystemSnapshotBackend`, `SnapshotWorker`)](./media-and-snapshots.md)** — Atomic binary attachments, `MediaInfo`, versioned `SessionManifest` snapshots (`max_versions=10`), lazy `SnapshotWorker`, and `pending_syncs` crash recovery.
- **[Execution Logs, Telemetry & Session Restoration](./execution-logs-and-telemetry.md)** — Bounded execution logs (`max_entries=200`), additive `save_telemetry()` vs. authoritative `upsert_telemetry()`, `get_telemetry_summary()`, VFS hash-deduped sync, and `StorageBridge` auto-restore.
- **[Custom Cloud Backends Guide](./custom-cloud-backends.md)** — Subclassing `DatabaseBackend` (9 methods) and `MediaBackend` (4 methods), registering factories (`register_database_backend` / `register_media_backend`), and PostgreSQL + S3 blueprints.

---

## Quickstart & Composition Summary

### 1. Explicit Modular Wiring (`StorageManager.from_backends`)

Composes **only** the tiers you pass—never creates unused directories or background threads:

```python
import asyncio
from logicore import Agent
from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager

async def main():
    storage = StorageManager.from_backends(
        db=SqliteBackend("./data/sessions.db"),
        media=LocalMediaBackend("./data/media"),
    )

    agent = Agent(provider="ollama", model="qwen3:8b").use(storage)
    await agent.chat("Project codename is Project Aurora.", session_id="proj-1")

    print("Sessions:", storage.list_sessions())
    print("Telemetry:", storage.get_telemetry_summary("proj-1"))
    print("Execution Log:", storage.load_execution_log("proj-1"))

    await agent.cleanup()

asyncio.run(main())
```

### 2. Order-Independent Tier Attachment (`.use()` / `.unuse()`)

Attach bare `DatabaseBackend` and `MediaBackend` instances directly—Logicore composes them into a single `StorageManager` automatically:

```python
from logicore import Agent
from logicore.storage import SqliteBackend, LocalMediaBackend

db = SqliteBackend("./sessions.db")
media = LocalMediaBackend("./media")

agent = Agent(provider="gemini", model="gemini-2.5-flash").use(db).use(media)

# Detach only the DB tier while keeping Media attached:
agent.unuse(db)
```

### 3. One-Line Helper (`create_storage`)

```python
from logicore.storage import create_storage

# Creates ./my_store/database/logicore.db and ./my_store/assets/
storage = create_storage(root="./my_store", enable_snapshot_sync=False)
agent = Agent(provider="ollama", model="qwen3:8b").use(storage)
```

---

## Connecting Your Own Cloud Database or Object Store

Need PostgreSQL, Supabase, MongoDB, DynamoDB, AWS S3, GCS, or Cloudflare R2? See **[Custom Cloud Backends Guide](./custom-cloud-backends.md)**.
