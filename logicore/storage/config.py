"""
StorageConfig: Configuration for the 3-tier storage system.

Provides configuration for:
- SQL database (canonical source of truth)
- Snapshot synchronization (async, stateless)
- Binary media storage (attachments, files)

Default directory: ~/.logicore/

Usage:
    from logicore.storage.config import StorageConfig

    # Default local config
    config = StorageConfig()

    # Custom paths
    config = StorageConfig(
        database=DatabaseConfig(url="sqlite:///~/.logicore/database/logicore.db"),
        snapshot=SnapshotConfig(root="~/.logicore/snapshots"),
        media=MediaConfig(root="~/.logicore/assets"),
    )

    # Custom/external databases are wired as backends, not URLs:
    #   StorageManager.from_backends(db=MyDatabaseBackend(...))
"""

import os
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

# All storage paths are owned by logicore.config (single .env gateway).
from logicore.config import settings


def _expand_home(path: str) -> Path:
    """Expand ~ to user home directory."""
    return Path(os.path.expanduser(path))


def _default_base_dir() -> Path:
    """Default base directory for all storage tiers.

    Resolved through ``logicore.config`` (``LOGICORE_STORAGE_ROOT``, default
    ``~/.logicore``) so a single global parameter controls where state lives.
    """
    return settings.paths.storage_root


@dataclass
class DatabaseConfig:
    """Configuration for the built-in SQLite database backend.

    External/cloud databases are NOT configured here — subclass
    ``DatabaseBackend`` and wire it via ``StorageManager.from_backends(db=...)``.
    """

    # SQLite URL: ``sqlite:///path/to/db.sqlite``. A plain filesystem path
    # (e.g. "/tmp/test.db") is coerced to a sqlite:// URL.
    url: str = ""

    def __post_init__(self):
        if not self.url:
            base = _default_base_dir()
            db_path = base / "database" / "logicore.db"
            self.url = f"sqlite:///{db_path}"
        elif self.url.startswith("sqlite:///"):
            pass
        elif "://" in self.url:
            raise ValueError(
                f"Unsupported database URL {self.url!r}: the built-in config only "
                "supports sqlite:/// URLs. For external/cloud databases, subclass "
                "logicore.storage.DatabaseBackend and pass it via "
                "StorageManager.from_backends(db=...) or create_storage(db=...)."
            )
        else:
            # Plain path like "/tmp/test.db" or "C:\...\test.db" → treat as SQLite
            self.url = f"sqlite:///{self.url}"

    @property
    def is_sqlite(self) -> bool:
        """Check if this is a SQLite database (always True for built-in config)."""
        return self.url.startswith("sqlite:///")

    @property
    def sqlite_path(self) -> Optional[Path]:
        """Get the SQLite file path (only for SQLite databases)."""
        if not self.is_sqlite:
            return None
        from .utils import validate_sqlite_path
        return validate_sqlite_path(self.url)


@dataclass
class SnapshotConfig:
    """Configuration for snapshot synchronization."""

    # Enable/disable snapshot sync
    enabled: bool = True

    # Root directory for snapshot files
    root: str = ""

    # Enable local filesystem snapshots
    local_snapshot: bool = True

    def __post_init__(self):
        if not self.root:
            self.root = str(_default_base_dir() / "snapshots")

    @property
    def root_path(self) -> Path:
        """Get root as Path object."""
        return _expand_home(self.root)


@dataclass
class MediaConfig:
    """Configuration for the built-in local media backend.

    External/cloud media stores are NOT configured here — subclass
    ``MediaBackend`` and wire it via ``StorageManager.from_backends(media=...)``.
    """

    # Root directory for media files (local path, e.g. "~/.logicore/assets").
    root: str = ""

    # Enable local filesystem storage
    local_storage: bool = True

    # Max file size in bytes (default 100MB)
    max_file_size: int = 100 * 1024 * 1024

    def __post_init__(self):
        if not self.root:
            self.root = str(_default_base_dir() / "assets")
        elif self.root.startswith(("s3://", "gs://")) or "://" in self.root:
            raise ValueError(
                f"Unsupported media root {self.root!r}: the built-in config only "
                "supports local paths. For external/cloud media stores, subclass "
                "logicore.storage.MediaBackend and pass it via "
                "StorageManager.from_backends(media=...) or create_storage(media=...)."
            )

    @property
    def root_path(self) -> Path:
        """Get root as Path object."""
        return _expand_home(self.root)


@dataclass
class StorageConfig:
    """
    Master configuration for the 3-tier storage system.

    Tiers:
        1. SQLite Database (built-in) — canonical source of truth
        2. Snapshot Sync — async, stateless JSON manifests
        3. Local Media (built-in) — file bytes

    External/cloud tiers plug in as ``DatabaseBackend``/``MediaBackend``
    subclasses via ``StorageManager.from_backends(...)``.
    """

    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    snapshot: SnapshotConfig = field(default_factory=SnapshotConfig)
    media: MediaConfig = field(default_factory=MediaConfig)

    def ensure_directories(self, *, include_db: bool = True, include_snapshot: bool = True, include_media: bool = True) -> None:
        """Create required local directories only for enabled tiers."""
        dirs = []
        if include_db and self.database.is_sqlite:
            sq_path = self.database.sqlite_path
            if sq_path is not None and str(sq_path) != ":memory:":
                dirs.append(sq_path.parent)
        if include_snapshot and self.snapshot.enabled:
            dirs.append(self.snapshot.root_path)
        if include_media:
            dirs.append(self.media.root_path)
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> "StorageConfig":
        """Build configuration from the centralized ``logicore.config`` settings.

        The master ``LOGICORE_STORAGE_ROOT`` sets the base directory for all
        tiers; the more specific ``LOGICORE_STORAGE_*`` vars override
        individual tiers on top of that root. All values come from
        ``settings.paths`` — no direct ``os.environ`` reads here.
        """
        paths = settings.paths
        return cls(
            database=DatabaseConfig(
                url=paths.database_url,
            ),
            snapshot=SnapshotConfig(
                enabled=paths.snapshot_enabled,
                root=str(paths.snapshots_dir),
            ),
            media=MediaConfig(
                root=paths.media_root or str(paths.assets_dir),
            ),
        )
