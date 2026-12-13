"""Context v2 compact stage: unit-aligned structured summarization."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from logicore.runtime.context.policy import ContextV2Policy


@dataclass
class CompactResult:
    changed: bool = False
    messages_touched: int = 0
    units_compacted: int = 0
    tokens_before: int = 0
    tokens_after: int = 0
    details: List[str] = field(default_factory=list)
    degraded: bool = False
    summary: str = ""


class SummarizerPort:
    def summarize(self, prompt: str, *, policy: Optional[ContextV2Policy] = None) -> str:  # pragma: no cover
        raise NotImplementedError


def _clip(text: Any, max_chars: Optional[int]) -> str:
    value = str(text or "")
    if max_chars is None or max_chars <= 0:
        return value
    return value[: int(max_chars)]


def _render_message(message: Dict[str, Any], policy: ContextV2Policy) -> str:
    cfg = policy.compact
    role = str(message.get("role") or "")
    content = str(message.get("content") or "")
    if role == "user":
        return _clip(content, cfg.render_user_head)
    if role == "assistant":
        return _clip(content, cfg.render_assistant_head)
    if role == "tool":
        return _clip(content, cfg.render_result_head)
    return _clip(content, cfg.render_assistant_head)


def _call_summarizer(summarizer: Any, prompt: str, policy: ContextV2Policy) -> str:
    if summarizer is None:
        raise RuntimeError("no summarizer")
    if hasattr(summarizer, "summarize"):
        return str(summarizer.summarize(prompt, policy=policy))
    if callable(summarizer):
        try:
            return str(summarizer(prompt, policy))
        except TypeError:
            return str(summarizer(prompt))
    raise RuntimeError("summarizer is not callable")


def _digest(old_units, old_messages, policy: ContextV2Policy) -> str:
    cfg = policy.compact
    header = str(getattr(cfg, "digest_header", "") or "\n## Auto-digest (summarizer unavailable)\n")
    lines: List[str] = []
    line_limit = int(getattr(cfg, "digest_line_chars", 140) or 140)
    for message in old_messages:
        role = str(message.get("role") or "")
        text = str(message.get("content") or "")
        preview = _clip(text, line_limit)
        lines.append(f"- [{role}] {preview}")
    body = "\n".join(lines)
    cap = int(getattr(cfg, "digest_head", 1200) or 1200)
    _ = (cfg.digest_tail if False else 0)
    result_text = header + "\n" + body
    if len(result_text) > cap:
        result_text = result_text[:cap]
    return result_text


def compact(
    messages: List[Dict[str, Any]],
    units: Optional[List[Any]] = None,
    *,
    policy: Optional[ContextV2Policy] = None,
    ledger: Optional[Any] = None,
    keep_units: Optional[int] = None,
    token_counter: Optional[Any] = None,
    summarizer: Optional[Any] = None,
    events: Optional[Any] = None,
) -> tuple[List[Dict[str, Any]], CompactResult]:
    """Compact old units into a rolling summary using the SummarizerPort or a digest."""
    pol = policy or ContextV2Policy()
    counter = token_counter or __import__("logicore.runtime.context.token_estimator", fromlist=["TokenEstimator"]).TokenEstimator()
    result = CompactResult(tokens_before=int(counter.count_messages_tokens(list(messages))))

    if units is None:
        from logicore.runtime.context.units import build_units

        units = build_units(messages)
    units = list(units or [])
    if len(units) <= 1:
        return [dict(m) for m in messages], result

    keep_value = keep_units if keep_units is not None else getattr(pol.units, "recent_units_max", None) or int (pol.units.recent_units_min or 2)
    keep_value = max(int(pol.units.recent_units_min or 2), int(keep_value))
    keep_value = min(keep_value, len(units) - 1)
    if keep_value < 1:
        keep_value = 1
    old_units = units[:-keep_value]
    if not old_units:
        return [dict(m) for m in messages], result

    old_unit_ids = [str(getattr(u, "id", "")) for u in old_units]
    covered = (getattr(ledger, "summary_meta", {}) or {}).get("covered_unit_ids") if ledger is not None else None
    if covered == old_unit_ids:
        # no new units since last cut -> no-op
        return [dict(m) for m in messages], result

    old_messages: List[Dict[str, Any]] = []
    kept_messages: List[Dict[str, Any]] = []
    keep_ids = {str(getattr(u, "id", "")) for u in units[-keep_value:]}
    for message in messages:
        ctx = message.get("ctx") if isinstance(message, dict) else None
        unit_id = (ctx.get("unit") if isinstance(ctx, dict) else None)
        if unit_id in keep_ids:
            kept_messages.append(dict(message))
        else:
            old_messages.append(dict(message))
    if not old_messages:
        old_messages = [dict(m) for m in messages[:-keep_value]]
    if not kept_messages:
        fallback = messages[-keep_value:] if keep_value > 0 else messages
        kept_messages = [dict(m) for m in fallback]

    rendered_parts: List[str] = []
    cfg = pol.compact
    for message in old_messages:
        body = _render_message(message, pol)
        if body:
            rendered_parts.append(f"[{message.get('role')}] {body}")
    rendered = "\n".join(rendered_parts)
    prompt = f"Summarize the following conversation history into structured memory.\n\n{rendered}"

    text = ""
    degraded = False
    try:
        text = _call_summarizer(summarizer, prompt, pol)
    except Exception as exc:
        text = _digest(old_units, old_messages, pol)
        degraded = True
        result.details.append(f"summarizer failed: {exc}")
    if not text:
        text = _digest(old_units, old_messages, pol)
        degraded = True
        result.details.append("empty summary")
    text = _clip(text, cfg.summary_max_chars)

    # pinned-fact verification
    pinned = [f for f in (ledger.facts if ledger is not None else [])] if ledger is not None else []
    pinned = [f for f in pinned if getattr(f, "pinned", True)]
    missing = [f for f in pinned if getattr(f, "text", "") and getattr(f, "text", "") not in text]
    if missing:
        section_lines = ["## Pinned Facts"] + [f"- {getattr(f, 'text', '')}" for f in missing]
        section = "\n".join(section_lines)
        if len(text) + len(section) <= int(cfg.summary_max_chars or 4500):
            text = text + "\n\n" + section
        else:
            room = int(cfg.summary_max_chars or 4500) - len(text)
            if room > 0:
                text = text + "\n\n" + section[:room]

    if ledger is not None:
        ledger.set_summary(text, {
            "covered_unit_ids": old_unit_ids,
            "covered_turns": sorted({int(getattr(u, "turn", 0)) for u in old_units}),
            "updated_at": time.time(),
            "schema_version": int(getattr(pol, "version", 2) or 2),
        })

    result.changed = True
    result.units_compacted = len(old_units)
    result.messages_touched = len(old_messages)
    result.tokens_after = int(counter.count_messages_tokens(kept_messages))
    result.degraded = degraded
    result.summary = text
    result.details.append(f"compacted {len(old_units)} units into summary")
    return kept_messages, result
