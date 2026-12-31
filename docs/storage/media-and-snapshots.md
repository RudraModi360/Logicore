# Media Storage & Async Snapshots

Logicore separates **binary attachments / VFS files** (`LocalMediaBackend`) from **optional versioned JSON session snapshots** (`FilesystemSnapshotBackend` + `SnapshotWorker`). Both tiers are traversal-safe, use atomic filesystem writes (`fsync` + `os.replace`), and remain completely inactive until configured.

---

## Installation

Uses Python's standard library—no extra packages required:

```bash
pip install logicore
```

---

## Configuration Reference

### `LocalMediaBackend` (`logicore.storage.media.local`)

| Parameter / Method | Signature | Description |
|---|---|---|
| `__init__` | `(root: str \| Path)` | Root directory for stored files (`~` expanded). Files are written to `{root}/{session_id}/{file_id}{ext}`. |
| `put` | `(session_id, file_id, data: bytes, mime="application/octet-stream") -> MediaInfo` | Atomically writes bytes via `.{filename}.tmp` + `fsync` + `os.replace` and returns `MediaInfo`. |
| `get` | `(path: str) -> Optional[bytes]` | Reads file bytes by validated relative key (returns `None` if missing or symlink). |
| `delete` | `(path: str) -> bool` | Deletes a validated relative key (`True` if deleted, `False` if absent). |
| `exists` | `(path: str) -> bool` | Returns `True` if file exists under `root` and is not a symlink. |
| `get_path` | `(session_id, file_id) -> Path` | Searches `{root}/{session_id}` for any non-symlink matching `file_id` stem (falls back to `{file_id}.bin`). |

### `MediaInfo` Dataclass (`logicore.storage.media.base`)

| Field | Type | Description |
|---|---|---|
| `file_id` | `str` | Validated file identifier. |
| `path` | `str` | Relative storage key (e.g., `"s1/chart.png"`) or cloud object key. |
| `mime` | `str` | MIME type string. |
| `sha256` | `str` | Hex-encoded SHA-256 content hash. |
| `size` | `int` | Byte length of the stored payload. |

### `FilesystemSnapshotBackend` & `SnapshotWorker`

| Class / Parameter | Type | Default | Description |
|---|---|---|---|
| `FilesystemSnapshotBackend(root, max_versions=10)` | `str \| Path`, `int` | `max_versions=10` | Writes `{root}/{session_id}/session.json` (latest) and `session_v{N}.json` (pruned to newest `max_versions`, minimum `1`). |
| `SnapshotWorker(db, snapshot, max_retries=3, retry_delay=1.0)` | worker | `3`, `1.0s` | Daemon background thread with linear retry backoff (`retry_delay * attempt`), `pending_syncs` crash recovery, and `atexit` drain (`timeout=2.0s`). |
| `MediaConfig.max_file_size` | `int` | `104857600` *(100 MiB)* | Configured max file size limit on `MediaConfig`. |
| `SnapshotConfig.enabled` | `bool` | `True` *(in `StorageConfig`)* / `False` *(in `create_storage`)* | Toggles background snapshot sync. |

### Environment Variables

| Variable | Default | Effect |
|---|---|---|
| `LOGICORE_STORAGE_ROOT` | `~/.logicore` | Base directory for `assets/` and `snapshots/`. |
| `LOGICORE_STORAGE_MEDIA_ROOT` | `<root>/assets` | Override directory for `LocalMediaBackend`. |
| `LOGICORE_STORAGE_SNAPSHOT_ENABLED` | `true` | Controls `SnapshotConfig.enabled` in `StorageConfig.from_env()`. |

---

## Configuration Parameters & Manifest Schema

### `SessionManifest` & `AttachmentRef` (`logicore.storage.snapshot.manifest`)

Each snapshot file (`session.json` and `session_v{N}.json`) serializes a complete, self-contained `SessionManifest` (stateless full overwrite—never partial JSON patches):

```json
{
  "session_id": "proj-1",
  "messages": [],
  "provider": "ollama",
  "model": "qwen3:8b",
  "description": "",
  "revision": 3,
  "context": "{\"tags\": {\"env\": \"prod\"}}",
  "has_attachments": true,
  "attachments": [
    {"file_id": "report", "path": "proj-1/report.pdf", "mime": "application/pdf", "sha256": "...", "size": 42100}
  ],
  "telemetry": {
    "input_tokens": 1200,
    "output_tokens": 350,
    "cache_read_tokens": 0,
    "cache_write_tokens": 0,
    "reasoning_tokens": 80,
    "tool_calls": 2,
    "api_calls": 2,
    "total_tokens": 1630
  },
  "created_at": "...",
  "updated_at": "...",
  "synced_at": "..."
}
```

### MIME Extension Mapping (`guess_extension`)

