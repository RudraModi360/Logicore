# Custom Cloud Backends Guide

Logicore ships with local-only built-in backends (`SqliteBackend`, `LocalMediaBackend`, `FilesystemSnapshotBackend`) and cleanly decouples cloud persistence behind minimal abstract interfaces. You can connect **PostgreSQL, Supabase, MongoDB, DynamoDB, Firestore, AWS S3, Cloudflare R2, Google Cloud Storage, or Azure Blob** by subclassing:

- **`DatabaseBackend`** — **9 abstract methods** (14 optional helpers have safe defaults).
- **`MediaBackend`** — **4 abstract methods** (`put`, `get`, `delete`, `exists`).
- **`SnapshotBackend`** *(optional)* — **6 abstract methods**.

---

## Installation

Install whichever client SDK your cloud provider uses (no Logicore extra required):

```bash
# Examples:
pip install psycopg        # PostgreSQL / Supabase / Neon
pip install boto3          # AWS S3 / Cloudflare R2 / MinIO
pip install pymongo        # MongoDB
pip install google-cloud-storage  # GCS
```

---

## `DatabaseBackend` Contract (`logicore.storage.db.base`)

### 9 Required Abstract Methods

| Method | Signature | Notes |
|---|---|---|
| `create_session` | `(session_id, provider="", model="", description="") -> None` | Idempotent insert (`ON CONFLICT DO NOTHING` recommended). |
| `session_exists` | `(session_id) -> bool` | Returns `True` if session record exists. |
| `save_messages` | `(session_id, messages: List[Dict[str, Any]]) -> None` | Serializes and stores the full messages list. |
| `load_messages` | `(session_id) -> Optional[List[Dict[str, Any]]]` | Returns `None` if session not found. |
| `update_session` | `(session_id, description=None, provider=None, model=None, has_attachments=None, snapshot_path=None, context=None) -> None` | Updates only non-`None` fields. |
| `list_sessions` | `(limit=50) -> List[Dict[str, Any]]` | Ordered by most recently updated. |
| `delete_session` | `(session_id) -> bool` | Deletes session and telemetry; returns `True` if deleted. |
| `save_telemetry` | `(session_id, input_tokens=0, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0, reasoning_tokens=0, tool_calls=0, api_calls=0, estimated_cost_usd=0, cost_status="unknown") -> None` | Stores telemetry counters. |
| `load_telemetry` | `(session_id) -> Optional[Dict[str, Any]]` | Returns dict of telemetry counters or `None`. |

### Optional Overrideable Methods (Safe Defaults Built In)

| Method | Default Behavior | When to Override |
|---|---|---|
| `initialize()` / `close()` | No-op | Open/close connection pools, create tables/indexes. |
| `upsert_telemetry(...)` | Delegates to `save_telemetry()` | **Recommended**: override to replace totals atomically so repeated turn saves never double-count. |
| `get_session(session_id)` | Linear scan over `list_sessions(limit=1000)` | Override for O(1) primary-key lookup. |
| `load_metadata(session_id)` | JSON-decodes `context` from `get_session()` | Override for direct single-column SELECT. |
| `save_execution_log(...)` / `load_execution_log(...)` | Reads/writes `_execution_log` inside `context` JSON | Override to persist logs in a dedicated table or cloud log store. |
| `increment_revision(session_id)` | `get_session()["revision"] + 1` (or `1`) | Override with atomic SQL `revision = revision + 1`. |
| `get_schema_version()` / `set_schema_version(v)` | In-memory default `1` | Override if tracking DB migrations. |
| `add_pending_sync` / `remove_pending_sync` / `get_pending_syncs` | No-op / `[]` | Override if using `SnapshotWorker` crash recovery. |
| `reload_schema()` | No-op | Override for PostgREST/Supabase schema cache reloads (`NOTIFY pgrst, 'reload schema'`). |

---

## `MediaBackend` & `SnapshotBackend` Contracts

### `MediaBackend` (4 Required Abstract Methods)

- `put(session_id, file_id, data: bytes, mime="application/octet-stream") -> MediaInfo`
- `get(path: str) -> Optional[bytes]`
- `delete(path: str) -> bool`
- `exists(path: str) -> bool`
- *Optional*: `initialize()`, `close()`, `get_path(session_id, file_id) -> Path`.

### `SnapshotBackend` (6 Abstract Methods — Optional Tier)

- `initialize()`, `save_snapshot(session_id, manifest)`, `load_snapshot(session_id)`, `delete_snapshot(session_id)`, `snapshot_exists(session_id)`, `get_snapshot_path(session_id)`.

---

## Config-Driven Backend Registries

Register your custom classes once to instantiate them by name anywhere in your app:

```python
from logicore.storage import (
    register_database_backend,
    create_database_backend,
    register_media_backend,
    create_media_backend,
)

register_database_backend("postgres", PostgresDatabaseBackend)
register_media_backend("s3", S3MediaBackend)

db = create_database_backend("postgres", dsn=os.environ["DATABASE_URL"])
media = create_media_backend("s3", bucket=os.environ["S3_BUCKET"])
```

Both `create_database_backend()` and `create_media_backend()` validate that the returned object is a true `DatabaseBackend` / `MediaBackend` instance (raising `TypeError` otherwise).

---

## Complete Blueprints: PostgreSQL + AWS S3

### 1. PostgreSQL / Supabase `DatabaseBackend`

