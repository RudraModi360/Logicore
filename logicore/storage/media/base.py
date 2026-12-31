"""
Abstract media backend interface.

Media backend stores binary file bytes (attachments).
Metadata lives in the snapshot; actual bytes live here.

Only ``put``/``get``/``delete``/``exists`` are abstract — a custom or
remote/cloud media backend implements just those four::

    class MyMedia(MediaBackend):
        def put(self, session_id, file_id, data, mime="application/octet-stream") -> MediaInfo: ...
        def get(self, path) -> Optional[bytes]: ...
        def delete(self, path) -> bool: ...
        def exists(self, path) -> bool: ...

Wire it in with ``StorageManager.from_backends(media=MyMedia(...))``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional
from pathlib import Path
from dataclasses import dataclass


@dataclass
class MediaInfo:
    """Metadata for a stored media file."""
    file_id: str
    path: str
    mime: str
    sha256: str
    size: int


class MediaBackend(ABC):
    """Abstract interface for binary media storage."""

    # ------------------------------------------------------------------ core
    # These 4 methods are the whole required surface for a custom backend.

    @abstractmethod
    def put(
        self,
        session_id: str,
        file_id: str,
        data: bytes,
        mime: str = "application/octet-stream",
    ) -> MediaInfo:
        """Store a file and return its metadata."""

    @abstractmethod
    def get(self, path: str) -> Optional[bytes]:
        """Retrieve file contents by path."""

    @abstractmethod
    def delete(self, path: str) -> bool:
        """Delete a file by path."""

    @abstractmethod
    def exists(self, path: str) -> bool:
        """Check if a file exists."""

    # --------------------------------------------------------------- optional
    # Lifecycle / local-path helpers with safe defaults. Remote/cloud
    # backends have no local filesystem paths, hence the get_path default.

    def initialize(self) -> None:
        """Initialize the media storage (create directories if needed).
        Default: no-op."""

    def close(self) -> None:
        """Release any held resources (clients, pools). Default: no-op."""

    def get_path(self, session_id: str, file_id: str) -> Path:
        """Get the full filesystem path for a file.

        Default: raise ``NotImplementedError`` — remote/cloud backends have
        no local paths. Override in filesystem-based backends.
        """
        raise NotImplementedError(
            f"{type(self).__name__} does not provide local filesystem paths; "
            "override get_path() in filesystem-based media backends."
        )
