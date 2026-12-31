"""Strategy 1: file changes make older read outputs STALE."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from ...state.file_tracker import FileTracker
from ..message import stub_message


class FreshnessStrategy:
    # Only observations become stale. A write/edit result already describes the
    # new version and must never be replaced by a "re-read" marker.
    READ_TOOLS = frozenset({"read_file", "search_text", "view_image"})

    def __init__(self, emit: Callable[..., None]):
        self.emit = emit

    @staticmethod
    def _range_affected(rng: Any, edit_span: Optional[List[int]]) -> bool:
        if not edit_span or len(edit_span) != 3 or not rng or len(rng) != 2:
            return True
        first_line, last_replaced_line, line_delta = edit_span
        start, end = int(rng[0]), int(rng[1])
        if end < first_line:
            return False
        if line_delta == 0 and start > last_replaced_line:
            return False
        return True

    @classmethod
    def mark_stale(
        cls,
        history: List[Dict[str, Any]],
        key: str,
        version: str,
        edit_span: Optional[List[int]] = None,
        on_stub: Optional[Callable[[str], Any]] = None,
    ) -> int:
        n = 0
        for m in history:
            meta = m.get("_meta") or {}
            if m["role"] == "tool" and meta.get("tool") in cls.READ_TOOLS \
                    and meta.get("path") == key and meta.get("version") \
                    and meta["version"] != version and not meta.get("stubbed"):
                rng = meta.get("range")
                if meta.get("tool") == "read_file" and not cls._range_affected(rng, edit_span):
                    # Update version metadata when the slice text and line numbers did not shift
                    meta["version"] = version
                    continue
                what = f"{meta.get('tool')} of {meta.get('display', key)}" + (f" lines {rng[0]}-{rng[1]}" if rng else "")
                stub_message(m, f"[STALE: {what} (v{meta['version']}) - the file has since changed (now v{version}). "
                                f"Re-read it before relying on this.]")
                n += 1
        if n and on_stub is not None:
            on_stub(key)
        return n

    def refresh(self, files: FileTracker, history: List[Dict[str, Any]]) -> None:
        changed = files.refresh()
        for key, version in changed:
            self.mark_stale(history, key, version, on_stub=files.bump_eviction)
        if changed:
            self.emit("freshness", "files_changed_outside_agent", files=[k for k, _ in changed])
