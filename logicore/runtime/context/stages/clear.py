"""Context v2 clear stage: reversible reduction without affecting production."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from logicore.runtime.context.policy import ContextV2Policy
from logicore.runtime.context.token_estimator import TokenEstimator
from logicore.runtime.context.units import build_units, UnitValidationError


@dataclass
class ClearResult:
    changed: bool = False
    messages_touched: int = 0
    units_compacted: int = 0
    tokens_before: int = 0
    tokens_after: int = 0
    degraded: bool = False
    details: List[str] = field(default_factory=list)


def _shrink_args(message: Dict[str, Any], clear_policy: Any) -> None:
    threshold = int(clear_policy.arg_shrink_threshold_chars or 0)
    if threshold <= 0:
        return
    head_chars = int(clear_policy.arg_shrink_head_chars or 0)
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for call in tool_calls:
            name_args = call.get("function", {}).get("arguments")
            if isinstance(name_args, str) and len(name_args) > threshold:
                head = name_args[:head_chars]
                call["function"]["arguments"] = head + "...[more chars omitted from history]"
                ctx = message.get("ctx")
                if isinstance(ctx, dict):
                    ctx["args_shrunk"] = True
                    ctx["args"] = ctx.get("args") or name_args[:100]
    ctx = message.get("ctx")
    args = (ctx.get("args") if isinstance(ctx, dict) else None)
    if isinstance(args, dict):
        changed = False
        for key, value in list(args.items()):
            if isinstance(value, str) and len(value) > threshold:
                args[key] = value[:head_chars] + "...[more chars omitted from history]"
                changed = True
        if changed and isinstance(ctx, dict):
            ctx["args"] = args
            ctx["args_shrunk"] = True


def _read_tool_clear(message: Dict[str, Any], clear_policy: Any) -> None:
    ctx = message.get("ctx") or {}
    tool = str(ctx.get("tool") or "")
    path = str(ctx.get("path") or "")
    display = str(ctx.get("display") or "")
    version = str(ctx.get("version") or "")
    rng = ctx.get("range")
    arg = ctx.get("args")
    msg = message
    preview = str(msg.get("content") or "")[: int(clear_policy.stub_preview_chars or 0)]
    stub = f"{tool} {arg} -> re-read {display or path} version={version} range={rng}; preview={preview}"
    message["content"] = stub
    ctx["cleared"] = True
    message["ctx"] = ctx


def _regular_clear(message: Dict[str, Any], clear_policy: Any) -> None:
    ctx = message.get("ctx") or {}
    tool = str(ctx.get("tool") or "")
    arg = ctx.get("args")
    content = str(message.get("content") or "")
    preview = content[: int(clear_policy.stub_preview_chars or 0)]
    message["content"] = f"{tool} {arg} -> {len(content)} chars; preview={preview}"
    ctx["cleared"] = True
    if clear_policy.spill_enabled:
        ctx["spill"] = str(ctx.get("spill") or ctx.get("path") or "")
    message["ctx"] = ctx


def clear(
    messages: List[Dict[str, Any]],
    units: Optional[List[Any]] = None,
    *,
    events: Optional[Any] = None,
    policy: Optional[ContextV2Policy] = None,
    token_counter: Optional[Any] = None,
    clear_target_tokens: Optional[int] = None,
) -> tuple[List[Dict[str, Any]], ClearResult]:
    """Clear stale tool results behind a protected suffix while keeping tool groups intact."""
    pol = policy or ContextV2Policy()
    counter = token_counter or TokenEstimator()
    clear_policy = pol.clear
    result = ClearResult(tokens_before=int(counter.count_messages_tokens(list(messages))))
    out: List[Dict[str, Any]] = [dict(m) for m in messages]
    if units is None:
        try:
            units = build_units(out)
        except Exception:
            units = []
    units = list(units or [])
    keep_units_value = getattr(clear_policy, "keep_units", None)
    if keep_units_value is None:
        keep_units_value = int(pol.units.recent_units_max or 1)
    keep_units = max(1, int(keep_units_value or 1))
    protected_suffix = set(u.id for u in units[-keep_units:]) if len(units) >= keep_units else set()
    latest_user_unit_id = None
    for unit in reversed(units):
        if getattr(unit, "kind", "") == "user":
            latest_user_unit_id = getattr(unit, "id", None)
            break
    # map message id -> index into out
    id_to_index: Dict[str, int] = {f"m_{i:06d}": i for i in range(len(out))}
    for position, message in enumerate(out):
        ctx = message.get("ctx")
        if isinstance(ctx, dict) and ctx.get("id"):
            id_to_index[str(ctx.get("id"))] = position

    target = int(clear_target_tokens or 0)
    read_tools = list(getattr(clear_policy, "read_tools", None) or [])
    protected_ids = set(protected_suffix)
    if latest_user_unit_id is not None:
        protected_ids.add(latest_user_unit_id)

    # candidates: all units except the protected suffix
    candidate_indices = [idx for idx in range(len(units)) if units[idx].id not in protected_ids]
    for unit_index in candidate_indices:
        unit = units[unit_index]
        unit_id = getattr(unit, "id", None)
        if latest_user_unit_id is not None and unit_id == latest_user_unit_id:
            continue
        for msg_id in getattr(unit, "message_ids", ()) or ():
            position = id_to_index.get(str(msg_id))
            if position is None:
                continue
            message = out[position]
            _shrink_args(message, clear_policy)
        if getattr(unit, "kind", "") == "tool_group":
            touched = 0
            for msg_id in getattr(unit, "message_ids", ()) or ():
                position = id_to_index.get(str(msg_id))
                if position is None:
                    continue
                message = out[position]
                ctx = message.get("ctx")
                if not isinstance(ctx, dict) or str(message.get("role") or "") != "tool":
                    continue
                if ctx.get("cleared") or ctx.get("stubbed"):
                    continue
                content = str(message.get("content") or "")
                if len(content) < int(clear_policy.min_chars or 0):
                    continue
                path = str(ctx.get("path") or "")
                tool = str(ctx.get("tool") or message.get("name") or "")
                if tool in read_tools and path:
                    _read_tool_clear(message, clear_policy)
                    touched += 1
                    result.changed = True
                else:
                    if not clear_policy.spill_enabled:
                        continue
                    _regular_clear(message, clear_policy)
                    touched += 1
                    result.changed = True
            result.messages_touched += touched
            result.units_compacted += 1 if touched else 0
        if target:
            now = int(counter.count_messages_tokens(out))
            if now <= target:
                result.changed = True
                break
    result.tokens_after = int(counter.count_messages_tokens(out))
    if result.tokens_after < result.tokens_before:
        result.changed = True
    if target and result.messages_touched == 0 and result.tokens_after < result.tokens_before:
        result.changed = True
    return out, result
