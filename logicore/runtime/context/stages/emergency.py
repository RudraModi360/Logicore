"""Context v2 emergency stage: overflow recovery without deleting messages."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from logicore.runtime.context.policy import ContextV2Policy
from logicore.runtime.context.token_estimator import TokenEstimator


@dataclass
class EmergencyResult:
    changed: bool = False
    messages_touched: int = 0
    tokens_before: int = 0
    tokens_after: int = 0
    degraded: bool = False
    details: List[str] = field(default_factory=list)


def _protected_message(message: Dict[str, Any], policy, latest_user_seen: bool) -> bool:
    cfg = policy.emergency
    role = str(message.get("role") or "")
    if role in set(cfg.protect_roles or []):
        return True
    ctx = message.get("ctx") or {}
    if bool(ctx.get("pinned")):
        return True
    return False


def emergency(
    messages: List[Dict[str, Any]],
    *,
    events: Optional[Any] = None,
    policy: Optional[ContextV2Policy] = None,
    token_counter: Optional[Any] = None,
) -> tuple[List[Dict[str, Any]], EmergencyResult]:
    """Overflow recovery: clear, compact (digest), then bounded head/tail truncate.

    Never deletes a message and never removes a unit.
    """
    pol = policy or ContextV2Policy()
    cfg = pol.emergency
    counter = token_counter or TokenEstimator()
    result = EmergencyResult(tokens_before=int(counter.count_messages_tokens(list(messages))))
    out: List[Dict[str, Any]] = [dict(m) for m in messages]

    # 1. emergency clear
    from logicore.runtime.context.stages.clear import clear

    cleared_out, cleared_res = clear(
        out,
        policy=pol,
        token_counter=counter,
        clear_target_tokens=int(pol.measure.min_prompt_tokens) if (pol.measure.min_prompt_tokens) else 0,
    )
    if cleared_res.changed:
        out = cleared_out
        result.changed = True
        result.messages_touched += cleared_res.messages_touched
        result.details.append("emergency clear applied")

    # 2. deterministic compact (digest, no LLM) passes
    from logicore.runtime.context.stages.compact import compact

    # find latest user message marker (do not truncate its unit later)
    passes = max(1, int(cfg.passes or 1))
    backoff = float(cfg.backoff or 0.6)
    for attempt in range(passes):
        from logicore.runtime.context.token_estimator import TokenEstimator as TE

        # ask compact with a tighter keep; rely on min_prompt_tokens, no summarizer
        new_keep = max(1, int(pol.units.recent_units_min or 1))
        new_keep = max(1, int(int(pol.units.recent_units_min or 1) * (backoff ** attempt) + 0.5) if False else new_keep)
        try:
            kept, compact_res = compact(out, policy=pol, token_counter=counter, summarizer=None, keep_units=int(pol.units.recent_units_min or 1))
            if compact_res.changed:
                out = kept
                result.changed = True
                result.messages_touched += compact_res.messages_touched
                result.details.append(f"emergency compact pass {attempt + 1}")
            if counter.count_messages_tokens(out) <= int(pol.measure.min_prompt_tokens):
                break
        except Exception as exc:
            result.degraded = True
            result.details.append(f"compact failed: {exc}")
            break

    # 3. truncate largest non-protected message contents
    for _ in range(max(1, int(cfg.truncate_attempts or 1))):
        current_tokens = int(counter.count_messages_tokens(out))
        if current_tokens <= 0:
            break
        target = _find_protected_index(out, pol)
        largest_index = -1
        largest_len = -1
        for idx, message in enumerate(out):
            if idx == target:
                continue
            if _protected_message(message, pol, latest_user_seen=True):
                continue
            content = str(message.get("content") or "")
            if len(content) < int(cfg.truncate_min_chars or 0):
                continue
            if len(content) > largest_len:
                largest_len = len(content)
                largest_index = idx
        if largest_index < 0:
            break
        message = out[largest_index]
        content = str(message.get("content") or "")
        head = max(int(cfg.truncate_head_floor or 1), len(content) // int(cfg.truncate_head_divisor or 2))
        tail = max(int(cfg.truncate_tail_floor or 1), len(content) // int(cfg.truncate_tail_divisor or 2))
        message["content"] = content[:head] + "\n..." + content[-tail:] if tail > 0 else content[:head]
        if isinstance(message.get("ctx"), dict):
            message["ctx"]["tokens"] = 0
        result.changed = True
        result.messages_touched += 1
        result.details.append("truncate_largest")
    result.tokens_after = int(counter.count_messages_tokens(out))
    if result.tokens_after < result.tokens_before:
        result.changed = True
    return out, result


def _find_protected_index(messages: List[Dict[str, Any]], policy: ContextV2Policy) -> int:
    # return index of latest user message (always protected)
    for index in range(len(messages) - 1, -1, -1):
        if str(messages[index].get("role") or "") == "user":
            return index
    return -1
