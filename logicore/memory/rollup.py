"""Dual-Condition Roll-Up — bounded ACTIVE_INDEX with zero data loss.

Condition 1: ``active_lines <= max_active_index_lines`` -> keep everything.
Condition 2: ``active_lines > max`` -> roll up non-pinned entries older than
``retention_days``; if none are old enough (busy single month), roll up the
oldest ``rollup_batch_size`` entries instead.

Raw files are only moved to ``archive/files/`` *after* the monthly digest is
atomically written, and each period collapses to a single ``arc_YYYY_MM``
pointer line (monthly merge — no _p1/_p2 splits). Pinned memories and stable
identity memories are never rolled up.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional

from logicore.memory.config import PersistentMemoryConfig
from logicore.memory.storage import ScopedMemoryStore
from logicore.memory.types import ArchivePointer, MemoryDomain, MemoryHeader, MemoryStability

logger = logging.getLogger(__name__)

DIGEST_SYSTEM_PROMPT = (
    "You are a memory archivist. Summarize the archived memories below into one "
    "compact digest: preserve every concrete fact, decision, name, number and "
    "date. Keep it factual and dense; do not invent anything."
)


def _header_updated(header: MemoryHeader) -> datetime:
    if header.updated:
        return header.updated
    return datetime.fromtimestamp(header.mtime_ms / 1000)


def _is_protected(header: MemoryHeader) -> bool:
    if header.pinned:
        return True
    return header.domain == MemoryDomain.IDENTITY and header.stability == MemoryStability.STABLE


class DualConditionRollup:
    def __init__(
        self,
        store: ScopedMemoryStore,
        config: PersistentMemoryConfig,
        llm_caller: Optional[Callable[[List[Dict[str, Any]]], Awaitable[Optional[str]]]] = None,
    ):
        self.store = store
        self.config = config
        self._llm_caller = llm_caller

    async def maybe_rollup(self, root_name: str) -> Dict[str, Any]:
        if not self.config.enable_rollup:
            return {"status": "disabled", "rolled_up": 0}
        total = 0
        first_lines = 0
        # Loop until under the cap (a single fallback batch may not be enough
        # when the cap is small or pointers already exist); each pass makes
        # progress by moving at least one entry, so this always terminates.
        for _ in range(1000):
            headers = self.store.list_headers(root_name)
            pointers = self.store.parse_pointers(root_name)
            active_lines = len(headers) + len(pointers)
            if _ == 0:
                first_lines = active_lines
            if active_lines <= self.config.max_active_index_lines:
                status = "rolled_up" if total else "noop"
                return {"status": status, "rolled_up": total, "active_lines": first_lines}

            candidates = [h for h in headers if not _is_protected(h)]
            candidates.sort(key=_header_updated)
            if not candidates:
                status = "rolled_up" if total else "noop_protected"
                return {"status": status, "rolled_up": total, "active_lines": first_lines}

            cutoff = datetime.now() - timedelta(days=self.config.retention_days)
            old = [h for h in candidates if _header_updated(h) < cutoff]
            if old:
                selected = old
            else:
                # Busy-month fallback: at least enough to get under the cap.
                needed = active_lines - self.config.max_active_index_lines + 1
                selected = candidates[: max(self.config.rollup_batch_size, needed)]
            if not selected:
                return {"status": "noop", "rolled_up": total, "active_lines": first_lines}

            # Group by month -> single monthly digest + single pointer (monthly merge).
            groups: Dict[str, List[MemoryHeader]] = {}
            for h in selected:
                groups.setdefault(_header_updated(h).strftime("%Y-%m"), []).append(h)

            moved_this_pass = 0
            for period_key in sorted(groups):
                moved_this_pass += await self._rollup_group(root_name, period_key, groups[period_key])
            if moved_this_pass == 0:
                return {"status": "noop", "rolled_up": total, "active_lines": first_lines}
            total += moved_this_pass
        return {"status": "rolled_up", "rolled_up": total, "active_lines": first_lines}

    async def _rollup_group(self, root_name: str, period_key: str, group: List[MemoryHeader]) -> int:
        bodies: Dict[str, str] = {}
        for h in group:
            got = self.store.read_entry(h.file_path)
            bodies[h.memory_id or h.filename] = got[1] if got else ""

        digest_summary = await self._summarize(period_key, group, bodies)
        topics = "; ".join(
            (h.description or h.filename).strip()[:80] for h in group[:6]
        )
        if len(group) > 6:
            topics += f"; … (+{len(group) - 6} more)"
        digest_content = (
            f"# Archived memories {period_key}\n\n"
            f"{digest_summary.strip()}\n\n"
            f"## Topics\n" + "\n".join(
                f"- [{h.memory_id or h.filename}] {h.description or h.filename}" for h in group
            ) + "\n"
        )

        dates = sorted(_header_updated(h) for h in group)
        date_range = f"{dates[0].strftime('%Y-%m-%d')}..{dates[-1].strftime('%Y-%m-%d')}"

        from pathlib import Path

        source_paths = [Path(h.file_path) for h in group if Path(h.file_path).is_file()]
        with self.store.locked(root_name):
            # Digest first (atomic), only then move raw files -> crash-safe.
            self.store.write_digest(root_name, period_key, digest_content, merge=True)
            moved_ids = self.store.move_to_archive(root_name, source_paths)
            existing = {p.archive_id: p for p in self.store.parse_pointers(root_name)}.get(f"arc_{period_key.replace('-', '_')}")
            merged_range = date_range
            if existing and existing.date_range:
                parts = sorted([existing.date_range, date_range])
                merged_range = f"{parts[0].split('..')[0]}..{parts[-1].split('..')[-1]}"
            self.store.upsert_pointer(root_name, ArchivePointer(
                archive_id=f"arc_{period_key.replace('-', '_')}",
                period_key=period_key,
                date_range=merged_range,
                count=len(moved_ids),
                summary=topics,
                file_ids=moved_ids,
            ))
            self.store.rebuild_index(root_name)
        return len(moved_ids)

    async def _summarize(self, period_key: str, group: List[MemoryHeader], bodies: Dict[str, str]) -> str:
        fallback_lines = []
        for h in group:
            body = (bodies.get(h.memory_id or h.filename) or "").strip()
            fallback_lines.append(f"[{h.memory_id or h.filename}] {h.description} — {body[:400]}")
        fallback = "\n".join(fallback_lines)
        if not self._llm_caller:
            return fallback
        prompt = (
            f"Summarize these {len(group)} archived memories from {period_key} into a "
            f"compact factual digest:\n\n{fallback[:12000]}"
        )
        try:
            out = await self._llm_caller([
                {"role": "system", "content": DIGEST_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ])
        except Exception as exc:
            logger.debug("[rollup] digest LLM failed, using deterministic digest: %s", exc)
            return fallback
        # Normalize: callers may return plain text or a provider response object.
        text = out.content if hasattr(out, "content") else (out if isinstance(out, str) else "")
        text = (text or "").strip()
        return text if text else fallback