```python
import json
import os
from typing import Any, Dict, List, Optional
from logicore import Agent
from logicore.storage import DatabaseBackend, StorageManager

class PostgresDatabaseBackend(DatabaseBackend):
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.conn = None

    def initialize(self) -> None:
        import psycopg
        self.conn = psycopg.connect(self.dsn, autocommit=True)
        with self.conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS logicore_sessions (
                    session_id TEXT PRIMARY KEY,
                    provider TEXT DEFAULT '',
                    model TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    has_attachments BOOLEAN DEFAULT FALSE,
                    snapshot_path TEXT DEFAULT '',
                    context TEXT DEFAULT '',
                    messages_json TEXT DEFAULT '[]',
                    telemetry_json TEXT DEFAULT '{}',
                    revision INTEGER DEFAULT 1,
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                )
            """)

    def close(self) -> None:
        if self.conn:
            self.conn.close()
            self.conn = None

    def create_session(self, session_id: str, provider: str = "", model: str = "", description: str = "") -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO logicore_sessions (session_id, provider, model, description) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (session_id) DO NOTHING",
                (session_id, provider, model, description),
            )

    def session_exists(self, session_id: str) -> bool:
        with self.conn.cursor() as cur:
            cur.execute("SELECT 1 FROM logicore_sessions WHERE session_id = %s", (session_id,))
            return cur.fetchone() is not None

    def save_messages(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE logicore_sessions SET messages_json = %s, updated_at = NOW() WHERE session_id = %s",
                (json.dumps(messages), session_id),
            )

    def load_messages(self, session_id: str) -> Optional[List[Dict[str, Any]]]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT messages_json FROM logicore_sessions WHERE session_id = %s", (session_id,))
            row = cur.fetchone()
            return json.loads(row[0]) if row and row[0] else None

    def update_session(
        self,
        session_id: str,
        description: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        has_attachments: Optional[bool] = None,
        snapshot_path: Optional[str] = None,
        context: Optional[str] = None,
    ) -> None:
        updates, params = [], []
        for col, val in [
            ("description", description), ("provider", provider), ("model", model),
            ("has_attachments", has_attachments), ("snapshot_path", snapshot_path), ("context", context),
        ]:
            if val is not None:
                updates.append(f"{col} = %s")
                params.append(val)
        if updates:
            params.append(session_id)
            with self.conn.cursor() as cur:
                cur.execute(
                    f"UPDATE logicore_sessions SET {', '.join(updates)}, updated_at = NOW() WHERE session_id = %s",
                    params,
                )

    def list_sessions(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT session_id, provider, model, description, context, revision "
                "FROM logicore_sessions ORDER BY updated_at DESC LIMIT %s",
                (limit,),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def delete_session(self, session_id: str) -> bool:
        with self.conn.cursor() as cur:
            cur.execute("DELETE FROM logicore_sessions WHERE session_id = %s", (session_id,))
            return cur.rowcount > 0

    def save_telemetry(self, session_id: str, **counters) -> None:
        self.upsert_telemetry(session_id, **counters)

    def upsert_telemetry(self, session_id: str, **counters) -> None:
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE logicore_sessions SET telemetry_json = %s WHERE session_id = %s",
                (json.dumps(counters), session_id),
            )

    def load_telemetry(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT telemetry_json FROM logicore_sessions WHERE session_id = %s", (session_id,))
            row = cur.fetchone()
            return json.loads(row[0]) if row and row[0] else None
```

### 2. AWS S3 / Cloudflare R2 `MediaBackend`

```python
import hashlib
from typing import Optional
from logicore.storage import MediaBackend, MediaInfo, StorageManager

class S3MediaBackend(MediaBackend):
    def __init__(self, bucket: str, prefix: str = "logicore"):
        self.bucket = bucket
        self.prefix = prefix
        self.s3 = None

    def initialize(self) -> None:
        import boto3
        self.s3 = boto3.client("s3")

    def put(self, session_id: str, file_id: str, data: bytes, mime: str = "application/octet-stream") -> MediaInfo:
        key = f"{self.prefix}/{session_id}/{file_id}"
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=mime)
        return MediaInfo(
            file_id=file_id,
            path=key,
            mime=mime,
            sha256=hashlib.sha256(data).hexdigest(),
            size=len(data),
        )

    def get(self, path: str) -> Optional[bytes]:
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=path)["Body"].read()
        except Exception:
            return None

    def delete(self, path: str) -> bool:
        self.s3.delete_object(Bucket=self.bucket, Key=path)
        return True

    def exists(self, path: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=path)
            return True
        except Exception:
            return False

# Wire both cloud tiers into an Agent:
storage = StorageManager.from_backends(
    db=PostgresDatabaseBackend(os.environ["DATABASE_URL"]),
    media=S3MediaBackend(bucket=os.environ["S3_BUCKET"]),
)
agent = Agent(provider="openai", model="gpt-4o").use(storage)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `TypeError: db must be a DatabaseBackend subclass instance` | Passed a duck-typed class that does not inherit from `DatabaseBackend` (or `MediaBackend`). | Explicitly inherit `class MyDB(DatabaseBackend):` / `class MyMedia(MediaBackend):`. |
| `KeyError: Unknown database backend '...'` | Called `create_database_backend()` before registering. | Call `register_database_backend(name, factory)` at app startup. |
| Supabase PostgREST doesn't see newly created tables | PostgREST schema cache is stale. | Implement `reload_schema()` on your subclass (called automatically by `StorageManager.initialize()` and `set_db()`). |
| Connection pool leaks on shutdown | Cloud client/pool was not closed. | Implement `close()` on both `DatabaseBackend` and `MediaBackend` and call `await agent.cleanup()` (or `storage.close()`). |
