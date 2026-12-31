"""
Filesystem snapshot backend (traversal-safe, atomic writes, version retention).

Each session gets:
    {root}/{session_id}/session.json         (latest)
    {root}/{session_id}/session_v{N}.json    (versioned, pruned to max_versions)
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from .base import SnapshotBackend
from ..utils import atomic_write_text, resolve_under_root, validate_identifier

_VERSION_RE = re.compile(r"^session_v(\d+)\.json$")


class FilesystemSnapshotBackend(SnapshotBackend):
    """Local filesystem implementation of snapshot storage with versioning."""

    def __init__(self, root: str | Path, max_versions: int = 10):
        self.root = Path(root)
        self.max_versions = max(1, int(max_versions))

    def initialize(self) -> None:
        """Create the snapshot root directory."""
        self.root.mkdir(parents=True, exist_ok=True)

    def _session_dir(self, session_id: str) -> Path:
        """Get the validated directory for a session's snapshot."""
        sid = validate_identifier(session_id, "session_id")
        return resolve_under_root(self.root, sid)

    def _session_file(self, session_id: str) -> Path:
        """Get the latest snapshot file path for a session."""
        return self._session_dir(session_id) / "session.json"

    def _versioned_file(self, session_id: str, revision: int) -> Path:
        """Get a versioned snapshot file path."""
        rev = int(revision)
        if rev < 0:
            raise ValueError(f"Invalid revision: {revision!r}")
        return self._session_dir(session_id) / f"session_v{rev}.json"

    def save_snapshot(self, session_id: str, manifest: Dict[str, Any]) -> None:
        """Atomically save latest and versioned session snapshot manifests."""
        payload = json.dumps(manifest, indent=2, ensure_ascii=False, default=str)
        atomic_write_text(self._session_file(session_id), payload)

        revision = int(manifest.get("revision", 1) or 1)
        atomic_write_text(self._versioned_file(session_id, revision), payload)
        self._prune_versions(session_id)

    def _prune_versions(self, session_id: str) -> None:
        """Keep only the newest ``max_versions`` versioned manifests."""
        session_dir = self._session_dir(session_id)
        if not session_dir.exists():
            return
        versioned: List[tuple[int, Path]] = []
        for f in session_dir.iterdir():
            m = _VERSION_RE.match(f.name)
            if m and not f.is_symlink():
                versioned.append((int(m.group(1)), f))
        versioned.sort(key=lambda item: item[0], reverse=True)
        for _rev, old_file in versioned[self.max_versions:]:
            try:
                old_file.unlink()
            except OSError:
                logger.debug("Ignored exception in logicore/storage/snapshot/filesystem.py:%d", 74, exc_info=True)

    def load_snapshot(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Load the latest session snapshot manifest."""
        snapshot_file = self._session_file(session_id)
        if not snapshot_file.exists() or snapshot_file.is_symlink():
            return None
        try:
            with open(snapshot_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return None

    def load_version(self, session_id: str, revision: int) -> Optional[Dict[str, Any]]:
        """Load a specific versioned snapshot."""
        versioned = self._versioned_file(session_id, revision)
        if not versioned.exists() or versioned.is_symlink():
            return None
        try:
            with open(versioned, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return None

    def list_versions(self, session_id: str) -> List[Dict[str, Any]]:
        """List all versioned snapshots for a session (newest first)."""
        session_dir = self._session_dir(session_id)
        if not session_dir.exists():
            return []
        versions = []
        for f in sorted(session_dir.glob("session_v*.json"), reverse=True):
            if f.is_symlink():
                continue
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                versions.append({
                    "revision": data.get("revision", 0),
                    "file": str(f),
                    "messages": len(data.get("messages", [])),
                    "synced_at": data.get("synced_at", ""),
                })
            except (json.JSONDecodeError, OSError):
                continue
        return versions

    def delete_snapshot(self, session_id: str) -> bool:
        """Delete all snapshots (latest + versions) for a session."""
        session_dir = self._session_dir(session_id)
        if not session_dir.exists():
            return False
        shutil.rmtree(session_dir)
        return True

    def snapshot_exists(self, session_id: str) -> bool:
        """Check if a snapshot exists."""
        return self._session_file(session_id).exists()

    def get_snapshot_path(self, session_id: str) -> Path:
        """Get the file path for the latest session snapshot."""
        return self._session_file(session_id)
