# Storage: SQLite, Logs, Media & Cloud (Moved)

The Storage documentation has moved to [`docs/storage/`](../storage/README.md), organized into a landing page, architecture deep dive, and dedicated per-subsystem specification guides:

- **[Storage Overview & Tier Matrix](../storage/README.md)**
- **[Storage Architecture & Internals](../storage/architecture.md)** (`Agent → StorageBridge → StorageManager → DatabaseBackend / MediaBackend / SnapshotWorker`, security utilities, env vars)
- **[SQLite Backend (`SqliteBackend`)](../storage/sqlite-backend.md)** (WAL mode, `:memory:`, schema v2 tables & auto-migration, `RLock` thread safety)
- **[Media Storage & Async Snapshots](../storage/media-and-snapshots.md)** (`LocalMediaBackend`, `MediaInfo`, `FilesystemSnapshotBackend`, `SessionManifest`, `SnapshotWorker` & `pending_syncs` crash recovery)
- **[Execution Logs, Telemetry & Session Restoration](../storage/execution-logs-and-telemetry.md)** (`save_execution_log`, `upsert_telemetry`, `get_telemetry_summary`, `on_commit` hooks, `StorageBridge` auto-restore)
- **[Custom Cloud Backends Guide](../storage/custom-cloud-backends.md)** (9-method `DatabaseBackend`, 4-method `MediaBackend`, registry factories, PostgreSQL & S3 blueprints)
