# Storage Architecture & Internals

Logicore's storage subsystem separates **canonical structured persistence** (`DatabaseBackend`), **binary object storage** (`MediaBackend`), and **optional async JSON manifests** (`SnapshotBackend` + `SnapshotWorker`) behind a single orchestrator (`StorageManager`). `StorageBridge` (`logicore/agent/storage_bridge.py`) integrates `StorageManager` with `Agent` turns without blocking the `asyncio` event loop.

![Logicore Modular 3-Tier Storage Architecture](../assets/storage-architecture.gif)

---

## Full-System Persistence Pipeline

```text
Agent.chat() / Agent.stream_run()
  │  Acquires per-session asyncio.Lock (Agent._session_scope)
  │  On first access to unknown session_id:
  │    StorageBridge.restore_session_from_storage()
  │      → loads messages, metadata, VFS files (MediaBackend), & _execution_log
  │      → applies current agent.default_system_message + preserves summary messages
  ▼
Turn Completes → Agent._persist_session_async()
  │  Runs StorageBridge.persist_session() via asyncio.to_thread() inside asyncio.shield()
  │  (session lock stays held until write finishes — prevents abandoned-write races)
  ▼
StorageBridge (logicore/agent/storage_bridge.py)
  │  1. Hash-dedupes session.files (SHA-256) → uploads only new/changed files to MediaBackend
  │  2. Caps execution log to MAX_PERSISTED_EXECUTION_LOG_ENTRIES (200) → _execution_log
  │  3. Calls StorageManager.save_session(messages, provider, model, metadata)
  │  4. Calls StorageManager.upsert_telemetry(authoritative per-session usage totals)
  ▼
StorageManager (logicore/storage/manager.py)
  │  ├── Tier 1: DatabaseBackend (canonical SQL / Cloud DB)
  │  │     save_messages() + increment_revision() + update_session(context=...) + upsert_telemetry()
  │  ├── Tier 2: MediaBackend (LocalMediaBackend / S3 / GCS)
  │  │     put() → MediaInfo(file_id, path, mime, sha256, size)
  │  ├── Tier 3: SnapshotBackend + Lazy SnapshotWorker (optional)
  │  │     add_pending_sync() → non-blocking queue → full SQL read → atomic session.json + session_v{N}.json
  │  └── on_commit(callback) hooks (dispatched on daemon threads)
```

---

## Supported Backends & Registries

| Registry / Tier | Built-In Name | Class | Module | Detailed Guide |
|---|---|---|---|---|
| Database (`_DATABASE_BACKENDS`) | `"sqlite"` | `SqliteBackend` | `logicore.storage.db.sqlite` | [SQLite Backend](./sqlite-backend.md) |
| Media (`_MEDIA_BACKENDS`) | `"local"` | `LocalMediaBackend` | `logicore.storage.media.local` | [Media & Snapshots](./media-and-snapshots.md) |
| Snapshot | *(built-in)* | `FilesystemSnapshotBackend` | `logicore.storage.snapshot.filesystem` | [Media & Snapshots](./media-and-snapshots.md) |
| Custom Database | User-registered via `register_database_backend()` | `DatabaseBackend` subclass | User module | [Custom Cloud Backends](./custom-cloud-backends.md) |
| Custom Media | User-registered via `register_media_backend()` | `MediaBackend` subclass | User module | [Custom Cloud Backends](./custom-cloud-backends.md) |

---

## `StorageManager` Design Guarantees

1. **Strict `isinstance` validation**: Passing a duck-typed object to `db=`, `media=`, `snapshot=`, `set_db()`, or `set_media()` immediately raises `TypeError` at wiring time instead of failing silently on the first write.
2. **Zero-side-effect `from_backends()`**: `StorageManager.from_backends(db=..., media=..., snapshot=..., auto_initialize=True)` sets `_explicit_backends_only=True` so tiers you omit are never auto-instantiated and no unused local directories or threads are created.
3. **Order-independent symmetric `.use()` / `.unuse()`**: `StorageBridge.attach_storage()` lets you call `agent.use(db).use(media)` or `agent.use(media).use(db)` in any order—both compose into one `StorageManager`. Calling `agent.unuse(db)` clears only the DB tier while keeping Media attached.
4. **Context manager & graceful drain**: `StorageManager` supports `with StorageManager(...) as s:` and `close(drain_timeout=2.0)` (alias `shutdown()`), which waits up to `drain_timeout` for `SnapshotWorker` to drain, stops the worker (`timeout=3.0`), and closes both `db` and `media` backends.
5. **Lazy `SnapshotWorker`**: Even when snapshots are enabled, the background worker thread is not spawned during `initialize()`—it starts lazily on the first write (`save_session`, `update_session`, `save_telemetry`, `upsert_telemetry`, or `enqueue_snapshot`).
6. **Commit hooks (`on_commit`)**: Register `storage.on_commit(lambda session_id: ...)` to trigger non-blocking post-commit notifications (each callback runs in its own daemon thread).

---

## Security & Integrity Utilities (`logicore/storage/utils.py`)

Every built-in filesystem tier enforces identical safety invariants:

| Helper | Guarantee |
|---|---|
| `validate_identifier(value, label)` | Requires `^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$`; rejects `..`, `/`, `\`, NUL bytes, and leading dots. |
| `validate_relative_key(path, label)` | Validates slash-delimited relative keys; rejects absolute paths, backslashes, NUL bytes, `.` and `..` segments. |
| `resolve_under_root(root, relative_path)` | Resolves symlinks via `os.path.realpath` and verifies `os.path.commonpath` stays strictly inside `root`. |
| `atomic_write_text(path, text)` | Writes to a sibling temp file (`tempfile.mkstemp`), flushes + `os.fsync()`, and atomically replaces via `os.replace()`. |
| `sha256_bytes(data)` | Computes hex SHA-256 digests for `MediaInfo` and `StorageBridge` VFS change detection. |
| `guess_extension(mime)` | Maps 16 common MIME types (stripping `; charset=...` params) to file extensions, defaulting to `.bin`. |
| `validate_sqlite_path(url)` | Parses `sqlite:///...`, `:memory:`, POSIX absolute paths, Windows drive paths, and `~`. |

---

## Environment Variables (`StorageConfig.from_env()`)

All storage environment variables flow through `logicore.config.settings.paths`:

| Variable | Default | Effect |
|---|---|---|
| `LOGICORE_STORAGE_ROOT` | `~/.logicore` | Master root directory for `database/`, `snapshots/`, and `assets/`. |
| `LOGICORE_STORAGE_DB_URL` | `sqlite:///<root>/database/logicore.db` | SQLite URL override (`sqlite:///...` or `:memory:`). |
| `LOGICORE_STORAGE_SNAPSHOT_ENABLED` | `true` | Default `SnapshotConfig.enabled` when using `StorageConfig.from_env()`. |
| `LOGICORE_STORAGE_MEDIA_ROOT` | `<root>/assets` | Local media directory override. |

> **Important**: `DatabaseConfig` rejects non-`sqlite:///` URLs (such as `postgresql://`) and `MediaConfig` rejects `s3://` or `gs://` URLs with a `ValueError`. External/cloud stores are always wired by subclassing `DatabaseBackend` or `MediaBackend` and passing them to `StorageManager.from_backends(...)` or `create_storage(...)`.
