"""Temporal visual memory: ordered frame timeline, state deltas, and unresponsive-target cache."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from ..utilities.text import clip


def _bucket(val: float, step: int = 40) -> int:
    return int(round(float(val) / float(step))) * step


def target_key(app: str, x_rel: float, y_rel: float, action: str = "click") -> str:
    app_norm = (app or "").strip().lower() or "-"
    act_norm = (action or "click").strip().lower()
    return f"{app_norm}|{act_norm}|{_bucket(x_rel)},{_bucket(y_rel)}"


class VisualMemory:
    """Durable, lightweight record of frames and UI action effects across a session."""

    MAX_FRAMES = 200
    MAX_FAILED_TARGETS = 40

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.frames: List[Dict[str, Any]] = []
            self.failed_targets: Dict[str, Dict[str, Any]] = {}
            self._next_id = 1

    # ------------------------------------------------------------- recording
    def record_frame(
        self,
        *,
        source: str,
        step: int = 0,
        path: str = "",
        sha: str = "",
        phash: str = "",
        width: int = 0,
        height: int = 0,
        frontmost_app: str = "",
        parent_action: str = "",
        effect: str = "",
        global_diff_pct: Optional[float] = None,
        roi_diff_pct: Optional[float] = None,
        changed_bbox: Optional[Sequence[int]] = None,
        note: str = "",
        frame_num: int = 0,
    ) -> Dict[str, Any]:
        with self._lock:
            num = int(frame_num) if frame_num else self._next_id
            if num >= self._next_id:
                self._next_id = num + 1
            fid = f"F{num}"
            entry: Dict[str, Any] = {
                "frame_id": fid,
                "frame_num": num,
                "step": int(step or 0),
                "ts": round(time.time(), 2),
                "source": str(source or "image"),
                "path": str(path or ""),
                "sha": str(sha or "")[:16],
                "phash": str(phash or ""),
                "width": int(width or 0),
                "height": int(height or 0),
                "frontmost_app": str(frontmost_app or ""),
                "parent_action": clip(str(parent_action or ""), 120),
                "effect": str(effect or ""),
                "global_diff_pct": None if global_diff_pct is None else round(float(global_diff_pct), 3),
                "roi_diff_pct": None if roi_diff_pct is None else round(float(roi_diff_pct), 3),
                "changed_bbox": list(changed_bbox) if changed_bbox else None,
                "note": clip(str(note or ""), 160),
            }
            self.frames.append(entry)
            if len(self.frames) > self.MAX_FRAMES:
                self.frames = self.frames[-self.MAX_FRAMES:]
            return entry

    def record_action_effect(
        self,
        *,
        app: str,
        x_rel: float,
        y_rel: float,
        action: str,
        effect: str,
        step: int = 0,
        roi_diff_pct: Optional[float] = None,
        phash: str = "",
        phash_dist: Optional[int] = None,
        frame_id: str = "",
    ) -> Tuple[int, bool]:
        """Track ineffective/unresponsive click targets.

        Returns ``(failure_count_for_target, is_repeat_miss)``. Clears the entry
        when the target actually responds (``local_change`` / ``major_change``),
        and prunes stale targets after a major screen transition (``major_change``).
        """
        with self._lock:
            key = target_key(app, x_rel, y_rel, action)
            if effect == "major_change":
                # Screen changed completely (new window/page): old dead-target memory is stale.
                self.failed_targets.clear()
                return 0, False
            if effect in ("local_change", "focus_changed", "changed"):
                self.failed_targets.pop(key, None)
                return 0, False
            if effect in ("no_op", "background_only"):
                existing = self.failed_targets.get(key)
                if existing is None:
                    self.failed_targets[key] = {
                        "key": key,
                        "app": str(app or ""),
                        "action": str(action or "click"),
                        "x": int(round(x_rel)),
                        "y": int(round(y_rel)),
                        "count": 1,
                        "last_step": int(step or 0),
                        "last_effect": effect,
                        "last_roi_diff": None if roi_diff_pct is None else round(float(roi_diff_pct), 3),
                        "phash": str(phash or ""),
                        "frame_id": str(frame_id or ""),
                    }
                    if len(self.failed_targets) > self.MAX_FAILED_TARGETS:
                        oldest = min(self.failed_targets.items(), key=lambda kv: kv[1].get("last_step", 0))[0]
                        self.failed_targets.pop(oldest, None)
                    return 1, False
                existing["count"] = int(existing.get("count") or 0) + 1
                existing["last_step"] = int(step or 0)
                existing["last_effect"] = effect
                existing["x"] = int(round(x_rel))
                existing["y"] = int(round(y_rel))
                existing["last_roi_diff"] = None if roi_diff_pct is None else round(float(roi_diff_pct), 3)
                if phash:
                    existing["phash"] = str(phash)
                if frame_id:
                    existing["frame_id"] = str(frame_id)
                return existing["count"], existing["count"] >= 2
            return 0, False

    def repeated_failures(self, min_count: int = 2) -> List[Dict[str, Any]]:
        with self._lock:
            rows = [dict(v) for v in self.failed_targets.values() if int(v.get("count") or 0) >= min_count]
            rows.sort(key=lambda r: (r.get("last_step", 0), r.get("count", 0)), reverse=True)
            return rows

    def lookup_frame_by_path_or_sha(self, path: str = "", sha: str = "") -> Optional[Dict[str, Any]]:
        with self._lock:
            short_sha = (sha or "")[:16]
            for f in reversed(self.frames):
                if short_sha and f.get("sha") == short_sha:
                    return f
                if path and f.get("path") == path:
                    return f
            return None

    def keyframe_shas(self, budget: int, candidate_shas: Sequence[str]) -> Set[str]:
        """Select up to ``budget`` screenshot SHAs prioritizing recency + state-change peaks.

        Always preserves the latest candidate. When older candidates are
        ``no_op``/``background_only`` and a budget slot remains, prefers the most
        recent real state transition (``local_change`` / ``major_change`` / ``changed``)
        instead of keeping two identical dead frames.
        """
        ordered = [s[:16] for s in candidate_shas if s]
        if budget <= 0 or not ordered:
            return set()
        if len(ordered) <= budget:
            return set(ordered)
        if budget == 1:
            return {ordered[-1]}

        with self._lock:
            by_sha: Dict[str, Dict[str, Any]] = {}
            for f in self.frames:
                if f.get("sha"):
                    by_sha[f["sha"]] = f

            # If we have no effect annotations (e.g. plain take_screenshot tests), stay strictly recency-based.
            annotated = [s for s in ordered if (by_sha.get(s) or {}).get("effect")]
            if not annotated:
                return set(ordered[-budget:])

            picked: List[str] = [ordered[-1]]
            picked_set: Set[str] = {ordered[-1]}

            # Next priority: most recent meaningful state-change frame (not no_op / background_only).
            for sha in reversed(ordered[:-1]):
                eff = (by_sha.get(sha) or {}).get("effect") or ""
                if eff in ("major_change", "local_change", "focus_changed", "changed"):
                    if sha not in picked_set:
                        picked.append(sha)
                        picked_set.add(sha)
                        break

            # Fill any remaining slots with the newest unseen frames first.
            for sha in reversed(ordered[:-1]):
                if len(picked) >= budget:
                    break
                if sha not in picked_set:
                    picked.append(sha)
                    picked_set.add(sha)
            return picked_set

    # ------------------------------------------------------------- rendering
    def render_frame_summary(self, path: str = "", sha: str = "") -> str:
        f = self.lookup_frame_by_path_or_sha(path=path, sha=sha)
        if not f:
            return ""
        bits = [f"{f['frame_id']} S{f['step']}"]
        if f.get("frontmost_app"):
            bits.append(f"app={f['frontmost_app']}")
        if f.get("effect"):
            diff = f" roi={f['roi_diff_pct']:.1f}%" if f.get("roi_diff_pct") is not None else ""
            gdiff = f" glob={f['global_diff_pct']:.1f}%" if f.get("global_diff_pct") is not None else ""
            bits.append(f"{f['effect']}{diff}{gdiff}")
        if f.get("parent_action"):
            bits.append(f"after={f['parent_action']}")
        return " | ".join(bits)

    def render(self, max_frames: int = 6, max_failed: int = 4) -> str:
        with self._lock:
            sections: List[str] = []
            # Surface timeline when interactive/CUA frames exist OR when 2+ visual frames
            # were observed across turns (temporal vision sequence; keep single-image tasks quiet).
            cua_frames = [f for f in self.frames if f.get("source") in ("take_screenshot", "computer")]
            timeline_frames = cua_frames if cua_frames else (self.frames if len(self.frames) >= 2 else [])
            if timeline_frames:
                rows: List[str] = []
                for f in timeline_frames[-max_frames:]:
                    app = f" [{f['frontmost_app']}]" if f.get("frontmost_app") else (
                        f" [{f['source']}]" if not cua_frames and f.get("source") else ""
                    )
                    act = f" after {f['parent_action']}" if f.get("parent_action") else ""
                    note = f" {f['note']}" if not cua_frames and f.get("note") else ""
                    eff = ""
                    if f.get("effect"):
                        parts = [f["effect"]]
                        if f.get("roi_diff_pct") is not None:
                            parts.append(f"roi={f['roi_diff_pct']:.1f}%")
                        if f.get("global_diff_pct") is not None:
                            parts.append(f"glob={f['global_diff_pct']:.1f}%")
                        eff = f" -> {', '.join(parts)}"
                    rows.append(clip(f"- {f['frame_id']} S{f['step']}{app}{note}{act}{eff}", 150))
                heading = (
                    "VISUAL TIMELINE (recent screen states):"
                    if cua_frames
                    else "VISUAL TIMELINE (observed image sequence, oldest to newest):"
                )
                sections.append(heading + "\n" + "\n".join(rows))

            bad = self.repeated_failures(min_count=2)
            if bad:
                f_rows: List[str] = []
                for entry in bad[:max_failed]:
                    roi_s = f"{entry['last_roi_diff']:.2f}%" if entry.get("last_roi_diff") is not None else "?"
                    f_rows.append(
                        f"- {entry.get('app') or '?'} {entry.get('action')} rel({entry.get('x')},{entry.get('y')}): "
                        f"{entry['count']}x {entry.get('last_effect')} (roi_diff={roi_s}) — "
                        "do NOT re-click blindly; re-measure coords, check if locked/disabled, or switch approach"
                    )
                sections.append("UNRESPONSIVE UI TARGETS:\n" + "\n".join(f_rows))
            return "\n\n".join(sections)

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "next_id": self._next_id,
                "frames": list(self.frames[-self.MAX_FRAMES:]),
                "failed_targets": {k: dict(v) for k, v in self.failed_targets.items()},
            }

    def from_dict(self, data: Dict[str, Any]) -> None:
        self.reset()
        if not isinstance(data, dict):
            return
        with self._lock:
            self._next_id = max(1, int(data.get("next_id") or 1))
            self.frames = [dict(f) for f in (data.get("frames") or []) if isinstance(f, dict)][-self.MAX_FRAMES:]
            ft = data.get("failed_targets")
            if isinstance(ft, dict):
                self.failed_targets = {str(k): dict(v) for k, v in ft.items() if isinstance(v, dict)}
