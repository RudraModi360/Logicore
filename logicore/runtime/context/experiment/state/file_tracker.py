"""What the agent knows about each file, and whether that knowledge is still true."""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import os
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..utilities.files import file_version, merge_ranges, path_key
from ..utilities.text import clip


@dataclass
class FileRecord:
    path: str
    version: str = ""
    lines: Optional[int] = None
    reads: List[List[int]] = field(default_factory=list)  # ranges read at the CURRENT version
    created: bool = False
    writes: int = 0
    edits: int = 0
    last_ts: float = 0.0
    changed_externally: bool = False
    deleted: bool = False


class FileTracker:
    def __init__(self) -> None:
        self.workspace_root = None  # Optional callable returning the current session root.
        self.vfs_version_fn = None  # Optional callable(path) -> version str | None for Logicore VFS files.
        self.records: Dict[str, FileRecord] = {}
        self.clear_epochs: Dict[str, int] = {}
        self._lock = threading.RLock()

    def reset(self) -> None:
        with self._lock:
            self.records.clear()
            self.clear_epochs.clear()

    def _canonical_key(self, path_or_key: str) -> str:
        if path_or_key in self.records or path_or_key in self.clear_epochs:
            return path_or_key
        return path_key(path_or_key)

    def eviction_epoch(self, path_or_key: str) -> int:
        with self._lock:
            return self.clear_epochs.get(self._canonical_key(path_or_key), 0)

    def bump_eviction(self, path_or_key: str) -> int:
        with self._lock:
            key = self._canonical_key(path_or_key)
            epoch = self.clear_epochs.get(key, 0) + 1
            self.clear_epochs[key] = epoch
            return epoch

    def get(self, path: str) -> Optional[FileRecord]:
        with self._lock:
            return self.records.get(path_key(path))

    def note_read(self, path: str, start: int, end: int, total: Optional[int], version: str) -> bool:
        """Returns True when the file changed since we last saw it (outside our own writes)."""
        with self._lock:
            key = path_key(path)
            rec = self.records.get(key)
            changed = False
            if rec is None:
                rec = self.records[key] = FileRecord(path=os.path.abspath(path))
            elif rec.version and rec.version != version:
                changed = True
                rec.reads = []
            rec.version, rec.lines, rec.deleted = version, total, False
            if end >= start >= 1:
                rec.reads = merge_ranges(rec.reads + [[start, end]])
            rec.changed_externally = False
            rec.last_ts = time.time()
            return changed

    def note_write(self, path: str, version: str, lines: Optional[int], created: bool, edit: bool,
                   read_range: Optional[List[int]] = None) -> None:
        with self._lock:
            key = path_key(path)
            rec = self.records.get(key)
            if rec is None:
                rec = self.records[key] = FileRecord(path=os.path.abspath(path))
            rec.version, rec.lines, rec.deleted = version, lines, False
            if not edit:
                rec.reads = [[1, lines]] if lines and lines >= 1 else []
            else:
                clamped = []
                for a, b in rec.reads:
                    if lines is not None and a > lines:
                        continue
                    clamped.append([a, min(b, lines) if lines is not None else b])
                if read_range and read_range[1] >= read_range[0] >= 1:
                    clamped.append(read_range)
                rec.reads = merge_ranges(clamped)
            rec.changed_externally = False
            rec.created = rec.created or created
            if edit:
                rec.edits += 1
            else:
                rec.writes += 1
            rec.last_ts = time.time()

    def note_cleared(self, path_or_key: str) -> None:
        """Clear tracked read ranges when a read_file message is evicted from context."""
        with self._lock:
            key = self._canonical_key(path_or_key)
            rec = self.records.get(key)
            if rec is not None:
                rec.reads = []
            self.bump_eviction(key)

    def refresh(self) -> List[Tuple[str, str]]:
        """Detect changes made outside the agent. Returns [(key, new_version_or_'deleted')]."""
        with self._lock:
            changed = []
            for key, rec in self.records.items():
                current = self.vfs_version_fn(rec.path) if callable(self.vfs_version_fn) else None
                if current is None:
                    current = file_version(rec.path)
                if current is None and not rec.deleted:
                    rec.deleted, rec.reads, rec.changed_externally = True, [], True
                    changed.append((key, "deleted"))
                elif current is not None and current != rec.version:
                    rec.version, rec.reads, rec.changed_externally, rec.deleted = current, [], True, False
                    changed.append((key, current))
            return changed

    def _short_path(self, path: str) -> str:
        try:
            root = self.workspace_root() if self.workspace_root else os.getcwd()
            rel = os.path.relpath(os.path.abspath(path), root)
            if rel == ".":
                return "."
            if not rel.startswith("..") and not os.path.isabs(rel):
                return rel
        except ValueError:
            logger.debug("Ignored exception in logicore/runtime/context/experiment/state/file_tracker.py:%d", 141, exc_info=True)
        return path

    def render(self, limit: int = 12) -> str:
        with self._lock:
            return self._render_locked(limit)

    def _render_locked(self, limit: int = 12) -> str:
        if not self.records:
            return ""
        recs = sorted(self.records.values(), key=lambda r: r.last_ts, reverse=True)[:limit]
        lines = ["FILES YOU HAVE TOUCHED (current state; copies in the conversation marked STALE are outdated):"]
        for rec in recs:
            bits = []
            if rec.created:
                bits.append("created by you")
            if rec.writes:
                bits.append(f"rewritten x{rec.writes}")
            if rec.edits:
                bits.append(f"edited x{rec.edits}")
            if rec.deleted:
                bits.append("DELETED on disk")
            elif rec.changed_externally:
                bits.append("CHANGED outside your edits - re-read before relying on it")
            elif rec.reads:
                bits.append("you hold lines " + ", ".join(f"{a}-{b}" for a, b in rec.reads))
            else:
                bits.append("no verified copy in context - re-read before relying on exact text")
            size = f"{rec.lines} lines" if rec.lines is not None else "size unknown"
            lines.append(clip(f"- {self._short_path(rec.path)} | v{rec.version} | {size} | " + "; ".join(bits), 220))
        return "\n".join(lines)

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {k: asdict(v) for k, v in self.records.items()}

    def from_dict(self, data: Dict[str, Any]) -> None:
        with self._lock:
            self.records = {}
            for key, raw in (data or {}).items():
                try:
                    self.records[key] = FileRecord(**raw)
                except TypeError:
                    continue
