"""
Memory storage layer with YAML frontmatter support.

Handles reading/writing memory files with enhanced metadata,
scanning memory directories, and path resolution.
"""

import contextlib
import json
import os
import re
import threading
import yaml
import time
from pathlib import Path
from typing import List, Dict, Optional, Any, Tuple
from datetime import datetime
import logging

from logicore.memory.types import (
    ArchivePointer,
    IndexEntry,
    MemoryMetadata,
    MemoryHeader,
    MemoryScope,
    MemoryType,
    MemoryDomain,
    MemoryKind,
    MemoryStability,
    LEGACY_TYPE_MAPPING,
)

logger = logging.getLogger(__name__)

# Constants
FRONTMATTER_MAX_LINES = 30
FRONTMATTER_DELIMITER = "---"


def parse_frontmatter(content: str) -> Tuple[Dict[str, Any], str]:
    """
    Parse YAML frontmatter from markdown content.

    Returns:
        Tuple of (frontmatter_dict, body_content)
    """
    lines = content.split("\n")

    # Check if file starts with frontmatter delimiter
    if not lines or lines[0].strip() != FRONTMATTER_DELIMITER:
        return {}, content

    # Find closing delimiter (within first FRONTMATTER_MAX_LINES)
    end_idx = -1
    for i, line in enumerate(lines[1 : FRONTMATTER_MAX_LINES + 1], start=1):
        if line.strip() == FRONTMATTER_DELIMITER:
            end_idx = i
            break

    if end_idx == -1:
        return {}, content

    # Parse YAML
    frontmatter_str = "\n".join(lines[1:end_idx])
    try:
        frontmatter = yaml.safe_load(frontmatter_str) or {}
    except yaml.YAMLError as e:
        logger.warning(f"Failed to parse frontmatter: {e}")
        return {}, content

    body = "\n".join(lines[end_idx + 1 :])
    return frontmatter, body


def serialize_frontmatter(metadata: MemoryMetadata, body: str) -> str:
    """
    Serialize metadata to YAML frontmatter + body.

    Returns:
        Complete file content with frontmatter
    """
    fm = {
        "name": metadata.name,
        "description": metadata.description,
        "type": metadata.type.value,
        "domain": metadata.domain.value,
        "kind": metadata.kind.value,
        "confidence": metadata.confidence,
        "importance": metadata.importance,
        "stability": metadata.stability.value,
        "created": metadata.created.isoformat() if metadata.created else None,
        "updated": metadata.updated.isoformat() if metadata.updated else None,
        "tags": metadata.tags,
        "relatedTo": metadata.related_to,
    }

    # Remove None values
    fm = {k: v for k, v in fm.items() if v is not None}

    # Add expires_at only if set
    if metadata.expires_at:
        fm["expiresAt"] = metadata.expires_at.isoformat()

    # --- Persistent Memory v2 fields (only when set, keeps legacy files clean) ---
    if getattr(metadata, "memory_id", None):
        fm["memoryId"] = metadata.memory_id
    if getattr(metadata, "scope", None) is not None:
        fm["scope"] = metadata.scope.value if hasattr(metadata.scope, "value") else str(metadata.scope)
    if getattr(metadata, "pinned", False):
        fm["pinned"] = True
    if getattr(metadata, "last_accessed", None):
        fm["lastAccessed"] = metadata.last_accessed.isoformat()
    if getattr(metadata, "index_summary", None):
        fm["indexSummary"] = metadata.index_summary

    yaml_str = yaml.dump(fm, default_flow_style=False, sort_keys=False)
    return f"{FRONTMATTER_DELIMITER}\n{yaml_str}{FRONTMATTER_DELIMITER}\n{body}"


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


_MEMORY_ID_RE = re.compile(r"^(mem_\d+)(?:_|$)")


def memory_id_from_filename(filename: str) -> Optional[str]:
    m = _MEMORY_ID_RE.match(Path(filename).name)
    return m.group(1) if m else None


