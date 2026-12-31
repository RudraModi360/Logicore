"""MemoryReader — local-only, zero-LLM read plane for Persistent Memory v2.

Used exclusively by the on-demand ``read_memory`` tool: O(1) id lookup,
archive-digest drill-down, and lexical fallback search (reusing the
experiment ``SessionStore._match_text`` scoring). No LLM calls, ever.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from logicore.memory.config import PersistentMemoryConfig
from logicore.memory.storage import ScopedMemoryStore
from logicore.runtime.context.experiment.storage.session_store import _compile_query, _match_text

logger = logging.getLogger(__name__)


class MemoryReader:
    def __init__(
        self,
        store: ScopedMemoryStore,
        config: PersistentMemoryConfig,
        on_touch: Optional[Callable[[str, Any], None]] = None,
    ):
        self.store = store
        self.config = config
        # (root_name, path) -> None; plugin enqueues an async touch job.
        self._on_touch = on_touch

    # ------------------------------------------------------------------ API

    def read(
        self,
        memory_id: Optional[str] = None,
        query: Optional[str] = None,
        include_archive: bool = True,
        max_chars: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return {found, results:[...], message?}. Results are budget-capped."""
        budget = max(200, min(int(max_chars or self.config.read_max_chars), 50000))
        if memory_id:
            return self._read_by_id(memory_id.strip(), include_archive, budget)
        if query and query.strip():
            return self._search(query.strip(), include_archive, budget)
        return {"found": False, "results": [], "message": "read_memory needs memory_id or query."}

    # ------------------------------------------------------------------ by id

    def _read_by_id(self, memory_id: str, include_archive: bool, budget: int) -> Dict[str, Any]:
        if memory_id.startswith("arc_"):
            if include_archive:
                got = self._read_archive_pointer(memory_id, budget)
                if got is not None:
                    return got
            return {"found": False, "results": [], "message": f"No archived digest {memory_id!r}."}

        hit = self.store.find_by_id(
            memory_id, self.config.read_root_names(), include_archive=include_archive
        )
        if hit:
            root_name, path, metadata, body = hit
            archived = self.store.is_archived_path(path)
            # Touch last_accessed for active entries only — archived files are
            # immutable history and must not be rewritten on read.
            if self._on_touch and not archived:
                try:
                    self._on_touch(root_name, path)
                except Exception as exc:
                    logger.debug("[memory-reader] touch callback failed for %s: %s", path, exc)
            return {
                "found": True,
                "results": [{
                    "id": metadata.memory_id or memory_id,
                    "scope": root_name,
                    "title": metadata.name,
                    "archived": archived,
                    "pinned": bool(metadata.pinned),
                    "body": body.strip()[:budget],
                }],
            }
        return {"found": False, "results": [], "message": f"No memory with id {memory_id!r}."}

    def _read_archive_pointer(self, archive_id: str, budget: int) -> Optional[Dict[str, Any]]:
        for root_name in self.config.read_root_names():
            for pointer in self.store.parse_pointers(root_name):
                if pointer.archive_id != archive_id:
                    continue
                digest = self.store.digest_path(root_name, pointer.period_key)
                body = ""
                if digest.is_file():
                    body = digest.read_text(encoding="utf-8")[:budget]
                return {
                    "found": True,
                    "results": [{
                        "id": pointer.archive_id,
                        "scope": "archive",
                        "title": f"Archived digest {pointer.period_key} ({pointer.count} topics)",
                        "archived": True,
                        "pinned": False,
                        "body": body,
                        "archived_file_ids": list(pointer.file_ids),
                    }],
                }
        return None

    # ------------------------------------------------------------------ search

    def _search(self, query: str, include_archive: bool, budget: int) -> Dict[str, Any]:
        rx, terms = _compile_query(query)
        scored: List[tuple] = []  # (score, result-dict)

        for root_name in self.config.read_root_names():
            for header in self.store.list_headers(root_name):
                got = self.store.read_entry(header.file_path)
                if not got:
                    continue
                metadata, body = got
                haystack = "\n".join([
                    header.memory_id or "",
                    metadata.name or "",
                    metadata.description or "",
                    " ".join(metadata.tags or []),
                    body,
                ])
                score, snippet = _match_text(haystack, rx, terms)
                if score > 0:
                    scored.append((score, {
                        "id": metadata.memory_id or header.memory_id or header.filename,
                        "scope": root_name,
                        "title": metadata.name,
                        "archived": False,
                        "pinned": bool(metadata.pinned),
                        "snippet": snippet,
                    }))

        if include_archive:
            for root_name in self.config.read_root_names():
                for pointer in self.store.parse_pointers(root_name):
                    digest = self.store.digest_path(root_name, pointer.period_key)
                    if not digest.is_file():
                        continue
                    text = digest.read_text(encoding="utf-8")
                    score, snippet = _match_text(text, rx, terms)
                    if score > 0:
                        scored.append((score, {
                            "id": pointer.archive_id,
                            "scope": "archive",
                            "title": f"Archived digest {pointer.period_key}",
                            "archived": True,
                            "pinned": False,
                            "snippet": snippet,
                            "archived_file_ids": list(pointer.file_ids),
                        }))
                for path in self.store.list_archived_files(root_name):
                    got = self.store.read_entry(path)
                    if not got:
                        continue
                    metadata, body = got
                    haystack = "\n".join([metadata.name or "", metadata.description or "", body])
                    score, snippet = _match_text(haystack, rx, terms)
                    if score > 0:
                        scored.append((score, {
                            "id": metadata.memory_id or path.stem,
                            "scope": "archive",
                            "title": metadata.name,
                            "archived": True,
                            "pinned": bool(metadata.pinned),
                            "snippet": snippet,
                        }))

        scored.sort(key=lambda item: item[0], reverse=True)
        results = [r for _, r in scored[: self.config.read_max_results]]
        # Enforce total budget across snippets.
        used = 0
        for r in results:
            allowed = budget - used
            if allowed <= 0:
                r["snippet"] = ""
                continue
            snip = r.get("snippet", "")
            if len(snip) > allowed:
                r["snippet"] = snip[:allowed]
            used += len(r["snippet"])
        if not results:
            return {"found": False, "results": [], "message": f"No memories match {query!r}."}
        return {"found": True, "results": results}
