"""Context v2 freshness stage: staleness marking on ingest/refresh."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from logicore.runtime.context.events import ContextEvent
from logicore.runtime.context.policy import ContextV2Policy


@dataclass
class FreshnessResult:
    changed: bool = False
    messages_touched: int = 0
    details: List[str] = field(default_factory=list)


def _stub_content(template: str, ctx: Dict[str, Any], old_version: str, new_version: str, path: str) -> str:
    content = str(template or "[stale: {path} changed from {old} to {new}]")
    content = content.replace("{path}", str(path))
    content = content.replace("{version}", str(new_version))
    content = content.replace("{old}", str(old_version))
    content = content.replace("{tool}", str(ctx.get("tool") or ""))
    content = content.replace("{args}", str(ctx.get("args") or {}))
    return content


def mark_stale(
    messages: List[Dict[str, Any]],
    *,
    path: str,
    version: str,
    events: Optional[Any] = None,
    policy: Optional[Any] = None,
) -> tuple[List[Dict[str, Any]], FreshnessResult]:
    """Mark messages for ``path`` that were read against an older version as stale."""
    pol = policy or ContextV2Policy()
    template = str(getattr(pol.freshness, "stale_stub", "") or "[stale: {path} changed from {old} to {new}]")
    result = FreshnessResult()
    out: List[Dict[str, Any]] = []
    for message in messages:
        entry = dict(message)
        ctx = dict(entry.get("ctx") or {})
        if str(ctx.get("path") or "") == str(path) and ctx.get("version") and str(ctx.get("version")) != str(version) and not ctx.get("stubbed"):
            old_version = str(ctx.get("version") or "")
            content = _stub_content(template, ctx, old_version, str(version), str(path))
            content = content + f"\n[stale: was {old_version}, now {version}; re-read before use]"
            entry["content"] = content
            entry["ctx"] = {**ctx, "stubbed": True}
            result.changed = True
            result.messages_touched += 1
            result.details.append(f"stale marked: {ctx.get('tool') or entry.get('role')}")
            if events is not None:
                try:
                    events.emit(ContextEvent(stage="freshness", action="stale_marked", message=content, tokens_before=0, tokens_after=0))
                except Exception:
                    pass
        out.append(entry)
    return out, result