def parse_memory_header(
    filename: str, file_path: str, content: str, mtime_ms: float
) -> Optional[MemoryHeader]:
    """
    Parse a memory file's frontmatter into a MemoryHeader.

    Returns None if parsing fails.
    """
    frontmatter, _ = parse_frontmatter(content)

    if not frontmatter:
        return None

    # Extract type
    type_str = frontmatter.get("type", "knowledge")
    try:
        mem_type = MemoryType(type_str)
    except ValueError:
        mem_type = MemoryType.PROJECT

    # Extract domain (or infer from type)
    domain_str = frontmatter.get("domain")
    if domain_str:
        try:
            domain = MemoryDomain(domain_str)
        except ValueError:
            domain = LEGACY_TYPE_MAPPING.get(mem_type, (MemoryDomain.KNOWLEDGE,))[0]
    else:
        domain = LEGACY_TYPE_MAPPING.get(mem_type, (MemoryDomain.KNOWLEDGE,))[0]

    # Extract kind (or infer from type)
    kind_str = frontmatter.get("kind")
    if kind_str:
        try:
            kind = MemoryKind(kind_str)
        except ValueError:
            kind = LEGACY_TYPE_MAPPING.get(
                mem_type, (MemoryDomain.KNOWLEDGE, MemoryKind.CONTEXT)
            )[1]
    else:
        kind = LEGACY_TYPE_MAPPING.get(
            mem_type, (MemoryDomain.KNOWLEDGE, MemoryKind.CONTEXT)
        )[1]

    expires_at = None
    if frontmatter.get("expiresAt"):
        try:
            expires_at = datetime.fromisoformat(frontmatter["expiresAt"])
        except (ValueError, TypeError) as exc:
            logger.debug("[memory-storage] invalid expiresAt %r in %s: %s", frontmatter.get("expiresAt"), filename, exc)

    try:
        stability = MemoryStability(frontmatter.get("stability", "evolving"))
    except ValueError:
        stability = MemoryStability.EVOLVING

    from logicore.memory.types import MemoryScope

    scope = None
    if frontmatter.get("scope"):
        try:
            scope = MemoryScope(str(frontmatter["scope"]))
        except ValueError:
            scope = None

    return MemoryHeader(
        filename=filename,
        file_path=file_path,
        mtime_ms=mtime_ms,
        description=frontmatter.get("description", ""),
        type=mem_type,
        domain=domain,
        kind=kind,
        confidence=frontmatter.get("confidence", 0.7),
        importance=frontmatter.get("importance", 0.5),
        stability=stability,
        expires_at=expires_at,
        tags=frontmatter.get("tags", []),
        related_to=frontmatter.get("relatedTo", []),
        memory_id=frontmatter.get("memoryId") or memory_id_from_filename(filename),
        scope=scope,
        pinned=bool(frontmatter.get("pinned", False)),
        last_accessed=_parse_dt(frontmatter.get("lastAccessed")),
        updated=_parse_dt(frontmatter.get("updated")),
        index_summary=frontmatter.get("indexSummary"),
    )


