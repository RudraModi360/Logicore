"""StorageBridge: symmetric StorageManager / DatabaseBackend / MediaBackend wiring
and session persistence (messages, VFS attachments, telemetry, and execution logs)
extracted from ``Agent`` for modularity.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from logicore.agent.session import AgentSession

logger = logging.getLogger(__name__)

MAX_PERSISTED_EXECUTION_LOG_ENTRIES = 200


def is_text_bytes(data: bytes) -> bool:
    """Heuristic: treat content as text if it decodes cleanly as UTF-8."""
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def safe_file_id(name: str) -> str:
    """Turn a VFS filename into a filesystem-safe, unique-per-session id."""
    base = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return base or "file"


def guess_mime(name: str) -> str:
    """Best-effort MIME guess from a filename extension."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return {
        "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml",
        "pdf": "application/pdf", "txt": "text/plain", "csv": "text/csv",
        "json": "application/json", "md": "text/markdown", "html": "text/html",
        "htm": "text/html", "css": "text/css", "js": "text/javascript",
        "zip": "application/zip",
    }.get(ext, "application/octet-stream")


def attach_storage(agent: Any, storage: Any) -> Any:
    """Attach a ``StorageManager``, ``DatabaseBackend``, or ``MediaBackend`` symmetrically.

    Order-independent: ``agent.use(db).use(media)`` and ``agent.use(media).use(db)``
    both compose into a single ``StorageManager`` holding both tiers without
    wiping out the previously attached tier.
    """
    from logicore.storage import DatabaseBackend, MediaBackend, StorageManager

    if isinstance(storage, StorageManager):
        manager = storage
    elif isinstance(storage, DatabaseBackend):
        if isinstance(agent._storage, StorageManager):
            agent._storage.set_db(storage)
            return agent._storage
        manager = StorageManager.from_backends(db=storage)
    elif isinstance(storage, MediaBackend):
        if isinstance(agent._storage, StorageManager):
            agent._storage.set_media(storage)
            return agent._storage
        manager = StorageManager.from_backends(media=storage)
    else:
        # Allow duck-typed storage managers in tests/custom integrations
        manager = storage

    if hasattr(manager, "initialized") and not manager.initialized and hasattr(manager, "initialize"):
        manager.initialize()
    agent._storage = manager
    return manager


def detach_storage(agent: Any) -> Any:
    """Detach and return the currently attached storage manager without closing it."""
    prev = agent._storage
    agent._storage = None
    return prev


def unuse_storage(agent: Any, target: Any) -> None:
    """Tier-aware storage detachment for ``Agent.unuse()``.

    - Passing the ``StorageManager`` detaches the whole manager.
    - Passing a specific ``DatabaseBackend`` or ``MediaBackend`` clears only
      that tier on the active ``StorageManager`` (and detaches the manager only
      when no tiers remain).
    """
    from logicore.storage import DatabaseBackend, MediaBackend, StorageManager

    current = agent._storage
    if current is None:
        return
    if target is current:
        detach_storage(agent)
        return
    if isinstance(current, StorageManager):
        if isinstance(target, DatabaseBackend) and current.db is target:
            current.set_db(None)
        elif isinstance(target, MediaBackend) and current.media is target:
            current.set_media(None)
        else:
            return
        if not current.has_db and not current.has_media and not current.has_snapshot:
            detach_storage(agent)