`LocalMediaBackend` maps 16 MIME types (`.png`, `.jpg`, `.gif`, `.webp`, `.svg`, `.pdf`, `.txt`, `.csv`, `.json`, `.md`, `.html`, `.css`, `.js`, `.zip`, `.bin`) and strips MIME parameters such as `; charset=utf-8`.

---

## Synchronous vs. Asynchronous Snapshot Sync

`StorageManager` supports both non-blocking background syncing and synchronous snapshots:

> **If you do not want a background thread (e.g., short-lived scripts or serverless functions):** omit `snapshot=` in `StorageManager.from_backends(db=..., media=...)`, or pass `enable_snapshot_sync=False` and call `storage.sync_snapshot(session_id)` manually when needed.

### Asynchronous Queue (`SnapshotWorker`)

- Automatically triggered on `save_session()`, `update_session()`, `save_telemetry()`, and `upsert_telemetry()` when snapshots are enabled.
- Writes `session_id` to `pending_syncs` before queuing; deletes from `pending_syncs` after writing `session.json` and updating `sessions.snapshot_path`.
- On restart after a crash, `SnapshotWorker._recover_pending_syncs()` replays any remaining rows in `pending_syncs`.
- Inspect or block via `storage.get_worker_status()` (`{"running": bool, "pending": int}`) and `storage.wait_snapshots(timeout=30.0)`.

### Synchronous Snapshot (`sync_snapshot`)

```python
storage.sync_snapshot("proj-1")
manifest = storage.load_snapshot("proj-1")
```

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| Atomic local binary writes | Supported | Temp file + `os.fsync()` + `os.replace()`. |
| Path-traversal & symlink defense | Supported | `validate_identifier()` + `resolve_under_root()`; symlinks are ignored/rejected on `get()` and `exists()`. |
| SHA-256 VFS change deduplication | Supported | `StorageBridge` hashes `session.files` and only uploads new or modified files. |
| Versioned JSON snapshots & rollback inspection | Supported | `FilesystemSnapshotBackend.list_versions(session_id)` and `load_version(session_id, revision)`. |
| Crash-safe async snapshot recovery | Supported | Backed by `DatabaseBackend.add_pending_sync()` / `get_pending_syncs()` / `remove_pending_sync()`. |
| Cloud URLs (`s3://`, `gs://`) in `MediaConfig` | **Unsupported** | Raises `ValueError`; subclass `MediaBackend` instead (see [Custom Cloud Backends](./custom-cloud-backends.md)). |
| Symlinked files inside media/snapshot roots | **Unsupported** | Rejected intentionally to prevent root-escape attacks. |

---

## Usage Recipes

### 1. Saving & Reading Binary Attachments Directly

```python
from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager

storage = StorageManager.from_backends(
    db=SqliteBackend("./data/sessions.db"),
    media=LocalMediaBackend("./data/media"),
)

info = storage.save_attachment(
    session_id="proj-1",
    file_id="architecture_notes",
    data=b"# Architecture Notes\n...",
    mime="text/markdown",
)
print(info.path, info.sha256, info.size)

raw_bytes = storage.load_attachment(info.path)
storage.delete_attachment(info.path)
storage.close()
```

### 2. Versioned Snapshots & Historical Revision Inspection

```python
from logicore.storage import (
    SqliteBackend,
    FilesystemSnapshotBackend,
    StorageManager,
)

snap = FilesystemSnapshotBackend("./data/snapshots", max_versions=15)
storage = StorageManager.from_backends(
    db=SqliteBackend("./data/sessions.db"),
    snapshot=snap,
)

storage.save_session("proj-1", [{"role": "user", "content": "v1"}], model="qwen3:8b")
storage.save_session("proj-1", [{"role": "user", "content": "v2"}], model="qwen3:8b")

storage.wait_snapshots(timeout=10.0)
print("Worker:", storage.get_worker_status())
print("Versions:", snap.list_versions("proj-1"))
print("Rev 2:", snap.load_version("proj-1", revision=2))

storage.close()
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ValueError: Invalid session_id / file_id` | Identifier contains `/`, `\`, `..`, spaces, or starts with `.`. | Use `[A-Za-z0-9][A-Za-z0-9._-]{0,199}` (max 200 chars). |
| `RuntimeError: Media backend not initialized` | Called `save_attachment()` when no `MediaBackend` was attached. | Pass `media=LocalMediaBackend(...)` to `StorageManager.from_backends(...)` or call `storage.set_media(...)`. |
| `load_snapshot()` returns `None` immediately after `save_session()` | Async `SnapshotWorker` has not finished flushing the queue yet. | Call `storage.wait_snapshots(timeout=10.0)` or use `storage.sync_snapshot(session_id)`. |
| `ValueError: Unsupported media root 's3://...'` | Passed a cloud URI to `MediaConfig`. | Implement a `MediaBackend` subclass and pass it via `StorageManager.from_backends(media=...)`. |
