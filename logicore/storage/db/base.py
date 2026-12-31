"""
Abstract database backend interface.

Only the core session/message/telemetry persistence methods are abstract.
Lifecycle and snapshot-sync helpers are optional with safe defaults, so a
custom/external backend only has to implement the 9 core methods::

    class MyBackend(DatabaseBackend):
        def create_session(self, session_id, provider="", model="", description=""): ...
        def session_exists(self, session_id) -> bool: ...
        def save_messages(self, session_id, messages) -> None: ...
        def load_messages(self, session_id) -> Optional[list]: ...
        def update_session(self, session_id, **kwargs) -> None: ...
        def list_sessions(self, limit=50) -> list: ...
        def delete_session(self, session_id) -> bool: ...
        def save_telemetry(self, session_id, **counters) -> None: ...
        def load_telemetry(self, session_id) -> Optional[dict]: ...

Wire it in with ``StorageManager.from_backends(db=MyBackend(...))``.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional


class DatabaseBackend(ABC):
    """Abstract interface for session database persistence."""

    # ------------------------------------------------------------------ core
    # These 9 methods are the whole required surface for a custom backend.

    @abstractmethod
    def create_session(
        self,
        session_id: str,
        provider: str = "",
        model: str = "",
        description: str = "",
    ) -> None:
        """Create a new session record."""

    @abstractmethod
    def session_exists(self, session_id: str) -> bool:
        """Check if a session exists."""

    @abstractmethod
    def save_messages(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        """Save session messages (JSON)."""

    @abstractmethod
    def load_messages(self, session_id: str) -> Optional[List[Dict[str, Any]]]:
        """Load session messages."""

    @abstractmethod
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
        """Update session metadata fields."""

    @abstractmethod
    def list_sessions(self, limit: int = 50) -> List[Dict[str, Any]]:
        """List sessions ordered by last updated."""

    @abstractmethod
    def delete_session(self, session_id: str) -> bool:
        """Delete a session and its telemetry."""

    @abstractmethod
    def save_telemetry(
        self,
        session_id: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        tool_calls: int = 0,
        api_calls: int = 0,
        estimated_cost_usd: float = 0,
        cost_status: str = "unknown",
    ) -> None:
        """Save or update telemetry counters for a session."""

    @abstractmethod
    def load_telemetry(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Load telemetry data for a session."""

    # --------------------------------------------------------------- optional
    # Lifecycle / snapshot-sync helpers with safe defaults. Override only
    # when the backend needs them.

    def initialize(self) -> None:
        """Initialize the database (create tables if needed). Default: no-op."""

    def close(self) -> None:
        """Close the database connection. Default: no-op."""

    def increment_revision(self, session_id: str) -> int:
        """Increment and return the new revision number.

        Default: read ``revision`` from ``get_session()`` and add 1
        (returns 1 when the backend doesn't track revisions).
        """
        session = self.get_session(session_id)
        if session:
            revision = session.get("revision")
            if isinstance(revision, int):
                return revision + 1
        return 1

    def get_schema_version(self) -> int:
        """Get the current schema version. Default: 1 (or a set override)."""
        return int(getattr(self, "_schema_version_override", 1))

    def set_schema_version(self, version: int) -> None:
        """Set the schema version. Default: remembered in-memory only."""
        self._schema_version_override = int(version)

    def add_pending_sync(self, session_id: str) -> None:
        """Mark a session as needing snapshot sync (for crash recovery).
        Default: no-op (snapshot crash recovery is simply unavailable)."""

    def remove_pending_sync(self, session_id: str) -> None:
        """Clear a session from pending syncs (after snapshot written).
        Default: no-op."""

    def get_pending_syncs(self) -> List[str]:
        """Get all session IDs that need snapshot sync. Default: []."""
        return []

    def reload_schema(self) -> None:
        """Notify external tools to reload schema cache (e.g. Supabase
        PostgREST). Default: no-op for backends that don't need it."""

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Fetch metadata for a single session (override for O(1) lookup).

        Default: linear scan over ``list_sessions(limit=1000)``.
        """
        for item in self.list_sessions(limit=1000):
            if item.get("session_id") == session_id:
                return item
        return None

    def load_metadata(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Load session metadata dict from the session's ``context`` field.

        Default: read ``context`` via ``get_session()`` and JSON-decode it
        (already-a-dict values pass through; missing/invalid JSON → ``None``).
        This makes ``StorageManager.load_session_metadata()`` work out of the
        box for minimal custom backends that only store metadata via
        ``update_session(context=json.dumps(...))``. Override for a direct
        column lookup when available.
        """
        session = self.get_session(session_id)
        if not session:
            return None
        ctx = session.get("context")
        if isinstance(ctx, dict):
            return ctx
        if isinstance(ctx, str) and ctx.strip():
            try:
                parsed = json.loads(ctx)
            except (json.JSONDecodeError, TypeError):
                return None
            return parsed if isinstance(parsed, dict) else None
        return None

    def upsert_telemetry(
        self,
        session_id: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        tool_calls: int = 0,
        api_calls: int = 0,
        estimated_cost_usd: float = 0,
        cost_status: str = "unknown",
    ) -> None:
        """Set authoritative cumulative telemetry counters for a session.

        Unlike ``save_telemetry`` (which adds deltas), this replaces stored
        totals to prevent quadratic double-counting on repeated snapshots.
        Default delegates to ``save_telemetry``; override when the backend
        can replace totals atomically.
        """
        self.save_telemetry(
            session_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            reasoning_tokens=reasoning_tokens,
            tool_calls=tool_calls,
            api_calls=api_calls,
            estimated_cost_usd=estimated_cost_usd,
            cost_status=cost_status,
        )

    def save_execution_log(
        self,
        session_id: str,
        entries: List[str],
        *,
        max_entries: int = 200,
    ) -> None:
        """Persist bounded execution log entries for a session.

        Default stores ``_execution_log`` inside the session's JSON ``context``
        metadata so thin custom/cloud ``DatabaseBackend`` subclasses get
        execution-log persistence automatically with zero extra required methods.
        Override to write into a dedicated logs table or cloud log store.
        """
        if not self.session_exists(session_id):
            return
        meta = dict(self.load_metadata(session_id) or {})
        meta["_execution_log"] = list(entries[-max_entries:]) if max_entries > 0 else list(entries)
        self.update_session(session_id, context=json.dumps(meta))

    def load_execution_log(self, session_id: str) -> List[str]:
        """Load persisted execution log entries for a session.

        Default reads ``_execution_log`` from ``load_metadata(session_id)``.
        Override when storing logs in a dedicated table or cloud store.
        """
        meta = self.load_metadata(session_id)
        if not isinstance(meta, dict):
            return []
        raw = meta.get("_execution_log")
        return [str(item) for item in raw] if isinstance(raw, list) else []