def persist_session(agent: Any, session_id: str, response: str = "") -> None:
    """Persist session messages, VFS attachments, telemetry, and execution logs (best-effort)."""
    if not agent._storage or not agent._storage.initialized:
        return
    try:
        session_obj = agent.sessions.get(session_id)
        if not session_obj:
            return
        provider_name = getattr(agent.provider, "provider_name", "") or (
            agent.provider.__class__.__name__ if hasattr(agent, "provider") else ""
        )

        # Persist only new/changed VFS files when a media backend is attached
        file_refs = []
        existing_meta = session_obj.metadata or {}
        prev_refs = {
            r.get("name"): r for r in (existing_meta.get("_vfs_files") or []) if isinstance(r, dict)
        }
        if session_obj.files and getattr(agent._storage, "has_media", True):
            from logicore.storage.utils import sha256_bytes

            hash_map = agent._persisted_file_hashes.setdefault(session_id, {})
            for fname, content in session_obj.files.items():
                file_id = safe_file_id(fname)
                data = content.encode("utf-8") if isinstance(content, str) else content
                digest = sha256_bytes(data)
                if hash_map.get(fname) == digest and fname in prev_refs:
                    file_refs.append(prev_refs[fname])
                    continue
                mime = guess_mime(fname)
                info = agent._storage.save_attachment(session_id, file_id, data, mime)
                hash_map[fname] = digest
                file_refs.append({"name": fname, "path": info.path, "mime": info.mime, "sha256": info.sha256})

        meta = dict(existing_meta)
        if file_refs:
            meta["_vfs_files"] = file_refs
            session_obj.metadata["_vfs_files"] = file_refs

        exec_entries: List[str] = list(agent._execution_logs.get(session_id) or [])
        if exec_entries:
            bounded_log = exec_entries[-MAX_PERSISTED_EXECUTION_LOG_ENTRIES:]
            meta["_execution_log"] = bounded_log
            session_obj.metadata["_execution_log"] = bounded_log

        if getattr(agent._storage, "has_db", True):
            agent._storage.save_session(
                session_id,
                session_obj.messages,
                provider=provider_name,
                model=getattr(agent, "model_name", ""),
                metadata=meta if meta else None,
            )
            su = agent._session_usage.get(session_id)
            if su is not None:
                upsert = getattr(agent._storage, "upsert_telemetry", None) or agent._storage.save_telemetry
                upsert(
                    session_id,
                    input_tokens=int(su.get("input_tokens", 0)),
                    output_tokens=int(su.get("output_tokens", 0)),
                    cache_read_tokens=int(su.get("cache_read_tokens", 0)),
                    cache_write_tokens=int(su.get("cache_write_tokens", 0)),
                    reasoning_tokens=int(su.get("reasoning_tokens", 0)),
                    tool_calls=int(su.get("tool_calls", 0)),
                    api_calls=int(su.get("api_calls", 0)),
                    estimated_cost_usd=float(su.get("estimated_cost_usd", 0.0)),
                    cost_status=str(su.get("cost_status", "unknown")),
                )
    except Exception as e:
        logger.warning(f"[Agent] Storage persistence failed for session={session_id}: {e}")


def restore_session_from_storage(agent: Any, session_id: str) -> Optional[AgentSession]:
    """Load a previous session from storage and reconstruct in-memory state.

    Returns ``None`` when no prior data exists or storage is not configured.
    Always applies the current agent's system prompt so prompt updates take effect.
    """
    if not agent._storage or not agent._storage.initialized:
        return None
    try:
        stored = agent._storage.load_session(session_id)
        if not stored:
            return None
        logger.debug(
            "[Agent] restoring session %s from storage | messages=%d",
            session_id, len(stored),
        )
        session = AgentSession(session_id, agent.default_system_message)
        history = []
        for m in stored:
            if m.get("role") == "system":
                content = m.get("content", "")
                if "Previous Conversation Summary" in content:
                    history.append(m)
            else:
                history.append(m)
        session.messages = [{"role": "system", "content": agent.default_system_message}] + history

        saved_meta = agent._storage.load_session_metadata(session_id)
        if saved_meta:
            saved_meta = dict(saved_meta)
            refs = saved_meta.pop("_vfs_files", None)
            if refs:
                for ref in refs:
                    try:
                        data = agent._storage.load_attachment(ref["path"])
                        if data is None:
                            continue
                        content = (
                            data.decode("utf-8")
                            if ref.get("mime", "").startswith("text/") or is_text_bytes(data)
                            else data.decode("utf-8", "replace")
                        )
                        session.files[ref["name"]] = content
                    except Exception as fe:
                        if agent.debug:
                            logger.warning("[Agent] failed to restore file %s: %s", ref.get("name"), fe)
            saved_log = saved_meta.get("_execution_log")
            if isinstance(saved_log, list) and saved_log:
                agent._execution_logs[session_id] = [str(item) for item in saved_log]
            session.metadata.update(saved_meta)
        return session
    except Exception as e:
        if agent.debug:
            logger.warning("[Agent] failed to restore session %s: %s", session_id, e)
        return None
