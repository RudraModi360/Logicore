"""
Logicore Storage: modular persistence system.

Built-in local backends only — external/cloud stores plug in by subclassing
the abstract interfaces:

    1. Database — ``SqliteBackend`` (built-in) or your ``DatabaseBackend``
    2. Media — ``LocalMediaBackend`` (built-in) or your ``MediaBackend``
    3. Snapshot Sync — optional async JSON manifests (``FilesystemSnapshotBackend``)

Custom backend example (implement only the core abstract methods; lifecycle
helpers have safe defaults)::

    from logicore.storage import DatabaseBackend, MediaBackend, MediaInfo, StorageManager

    class MyPostgresBackend(DatabaseBackend):
        # create_session/session_exists/save_messages/load_messages/
        # update_session/list_sessions/delete_session/save_telemetry/
        # load_telemetry — the 9 core methods. Nothing else required.
        ...

    class MyS3MediaBackend(MediaBackend):
        # put/get/delete/exists — the 4 core methods. Nothing else required.
        ...

    storage = StorageManager.from_backends(
        db=MyPostgresBackend(...),
        media=MyS3MediaBackend(...),
    )
    agent = Agent(provider="ollama", model="...").use(storage)
    # or: agent.use(MyPostgresBackend(...)).use(MyS3MediaBackend(...))
    # or: agent.attach_storage(storage)  /  storage.attach_to(agent)

Quickstart (built-in local backends, explicit modular classes)::

    from logicore import Agent
    from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager

    storage = StorageManager.from_backends(
        db=SqliteBackend("./sessions.db"),
        media=LocalMediaBackend("./media"),
    )
    agent = Agent(provider="groq", model="openai/gpt-oss-20b").use(storage)
"""

from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .config import StorageConfig, DatabaseConfig, SnapshotConfig, MediaConfig
from .manager import StorageManager
from .db.base import DatabaseBackend
from .db.sqlite import SqliteBackend
from .snapshot.base import SnapshotBackend
from .snapshot.filesystem import FilesystemSnapshotBackend
from .snapshot.manifest import SessionManifest, AttachmentRef
from .snapshot.worker import SnapshotWorker
from .media.base import MediaBackend, MediaInfo
from .media.local import LocalMediaBackend

# ---------------------------------------------------------------------------
# Backend registries (config-driven wiring for custom backends)
# ---------------------------------------------------------------------------

_DATABASE_BACKENDS: Dict[str, Callable[..., DatabaseBackend]] = {
    "sqlite": SqliteBackend,
}
_MEDIA_BACKENDS: Dict[str, Callable[..., MediaBackend]] = {
    "local": LocalMediaBackend,
}


def register_database_backend(name: str, factory: Callable[..., DatabaseBackend]) -> None:
    """Register a ``DatabaseBackend`` factory under ``name`` for config-driven wiring.

    Example::

        register_database_backend("mypg", lambda **kw: MyPostgresBackend(**kw))
        db = create_database_backend("mypg", dsn="...")
    """
    if not callable(factory):
        raise TypeError("database backend factory must be callable")
    _DATABASE_BACKENDS[str(name)] = factory


def register_media_backend(name: str, factory: Callable[..., MediaBackend]) -> None:
    """Register a ``MediaBackend`` factory under ``name`` for config-driven wiring."""
    if not callable(factory):
        raise TypeError("media backend factory must be callable")
    _MEDIA_BACKENDS[str(name)] = factory


def create_database_backend(name: str, *args: Any, **kwargs: Any) -> DatabaseBackend:
    """Instantiate a registered database backend by name."""
    try:
        factory = _DATABASE_BACKENDS[name]
    except KeyError:
        raise KeyError(
            f"Unknown database backend {name!r}; registered: {sorted(_DATABASE_BACKENDS)}. "
            "Register yours with register_database_backend(name, factory)."
        ) from None
    backend = factory(*args, **kwargs)
    if not isinstance(backend, DatabaseBackend):
        raise TypeError(
            f"database backend factory {name!r} returned {type(backend).__name__!r}, "
            "not a DatabaseBackend instance."
        )
    return backend


def create_media_backend(name: str, *args: Any, **kwargs: Any) -> MediaBackend:
    """Instantiate a registered media backend by name."""
    try:
        factory = _MEDIA_BACKENDS[name]
    except KeyError:
        raise KeyError(
            f"Unknown media backend {name!r}; registered: {sorted(_MEDIA_BACKENDS)}. "
            "Register yours with register_media_backend(name, factory)."
        ) from None
    backend = factory(*args, **kwargs)
    if not isinstance(backend, MediaBackend):
        raise TypeError(
            f"media backend factory {name!r} returned {type(backend).__name__!r}, "
            "not a MediaBackend instance."
        )
    return backend


def create_storage(
    root: Optional[str] = None,
    db: Optional[DatabaseBackend] = None,
    snapshot: Optional[SnapshotBackend] = None,
    media: Optional[MediaBackend] = None,
    enable_snapshot_sync: bool = False,
    **kwargs,
) -> StorageManager:
    """Create and initialize a ``StorageManager`` with explicit defaults.

    Args:
        root: Base directory (default: ``settings.paths.storage_root``).
        db: Optional custom ``DatabaseBackend`` subclass instance. Skips the
            built-in SQLite auto-detection when provided. Wrong types raise
            ``TypeError`` (validated in ``StorageManager``).
        snapshot: Optional custom ``SnapshotBackend``.
        media: Optional custom ``MediaBackend`` subclass instance (e.g. a
            cloud/S3 store you implement). Wrong types raise ``TypeError``.
        enable_snapshot_sync: Enable optional background JSON snapshot sync
            (defaults to ``False`` to avoid spawning background threads and
            extra directories unless requested).
        **kwargs: Overrides for ``DatabaseConfig``, ``SnapshotConfig``, or
            ``MediaConfig`` fields (``url``, ``root``, ...).
    """
    config = StorageConfig()
    if root:
        root_path = Path(root)
        config.snapshot.root = str(root_path / "snapshots")
        config.media.root = str(root_path / "assets")
        db_dir = root_path / "database"
        config.database.url = f"sqlite:///{db_dir / 'logicore.db'}"
    config.snapshot.enabled = bool(enable_snapshot_sync or snapshot is not None)
    for k, v in kwargs.items():
        if hasattr(config.database, k):
            setattr(config.database, k, v)
        elif hasattr(config.snapshot, k):
            setattr(config.snapshot, k, v)
        elif hasattr(config.media, k):
            setattr(config.media, k, v)
        else:
            raise TypeError(f"Unknown storage configuration option: {k!r}")
    manager = StorageManager(
        config,
        db=db,
        snapshot=snapshot,
        media=media,
        enable_snapshot_sync=enable_snapshot_sync or snapshot is not None,
    )
    manager.initialize()
    return manager


__all__ = [
    "StorageConfig",
    "DatabaseConfig",
    "SnapshotConfig",
    "MediaConfig",
    "StorageManager",
    "DatabaseBackend",
    "SqliteBackend",
    "SnapshotBackend",
    "FilesystemSnapshotBackend",
    "SessionManifest",
    "AttachmentRef",
    "SnapshotWorker",
    "MediaBackend",
    "MediaInfo",
    "LocalMediaBackend",
    "create_storage",
    "register_database_backend",
    "register_media_backend",
    "create_database_backend",
    "create_media_backend",
]
