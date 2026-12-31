"""
Local filesystem media backend.

Stores binary file bytes at: {root}/{session_id}/{file_id}.{ext}
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from .base import MediaBackend, MediaInfo
from ..utils import guess_extension, resolve_under_root, sha256_bytes, validate_identifier


class LocalMediaBackend(MediaBackend):
    """Local filesystem implementation of media storage (traversal-safe)."""

    def __init__(self, root: str | Path):
        self.root = Path(os.path.expanduser(str(root)))

    def initialize(self) -> None:
        """Create the media root directory."""
        self.root.mkdir(parents=True, exist_ok=True)

    def _session_dir(self, session_id: str) -> Path:
        """Get the validated directory for a session's media files."""
        sid = validate_identifier(session_id, "session_id")
        return resolve_under_root(self.root, sid)

    def put(
        self,
        session_id: str,
        file_id: str,
        data: bytes,
        mime: str = "application/octet-stream",
    ) -> MediaInfo:
        """Store a file atomically and return its metadata."""
        sid = validate_identifier(session_id, "session_id")
        fid = validate_identifier(file_id, "file_id")
        ext = guess_extension(mime)
        filename = f"{fid}{ext}"
        rel_path = f"{sid}/{filename}"
        file_path = resolve_under_root(self.root, rel_path)
        file_path.parent.mkdir(parents=True, exist_ok=True)

        tmp_path = file_path.with_name(f".{file_path.name}.tmp")
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, file_path)

        return MediaInfo(
            file_id=fid,
            path=rel_path,
            mime=mime,
            sha256=sha256_bytes(data),
            size=len(data),
        )

    def get(self, path: str) -> Optional[bytes]:
        """Retrieve file contents by validated relative path."""
        full_path = resolve_under_root(self.root, path)
        if not full_path.exists() or full_path.is_symlink():
            return None
        with open(full_path, "rb") as f:
            return f.read()

    def delete(self, path: str) -> bool:
        """Delete a file by validated relative path."""
        full_path = resolve_under_root(self.root, path)
        if not full_path.exists():
            return False
        full_path.unlink()
        return True

    def exists(self, path: str) -> bool:
        """Check if a file exists within root."""
        try:
            full_path = resolve_under_root(self.root, path)
        except ValueError:
            return False
        return full_path.exists() and not full_path.is_symlink()

    def get_path(self, session_id: str, file_id: str) -> Path:
        """Get the full filesystem path for a file (searches for any extension)."""
        sid = validate_identifier(session_id, "session_id")
        fid = validate_identifier(file_id, "file_id")
        session_dir = resolve_under_root(self.root, sid)
        if not session_dir.exists():
            return session_dir / f"{fid}.bin"

        for f in session_dir.iterdir():
            if f.stem == fid and not f.is_symlink():
                return f
        return session_dir / f"{fid}.bin"
