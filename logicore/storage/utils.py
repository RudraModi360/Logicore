"""
Shared storage utilities: identifier/path validation, MIME mapping, hashing,
and atomic file writes.

Centralizes helpers previously duplicated across media, snapshot, and DB
backends so every storage tier enforces the same safety invariants.
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Dict

# Allowed characters for session IDs, file IDs, and snapshot keys.
# Disallows path separators, traversal segments, NUL bytes, and leading dots.
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")

_MIME_TO_EXT: Dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "application/json": ".json",
    "text/markdown": ".md",
    "text/html": ".html",
    "text/css": ".css",
    "text/javascript": ".js",
    "application/zip": ".zip",
    "application/octet-stream": ".bin",
}


def validate_identifier(value: str, label: str = "identifier") -> str:
    """Validate a storage identifier (e.g. ``session_id`` or ``file_id``).

    Rejects empty values, path separators, traversal sequences (``..``),
    leading dots, and control characters.
    """
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid {label}: must be a non-empty string")
    if ".." in value or "/" in value or "\\" in value or "\x00" in value:
        raise ValueError(f"Invalid {label}: path traversal or separator detected")
    if not _SAFE_ID_RE.match(value):
        raise ValueError(
            f"Invalid {label} {value!r}: must start with alphanumeric and contain only "
            "[A-Za-z0-9._-] (max 200 chars)"
        )
    return value


def validate_relative_key(path: str, label: str = "path") -> str:
    """Validate a slash-delimited relative storage key (e.g. ``s1/file.png``).

    Rejects empty strings, absolute paths, backslashes, NUL bytes, empty
    segments, ``.``, and ``..``.
    """
    if not isinstance(path, str) or not path:
        raise ValueError(f"Invalid {label}: must be a non-empty string")
    if "\x00" in path or "\\" in path or path.startswith("/"):
        raise ValueError(f"Invalid {label}: must be a safe relative key")
    parts = path.split("/")
    for part in parts:
        if not part or part in (".", ".."):
            raise ValueError(f"Invalid {label}: traversal segment detected")
    return path


def resolve_under_root(root: Path, relative_path: str) -> Path:
    """Resolve ``relative_path`` strictly within ``root`` (symlink-safe).

    Raises ``ValueError`` if the relative path is unsafe or escapes ``root``
    after resolving symlinks via ``os.path.realpath``.
    """
    rel = validate_relative_key(relative_path)
    real_root = os.path.realpath(str(root))
    candidate = os.path.join(real_root, *rel.split("/"))
    real_target = os.path.realpath(candidate)
    if os.path.commonpath([real_root, real_target]) != real_root or real_target == real_root:
        raise ValueError(f"Path {relative_path!r} escapes storage root")
    return Path(real_target)


def guess_extension(mime: str) -> str:
    """Map a MIME type (ignoring parameters like charset) to a file extension."""
    base_mime = (mime or "").split(";", 1)[0].strip().lower()
    return _MIME_TO_EXT.get(base_mime, ".bin")


def sha256_bytes(data: bytes) -> str:
    """Compute hex-encoded SHA-256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Atomically write text to ``path`` via a sibling temp file + ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            logger.debug("Ignored exception in logicore/storage/utils.py:%d", 116, exc_info=True)
        raise


def validate_sqlite_path(url: str) -> Path:
    """Parse a ``sqlite:///...`` URL (or plain path) into a ``Path``.

    Handles ``sqlite:///:memory:``, POSIX absolute paths (``sqlite:////abs``),
    relative paths (``sqlite:///rel.db``), Windows drive paths, and ``~``.
    """
    raw = (url or "").strip()
    if raw.startswith("sqlite:///"):
        path_str = raw[len("sqlite:///"):]
    elif raw.startswith("sqlite://"):
        path_str = raw[len("sqlite://"):]
    else:
        path_str = raw
    if path_str == ":memory:":
        return Path(":memory:")
    return Path(os.path.expanduser(path_str))


__all__ = [
    "validate_identifier",
    "validate_relative_key",
    "resolve_under_root",
    "guess_extension",
    "sha256_bytes",
    "atomic_write_text",
    "validate_sqlite_path",
]