def parse_memory_record(content: str, filename: str) -> Optional[Tuple[MemoryMetadata, str]]:
    """Parse one memory file's content into (MemoryMetadata, body), or None.

    Standalone parser shared by ScopedMemoryStore (v2). The v1 flat-file
    ``MemoryStore`` that used to own this logic was deleted in the cleanup.
    """
    try:
        frontmatter, body = parse_frontmatter(content)
        if not frontmatter:
            return None

        stem = Path(filename).stem
        type_str = frontmatter.get("type", "knowledge")
        try:
            mem_type = MemoryType(type_str)
        except ValueError:
            mem_type = MemoryType.PROJECT

        domain_str = frontmatter.get("domain")
        try:
            domain = MemoryDomain(domain_str) if domain_str else LEGACY_TYPE_MAPPING[mem_type][0]
        except ValueError:
            domain = LEGACY_TYPE_MAPPING[mem_type][0]

        kind_str = frontmatter.get("kind")
        try:
            kind = MemoryKind(kind_str) if kind_str else LEGACY_TYPE_MAPPING[mem_type][1]
        except ValueError:
            kind = LEGACY_TYPE_MAPPING[mem_type][1]

        stability_str = frontmatter.get("stability", "evolving")
        try:
            stability = MemoryStability(stability_str)
        except ValueError:
            stability = MemoryStability.EVOLVING

        scope = MemoryScope.WORKSPACE
        if frontmatter.get("scope"):
            try:
                scope = MemoryScope(str(frontmatter["scope"]))
            except ValueError as exc:
                logger.debug("[memory-storage] invalid scope %r in %s: %s", frontmatter.get("scope"), filename, exc)

        metadata = MemoryMetadata(
            name=frontmatter.get("name", stem),
            description=frontmatter.get("description", ""),
            type=mem_type,
            domain=domain,
            kind=kind,
            confidence=frontmatter.get("confidence", 0.7),
            importance=frontmatter.get("importance", 0.5),
            stability=stability,
            created=_parse_dt(frontmatter.get("created")),
            updated=_parse_dt(frontmatter.get("updated")),
            expires_at=_parse_dt(frontmatter.get("expiresAt")),
            tags=frontmatter.get("tags", []),
            related_to=frontmatter.get("relatedTo", []),
            memory_id=frontmatter.get("memoryId") or memory_id_from_filename(filename),
            scope=scope,
            pinned=bool(frontmatter.get("pinned", False)),
            last_accessed=_parse_dt(frontmatter.get("lastAccessed")),
            index_summary=frontmatter.get("indexSummary"),
        )
        return metadata, body
    except Exception as e:
        logger.debug(f"Failed to parse memory record {filename}: {e}")
        return None


def validate_memory_path(path: str) -> bool:
    """
    Validate a memory path for security.

    Rejects:
    - Relative paths
    - Root/near-root paths
    - Null bytes
    - UNC paths
    """
    if not path or "\0" in path:
        return False

    # Check for UNC paths
    if path.startswith("\\\\"):
        return False

    # Normalize
    normalized = os.path.normpath(path)

    # Check for root paths
    if normalized == os.path.dirname(normalized):  # Is root
        return False

    # Check for drive root on Windows
    if len(normalized) <= 3 and ":" in normalized:
        return False

    return True


# ===========================================================================
# Persistent Memory v2 — ScopedMemoryStore
# ===========================================================================

ACTIVE_INDEX_FILE = "ACTIVE_INDEX.md"
ARCHIVE_INDEX_FILE = "ARCHIVE_INDEX.md"
MIGRATION_MARKER = ".migrated_v2"
_MIGRATION_EXCLUDED = {"MEMORY.md", ACTIVE_INDEX_FILE, ARCHIVE_INDEX_FILE}
ACTIVE_INDEX_HEADER = "## Persistent Memory Index (Call `read_memory(id)` to load full details)"
_POINTER_LINE_RE = re.compile(
    r"^-\s+\[(?P<id>arc_[^\s|]+)\s*\|\s*(?P<range>[^\]|]+?)\s*\|\s*archive\]\s*"
    r"(?P<count>\d+)\s+archived topics:\s*(?P<summary>.*)$"
)
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_MEM_NUM_RE = re.compile(r"^mem_(\d+)")


def sanitize_slug(slug: str, fallback: str = "memory") -> str:
    clean = _SLUG_RE.sub("_", (slug or "").lower()).strip("_")[:48].strip("_")
    return clean or fallback


