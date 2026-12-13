"""Context v2 dedupe stage: exact-signature duplicates and range supersession."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from logicore.runtime.context.policy import ContextV2Policy


@dataclass
class DedupeResult:
    changed: bool = False
    messages_touched: int = 0
    details: List[str] = field(default_factory=list)


def _sig(tool: str, args: Any, content: str) -> str:
    payload = f"{tool}|{json.dumps(args or {}, sort_keys=True)}|{content or ''}"
    return payload


def _range_of(ctx: Dict[str, Any]) -> Optional[List[int]]:
    raw = ctx.get("range")
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        return [int(raw[0]), int(raw[1])]
    return None


def dedupe(
    messages: List[Dict[str, Any]],
    *,
    events: Optional[Any] = None,
    policy: Optional[Any] = None,
) -> tuple[List[Dict[str, Any]], DedupeResult]:
    """Stub duplicate tool results and superseded ranges (newest result stays live)."""
    pol = policy or ContextV2Policy()
    result = DedupeResult()
    out = [dict(m) for m in messages]
    tool_msgs = [(i, m) for i, m in enumerate(out) if str(m.get("role") or "") == "tool"]
    scan_window = int(getattr(pol.dedupe, "scan_window", 0) or 0)
    window = tool_msgs if scan_window <= 0 else tool_msgs[-scan_window:]
    for pos, (idx, message) in enumerate(window):
        ctx = dict(message.get("ctx") or {})
        if ctx.get("stubbed") or ctx.get("cleared"):
            continue
        if pos >= len(window) - 1:
            continue  # never stub the newest result
        tool = str(ctx.get("tool") or message.get("name") or "")
        args = ctx.get("args") or {}
        content = str(message.get("content") or "")
        matched = False
        superseded = False
        later_ctx: Optional[Dict[str, Any]] = None
        for later_pos in range(pos + 1, len(window)):
            later_idx, later_message = window[later_pos]
            later_ctx_map = dict(later_message.get("ctx") or {})
            if later_ctx_map.get("stubbed") or later_ctx_map.get("cleared"):
                continue
            later_tool = str(later_ctx_map.get("tool") or later_message.get("name") or "")
            later_args = later_ctx_map.get("args") or {}
            later_content = str(later_message.get("content") or "")
            if _sig(tool, args, content) == _sig(later_tool, later_args, later_content):
                matched = True
                break
            if tool == later_tool and str(ctx.get("path") or "") == str(later_ctx_map.get("path") or "") and str(ctx.get("version") or "") == str(later_ctx_map.get("version") or ""):
                old_range = _range_of(ctx)
                new_range = _range_of(later_ctx_map)
                if old_range and new_range and old_range[0] >= new_range[0] and old_range[1] <= new_range[1]:
                    superseded = True
                    break
        if matched:
            out[idx] = {**out[idx], "content": "[duplicate: an identical output appears later]", "ctx": {**ctx, "stubbed": True}}
            result.changed = True
            result.messages_touched += 1
            result.details.append(f"duplicate stubbed: {idx}")
        elif superseded:
            out[idx] = {**out[idx], "content": f"[superseded by a later read of lines {ctx.get('range')}]", "ctx": {**ctx, "stubbed": True}}
            result.changed = True
            result.messages_touched += 1
            result.details.append(f"superseded: {idx}")
    return out, result
