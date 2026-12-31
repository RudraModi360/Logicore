"""Strategy 3: shrink old large tool outputs and call arguments to stubs."""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import copy
from typing import Any, Callable, Dict, List, Optional

from ..message import message_units


class OutputClearStrategy:
    def __init__(self, emit: Callable[..., None], save_full: Callable[[str, str], str],
                 on_clear_file: Optional[Callable[[str], None]] = None,
                 arg_limit: int = 600,
                 resolve_attachment: Optional[Callable[[str], str]] = None):
        self.emit = emit
        self.save_full = save_full
        self.on_clear_file = on_clear_file
        self.arg_limit = arg_limit
        self.resolve_attachment = resolve_attachment

    def _shrink_args(self, m: Dict[str, Any]) -> bool:
        meta = m.setdefault("_meta", {})
        if meta.get("args_shrunk"):
            return False
        changed = False
        limit = max(300, int(self.arg_limit))
        keep = max(200, limit // 3)
        full_args = meta.setdefault("full_args", {})
        for idx, call in enumerate(m.get("tool_calls") or []):
            args = call["function"].get("arguments")
            if isinstance(args, dict):
                has_long = any(isinstance(v, str) and len(v) > limit for v in args.values())
                if has_long and idx not in full_args:
                    full_args[idx] = copy.deepcopy(args)
                for key, value in list(args.items()):
                    if isinstance(value, str) and len(value) > limit:
                        args[key] = value[:keep] + f"...[{len(value) - keep} more chars omitted from history]"
                        changed = True
        if not full_args:
            meta.pop("full_args", None)
        meta["args_shrunk"] = True
        return changed

    def clear_images(self, m: Dict[str, Any]) -> bool:
        """Drop a message's image pixels (descriptor kept for re-viewing)."""
        meta = m.setdefault("_meta", {})
        imgs = meta.get("images") or []
        if not imgs:
            return False
        meta["images_cleared"] = list(imgs)
        meta["images"] = []
        meta.pop("images", None)
        meta["image_cleared"] = True
        notes = "; ".join(
            f"{i.get('source_name') or i.get('path')} ({i.get('width')}x{i.get('height')}, "
            f"cleared; call view_image('{i.get('path')}') only if missing from notes or needing a closer crop)"
            for i in imgs if isinstance(i, dict)
        )
        vbits = []
        if meta.get("frame_id"):
            vbits.append(str(meta["frame_id"]))
        if meta.get("frontmost_app"):
            vbits.append(f"app={meta['frontmost_app']}")
        if meta.get("visual_effect"):
            vbits.append(f"effect={meta['visual_effect']}")
        if meta.get("roi_diff_pct") is not None:
            vbits.append(f"roi_diff={meta['roi_diff_pct']}%")
        if meta.get("global_diff_pct") is not None:
            vbits.append(f"global_diff={meta['global_diff_pct']}%")
        vtag = f" [{' | '.join(vbits)}]" if vbits else ""
        text = m.get("content") or ""
        if isinstance(text, str) and "[image cleared" not in text:
            m["content"] = (
                text.rstrip()
                + f"\n[image cleared to save context{vtag}: {notes} — "
                "record key facts with save_note to avoid repeated re-views]"
            ).strip()
        if self.on_clear_file is not None:
            # Advance eviction epochs so re-viewing a cleared page or attachment
            # is treated as fresh retrieval instead of tripping the loop guard.
            cleared_keys: List[str] = []
            if meta.get("path"):
                cleared_keys.append(str(meta["path"]))
            for img in imgs:
                if isinstance(img, dict) and img.get("path"):
                    raw_path = str(img["path"])
                    if raw_path.startswith("attachments/") and self.resolve_attachment is not None:
                        try:
                            raw_path = self.resolve_attachment(raw_path)
                        except Exception:
                            logger.debug("Ignored exception in logicore/runtime/context/experiment/context/strategies/clear.py:%d", 92, exc_info=True)
                    cleared_keys.append(raw_path)
            for key in dict.fromkeys(cleared_keys):
                self.on_clear_file(key)
        return True

    def _clear_tool_message(self, m: Dict[str, Any]) -> bool:
        meta = m.setdefault("_meta", {})
        if meta.get("cleared") or meta.get("stubbed"):
            return False
        text = m.get("content") or ""
        tool = meta.get("tool") or m.get("tool_name") or "tool"
        if tool == "read_file" and meta.get("path"):
            rng = meta.get("range") or ["?", "?"]
            stub = (f"[CLEARED to save context: read_file {meta.get('display', meta['path'])} lines {rng[0]}-{rng[1]} "
                    f"(v{meta.get('version')}) - re-read it if you need the content]")
            if self.on_clear_file is not None:
                self.on_clear_file(meta["path"])
        else:
            path = meta.get("spill") or self.save_full(tool, text)
            start = " ".join(text[:200].split())
            stub = (f"[CLEARED to save context: {tool}({meta.get('args', '')}) -> {len(text)} chars. "
                    f"Starts: {start!r}. Full copy: {path}]")
            meta["spill"] = path
        meta["full"], meta["cleared"] = text, True
        m["content"] = stub
        return True

    def apply(self, history: List[Dict[str, Any]], target: int, keep_units: int,
              count_tokens: Callable[[List[Dict[str, Any]]], int], min_len: int = 500) -> int:
        units = message_units(history)
        n = 0
        protected_start = max(0, len(units) - keep_units)
        for start, end in units[:protected_start]:
            for k in range(start, end):
                m = history[k]
                # Images cost hundreds of tokens regardless of text length:
                # clear pixels (text note + descriptor remain) before text.
                if (m.get("_meta") or {}).get("images"):
                    n += int(self.clear_images(m))
                if m["role"] == "assistant":
                    n += int(self._shrink_args(m))
                elif m["role"] == "tool" and isinstance(m.get("content"), str) and len(m.get("content") or "") > min_len:
                    n += int(self._clear_tool_message(m))
            if target and count_tokens(history) <= target:
                break
        # Parallel image batches can fill keep_units on their own and skip
        # straight to lossy LLM compaction. Prefer clearing older image pixels
        # inside keep_units (always preserving the newest unit) first.
        if target and count_tokens(history) > target and protected_start < len(units) - 1:
            for start, end in units[protected_start : len(units) - 1]:
                for k in range(start, end):
                    m = history[k]
                    if (m.get("_meta") or {}).get("images"):
                        if self.clear_images(m):
                            n += 1
                            if count_tokens(history) <= target:
                                return n
        return n