class ScopedMemoryStore:
    """Scoped (workspace/global/hybrid/custom) v2 memory store.

    Layout per root::

        <root>/ACTIVE_INDEX.md
        <root>/entries/mem_NNN_<slug>.md
        <root>/archive/{ARCHIVE_INDEX.md, digests/*.md, files/*.md}
        <root>/queue/pending_jobs.jsonl      (crash-safe outbox)
        <root>/logs/worker_errors.jsonl      (dead-letter log)

    Legacy top-level ``*.md`` files are left untouched (never moved/deleted);
    this store only manages ``entries/``.

    Writes are atomic (tmp + fsync + os.replace) and guarded by a per-root
    advisory file lock. All paths are confined to their root.
    """

    def __init__(
        self,
        roots: Dict[str, Path],
        outbox_root: str,
        summary_max_chars: int = 160,
        debug: bool = False,
    ):
        self.roots: Dict[str, Path] = {k: Path(v) for k, v in roots.items()}
        self.outbox_root_name = outbox_root
        self.summary_max_chars = summary_max_chars
        self.debug = debug
        self._locks_guard = threading.Lock()
        self._root_locks: Dict[str, threading.RLock] = {}
        self._outbox_lock = threading.RLock()
        self._lock_state = threading.local()
        self._ensure_layout()

    # -------------------------------------------------------------- layout

    def _root(self, name: str) -> Path:
        if name not in self.roots:
            raise KeyError(f"unknown memory root {name!r}; have {sorted(self.roots)}")
        return self.roots[name]

    def ensure_layout(self, name: Optional[str] = None) -> None:
        for root_name, root in self.roots.items():
            if name and root_name != name:
                continue
            (root / "entries").mkdir(parents=True, exist_ok=True)
            (root / "archive" / "digests").mkdir(parents=True, exist_ok=True)
            (root / "archive" / "files").mkdir(parents=True, exist_ok=True)
            (root / "queue").mkdir(parents=True, exist_ok=True)
            (root / "logs").mkdir(parents=True, exist_ok=True)
            self._migrate_legacy_files(root_name)

    _ensure_layout = ensure_layout

    def _migrate_legacy_files(self, root_name: str) -> int:
        """One-time copy-import of v1 flat ``*.md`` files into ``entries/``.

        Runs on first store init per root (guarded by ``.migrated_v2``).
        Originals are left untouched (copies only); parseable files are
        imported with fresh sequential ids, timestamps preserved, then the
        index is rebuilt. Returns the number imported.
        """
        root = self._root(root_name)
        marker = root / MIGRATION_MARKER
        if marker.exists() or not root.is_dir():
            return 0
        candidates = sorted(
            p for p in root.glob("*.md")
            if p.is_file() and p.name not in _MIGRATION_EXCLUDED
        )
        if not candidates:
            return 0
        imported = 0
        with self.locked(root_name):
            for path in candidates:
                try:
                    content = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                parsed = parse_memory_record(content, path.name)
                if not parsed:
                    continue
                metadata, body = parsed
                slug_source = _MEM_NUM_RE.sub("", path.stem, count=1).lstrip("_") or path.stem
                metadata.memory_id = None  # allocate a fresh sequential v2 id
                self.write_entry(root_name, metadata, body, slug=slug_source, touch_updated=False)
                imported += 1
            if imported or candidates:
                self.rebuild_index(root_name)
        self.atomic_write(marker, f"migrated {imported} legacy memories at {datetime.now().isoformat()}\n")
        return imported

    def _get_root_lock(self, root_name: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._root_locks.get(root_name)
            if lock is None:
                lock = threading.RLock()
                self._root_locks[root_name] = lock
            return lock

    @contextlib.contextmanager
    def _reentrant_file_lock(self, lock_key: str, rlock: threading.RLock, lock_path: Path):
        """Acquire in-process RLock + outermost-only POSIX fcntl.flock (re-entrant safe)."""
        with rlock:
            depths = getattr(self._lock_state, "depths", None)
            if depths is None:
                depths = {}
                self._lock_state.depths = depths
            depth = depths.get(lock_key, 0)
            if depth > 0:
                depths[lock_key] = depth + 1
                try:
                    yield
                finally:
                    depths[lock_key] = depth
                return
            handle = None
            flock_acquired = False
            depths[lock_key] = 1
            try:
                handle = open(lock_path, "a+")
                try:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                    flock_acquired = True
                except Exception as exc:
                    logger.debug("[ScopedMemoryStore] fcntl.flock unavailable for %s (using RLock): %s", lock_key, exc)
                yield
            finally:
                depths.pop(lock_key, None)
                if handle is not None:
                    if flock_acquired:
                        try:
                            import fcntl

                            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                        except Exception as exc:
                            logger.debug("[ScopedMemoryStore] fcntl.flock unlock failed for %s: %s", lock_key, exc)
                    handle.close()

    @contextlib.contextmanager
    def locked(self, root_name: str):
        """Per-root lock: in-process threading.RLock + POSIX fcntl.flock."""
        root = self._root(root_name)
        root.mkdir(parents=True, exist_ok=True)
        with self._reentrant_file_lock(f"root:{root_name}", self._get_root_lock(root_name), root / ".lock"):
            yield

    @contextlib.contextmanager
    def _outbox_locked(self):
        """Serialize outbox queue reads/appends/removals in-process and cross-process."""
        queue_dir = self._root(self.outbox_root_name) / "queue"
        queue_dir.mkdir(parents=True, exist_ok=True)
        with self._reentrant_file_lock("outbox", self._outbox_lock, queue_dir / ".lock"):
            yield

    # -------------------------------------------------------------- io utils

    @staticmethod
    def atomic_write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        # fsync the directory so the rename itself is durable (best-effort).
        try:
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except Exception as exc:
            logger.debug("[ScopedMemoryStore] directory fsync skipped for %s: %s", path.parent, exc)

    def _confined(self, root_name: str, path: Path) -> Path:
        root = self._root(root_name).resolve()
        target = path.resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"memory path escapes its root: {path}")
        return target

    # -------------------------------------------------------------- entries

    def list_entry_paths(self, root_name: str) -> List[Path]:
        entries = self._root(root_name) / "entries"
        if not entries.is_dir():
            return []
        return sorted(entries.glob("mem_*.md"))

    def list_headers(self, root_name: str) -> List[MemoryHeader]:
        headers: List[MemoryHeader] = []
        for path in self.list_entry_paths(root_name):
            try:
                content = path.read_text(encoding="utf-8")
                header = parse_memory_header(path.name, str(path), content, path.stat().st_mtime * 1000)
                if header:
                    if header.scope is None:
                        header.scope = MemoryScope(root_name) if root_name in (
                            "workspace", "global", "custom") else MemoryScope.WORKSPACE
                    headers.append(header)
            except Exception as e:
                if self.debug:
                    logger.debug(f"[ScopedMemoryStore] header parse failed {path}: {e}")
        return headers

    def read_entry(self, path) -> Optional[Tuple[MemoryMetadata, str]]:
        p = Path(path)
        try:
            content = p.read_text(encoding="utf-8")
        except Exception as e:
            if self.debug:
                logger.debug(f"[ScopedMemoryStore] read failed {p}: {e}")
            return None
        return parse_memory_record(content, p.name)

    def find_by_id(
        self,
        memory_id: str,
        root_order: Optional[List[str]] = None,
        include_archive: bool = False,
    ) -> Optional[Tuple[str, Path, MemoryMetadata, str]]:
        """Return (root_name, path, metadata, body) for a mem_* id, or None.

        With ``include_archive=True``, ids that have been rolled up are
        resolved verbatim from ``archive/files/`` (callers can detect this
        via the returned path living under ``archive/files/``).
        """
        order = root_order or list(self.roots.keys())
        safe_id = sanitize_slug(memory_id)
        for root_name in order:
            if root_name not in self.roots:
                continue
            for path in self.list_entry_paths(root_name):
                if path.name == f"{safe_id}.md" or path.name.startswith(f"{safe_id}_"):
                    got = self.read_entry(path)
                    if got:
                        return root_name, path, got[0], got[1]
        if include_archive:
            for root_name in order:
                if root_name not in self.roots:
                    continue
                for path in self.list_archived_files(root_name):
                    if path.name == f"{safe_id}.md" or path.name.startswith(f"{safe_id}_"):
                        got = self.read_entry(path)
                        if got:
                            return root_name, path, got[0], got[1]
        return None

    @staticmethod
    def is_archived_path(path) -> bool:
        """True for paths under ``<root>/archive/files/``."""
        parts = Path(path).parts
        return len(parts) >= 2 and parts[-2] == "files" and parts[-3] == "archive"

    def next_memory_id(self, root_name: str) -> str:
        """Next monotonic mem_NNN id across entries + archive/files (never reused)."""
        highest = 0
        for folder in (self._root(root_name) / "entries", self._root(root_name) / "archive" / "files"):
            if folder.is_dir():
                for path in folder.glob("mem_*.md"):
                    m = _MEM_NUM_RE.match(path.name)
                    if m:
                        highest = max(highest, int(m.group(1)))
        return f"mem_{highest + 1:03d}"

    def write_entry(
        self, root_name: str, metadata: MemoryMetadata, body: str, slug: Optional[str] = None,
        touch_updated: bool = True,
    ) -> Path:
        """Atomically write an entry file. Caller holds the root lock for id allocation.

        ``touch_updated=False`` preserves a caller-set ``updated`` (used by
        tests/backfills that seed aged entries for roll-up).
        """
        root = self._root(root_name)
        if not metadata.memory_id:
            metadata.memory_id = self.next_memory_id(root_name)
        metadata.scope = MemoryScope(root_name) if root_name in (
            "workspace", "global", "custom") else MemoryScope.WORKSPACE
        if touch_updated:
            metadata.updated = datetime.now()
        elif metadata.updated is None:
            metadata.updated = datetime.now()
        if metadata.created is None:
            metadata.created = metadata.updated
        filename = f"{metadata.memory_id}_{sanitize_slug(slug or metadata.name)}.md"
        path = self._confined(root_name, root / "entries" / filename)
        self.atomic_write(path, serialize_frontmatter(metadata, body))
        # Slug-rename dedup: an update may legitimately change the slug, but
        # the memory_id must never exist as two files (which would also
        # duplicate its ACTIVE_INDEX line). Remove any sibling for this id.
        # NOTE: compare RESOLVED paths — `path` is resolved (via _confined)
        # while glob results are not; on symlinked tmp dirs a naive != would
        # delete the file just written.
        entries_dir = root / "entries"
        for other in entries_dir.glob(f"{metadata.memory_id}_*.md"):
            if other.resolve() != path:
                other.unlink(missing_ok=True)
        bare = entries_dir / f"{metadata.memory_id}.md"
        if bare.exists() and bare.resolve() != path:
            bare.unlink(missing_ok=True)
        return path

    def _resolve_root_for_path(self, path: Path) -> str:
        resolved = Path(path).resolve()
        for root_name, root in self.roots.items():
            root_resolved = root.resolve()
            if resolved == root_resolved or root_resolved in resolved.parents:
                return root_name
        raise ValueError(f"memory path escapes configured roots: {path}")

    def touch_last_accessed(self, path: Path, root_name: Optional[str] = None) -> bool:
        """Confine, lock, and update last_accessed for an active entry only.

        Never resurrects deleted or archived files.
        """
        resolved_root = root_name if root_name is not None else self._resolve_root_for_path(Path(path))
        target = self._confined(resolved_root, Path(path))
        entries_dir = (self._root(resolved_root) / "entries").resolve()
        if self.is_archived_path(target) or entries_dir not in target.parents:
            return False
        with self.locked(resolved_root):
            if not target.is_file():
                return False
            got = self.read_entry(target)
            if not got:
                return False
            metadata, body = got
            metadata.last_accessed = datetime.now()
            self.atomic_write(target, serialize_frontmatter(metadata, body))
            return True

    # -------------------------------------------------------------- index

    def _summary_for(self, header: MemoryHeader) -> str:
        raw = " ".join((header.index_summary or header.description or header.filename).split())
        if len(raw) > self.summary_max_chars:
            raw = raw[: self.summary_max_chars - 1].rstrip() + "…"
        return raw

    def entry_line(self, header: MemoryHeader, root_name: str) -> IndexEntry:
        updated = header.updated or datetime.fromtimestamp(header.mtime_ms / 1000)
        return IndexEntry(
            memory_id=header.memory_id or sanitize_slug(Path(header.filename).stem),
            date=updated.strftime("%Y-%m-%d"),
            scope=root_name,
            pinned=bool(header.pinned),
            summary=self._summary_for(header),
            updated_at=updated,
        )

    def parse_pointers(self, root_name: str) -> List[ArchivePointer]:
        """Parse archive/ARCHIVE_INDEX.md (pointer line + indented file-id sub-lines)."""
        path = self._root(root_name) / "archive" / ARCHIVE_INDEX_FILE
        pointers: List[ArchivePointer] = []
        if not path.is_file():
            return pointers
        current: Optional[ArchivePointer] = None
        for line in path.read_text(encoding="utf-8").splitlines():
            m = _POINTER_LINE_RE.match(line.strip())
            if m:
                rng = m.group("range")
                current = ArchivePointer(
                    archive_id=m.group("id"),
                    period_key=m.group("id")[4:].replace("_", "-") if m.group("id").startswith("arc_") else "",
                    date_range=rng,
                    count=int(m.group("count")),
                    summary=m.group("summary"),
                )
                pointers.append(current)
            elif current is not None and line.startswith("  - mem_"):
                fid = line.strip()[2:].split()[0]
                if fid not in current.file_ids:
                    current.file_ids.append(fid)
        return pointers

    def _render_archive_index(self, pointers: List[ArchivePointer]) -> str:
        lines = ["# Archived Memory Index", ""]
        for p in sorted(pointers, key=lambda x: x.archive_id):
            lines.append(p.render())
            for fid in p.file_ids:
                lines.append(f"  - {fid}")
        return "\n".join(lines) + "\n"

    def upsert_pointer(self, root_name: str, pointer: ArchivePointer) -> None:
        """Caller holds the root lock. Merges by archive_id (single monthly pointer)."""
        pointers = {p.archive_id: p for p in self.parse_pointers(root_name)}
        existing = pointers.get(pointer.archive_id)
        if existing:
            merged_ids = list(dict.fromkeys([*existing.file_ids, *pointer.file_ids]))
            date_range = pointer.date_range or existing.date_range
            pointers[pointer.archive_id] = ArchivePointer(
                archive_id=pointer.archive_id,
                period_key=pointer.period_key or existing.period_key,
                date_range=date_range,
                count=len(merged_ids),
                summary=pointer.summary or existing.summary,
                file_ids=merged_ids,
            )
        else:
            pointer.count = len(pointer.file_ids) or pointer.count
            pointers[pointer.archive_id] = pointer
        content = self._render_archive_index(list(pointers.values()))
        path = self._confined(root_name, self._root(root_name) / "archive" / ARCHIVE_INDEX_FILE)
        self.atomic_write(path, content)

    def rebuild_index_lines(self, root_name: str) -> List[str]:
        """ACTIVE_INDEX body lines for one root: entries (pinned first) + pointers."""
        headers = self.list_headers(root_name)
        entries = [self.entry_line(h, root_name) for h in headers]
        entries.sort(key=lambda e: (not e.pinned, -(e.updated_at.timestamp() if e.updated_at else 0)))
        lines = [e.render() for e in entries]
        for p in sorted(self.parse_pointers(root_name), key=lambda x: x.archive_id):
            lines.append(p.render())
        return lines

    def rebuild_index(self, root_name: str) -> str:
        """Caller holds the root lock. Rewrites ACTIVE_INDEX.md for one root."""
        lines = self.rebuild_index_lines(root_name)
        content = ACTIVE_INDEX_HEADER + "\n" + ("\n".join(lines) + "\n" if lines else "")
        path = self._confined(root_name, self._root(root_name) / ACTIVE_INDEX_FILE)
        self.atomic_write(path, content)
        return content

    def load_active_index_text(
        self, root_order: Optional[List[str]] = None, max_lines: Optional[int] = None
    ) -> str:
        """Merged frozen index across roots (pinned first, newest first), capped.

        Falls back to parsing on-disk ACTIVE_INDEX.md files when entries are
        absent (e.g. a root seeded by hand). The cap keeps the newest/pinned
        lines so the static prefix stays bounded even before a roll-up runs.
        """
        order = [r for r in (root_order or list(self.roots.keys())) if r in self.roots]
        collected: List[IndexEntry] = []
        pointers: List[ArchivePointer] = []
        for root_name in order:
            for h in self.list_headers(root_name):
                collected.append(self.entry_line(h, root_name))
            pointers.extend(self.parse_pointers(root_name))
        if not collected and not pointers:
            # Fallback: raw on-disk index lines (strip headers/duplicates).
            raw_lines: List[str] = []
            for root_name in order:
                path = self._root(root_name) / ACTIVE_INDEX_FILE
                if path.is_file():
                    for line in path.read_text(encoding="utf-8").splitlines():
                        s = line.strip()
                        if s.startswith("- [") and s not in raw_lines:
                            raw_lines.append(s)
            if raw_lines:
                if max_lines:
                    raw_lines = raw_lines[:max_lines]
                return ACTIVE_INDEX_HEADER + "\n" + "\n".join(raw_lines)
            return ""
        collected.sort(key=lambda e: (not e.pinned, -(e.updated_at.timestamp() if e.updated_at else 0)))
        lines = [e.render() for e in collected]
        lines.extend(p.render() for p in sorted(pointers, key=lambda x: x.archive_id))
        if max_lines:
            lines = lines[:max_lines]
        return ACTIVE_INDEX_HEADER + "\n" + "\n".join(lines) if lines else ""

    def read_active_index_file(self, root_name: str) -> str:
        path = self._root(root_name) / ACTIVE_INDEX_FILE
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    # -------------------------------------------------------------- archive

    def digest_path(self, root_name: str, period_key: str) -> Path:
        return self._confined(
            root_name, self._root(root_name) / "archive" / "digests" / f"{period_key}_digest.md"
        )

    def write_digest(self, root_name: str, period_key: str, content: str, merge: bool = True) -> Path:
        path = self.digest_path(root_name, period_key)
        if merge and path.is_file():
            existing = path.read_text(encoding="utf-8").rstrip()
            content = existing + "\n\n" + content.strip() + "\n"
        self.atomic_write(path, content if content.endswith("\n") else content + "\n")
        return path

    def move_to_archive(self, root_name: str, paths: List[Path]) -> List[str]:
        """Move entry files entries/ -> archive/files/. Returns moved memory ids."""
        moved: List[str] = []
        dest_dir = self._root(root_name) / "archive" / "files"
        dest_dir.mkdir(parents=True, exist_ok=True)
        for src in paths:
            dest = self._confined(root_name, dest_dir / src.name)
            os.replace(src, dest)
            mid = memory_id_from_filename(src.name)
            if mid:
                moved.append(mid)
        return moved

    def list_archived_files(self, root_name: str) -> List[Path]:
        folder = self._root(root_name) / "archive" / "files"
        return sorted(folder.glob("mem_*.md")) if folder.is_dir() else []

    # -------------------------------------------------------------- outbox / dead-letter

    def _outbox_path(self) -> Path:
        return self._root(self.outbox_root_name) / "queue" / "pending_jobs.jsonl"

    def _dead_letter_path(self) -> Path:
        return self._root(self.outbox_root_name) / "logs" / "worker_errors.jsonl"

    def _read_jobs_unlocked(self) -> List[Dict[str, Any]]:
        path = self._outbox_path()
        if not path.is_file():
            return []
        jobs = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    jobs.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return jobs

    def append_job(self, job: Dict[str, Any]) -> None:
        with self._outbox_locked():
            path = self._outbox_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(job, default=str) + "\n")
                fh.flush()
                os.fsync(fh.fileno())

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._outbox_locked():
            return self._read_jobs_unlocked()

    def remove_job(self, job_id: str) -> None:
        with self._outbox_locked():
            path = self._outbox_path()
            if not path.is_file():
                return
            remaining = [j for j in self._read_jobs_unlocked() if j.get("job_id") != job_id]
            content = "".join(json.dumps(j, default=str) + "\n" for j in remaining)
            self.atomic_write(path, content)

    def append_dead_letter(self, record: Dict[str, Any]) -> None:
        with self._outbox_locked():
            path = self._dead_letter_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, default=str) + "\n")
                fh.flush()
                os.fsync(fh.fileno())

    def count_active_lines(self, root_order: Optional[List[str]] = None) -> int:
        order = [r for r in (root_order or list(self.roots.keys())) if r in self.roots]
        total = 0
        for root_name in order:
            total += len(self.list_headers(root_name)) + len(self.parse_pointers(root_name))
        return total
