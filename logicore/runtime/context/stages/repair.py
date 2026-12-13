"""Context v2 repair stage: pairing, orphans, empty assistants, unit rebuild."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from logicore.runtime.context.events import ContextEvent
from logicore.runtime.context.token_estimator import TokenEstimator
from logicore.runtime.context.units import UnitValidationError, build_units, validate_units


@dataclass
class RepairResult:
    changed: bool = False
    messages_touched: int = 0
    tokens_before: int = 0
    tokens_after: int = 0
    details: List[str] = field(default_factory=list)
    degraded: bool = False


def _emit(events: Any, action: str, message: Optional[str] = None, tokens_before: Optional[int] = None, tokens_after: Optional[int] = None) -> None:
    if events is None:
        return
    try:
        events.emit(ContextEvent(stage="repair", action=action, message=message, tokens_before=tokens_before, tokens_after=tokens_after))
    except Exception:
        return None


def repair(
    messages: List[Dict[str, Any]],
    *,
    events: Optional[Any] = None,
    token_counter: Optional[Any] = None,
) -> tuple[List[Dict[str, Any]], RepairResult]:
    """Repair malformed transcripts.

    Repairs, in order:
    1. drop orphan ``tool`` messages;
    2. for every ``assistant(tool_calls)`` ensure exactly N following tool results
       (missing -> synthesize a stub; extra -> drop as orphan);
    3. drop assistant messages with empty content and no calls;
    4. rebuild units and validate contiguity.

    Returns ``(repaired_messages, result)``.
    """
    counter = token_counter or TokenEstimator()
    tokens_before = int(counter.count_messages_tokens(list(messages)))
    result = RepairResult(tokens_before=tokens_before)
    out: List[Dict[str, Any]] = []
    n = len(messages)
    i = 0
    while i < n:
        msg = messages[i]
        role = str(msg.get("role") or "")
        content = str(msg.get("content") or "")
        has_calls = bool(msg.get("tool_calls"))
        if role == "assistant" and has_calls:
            out.append(dict(msg))
            calls = list(msg.get("tool_calls") or [])
            consumed = 0
            i += 1
            while i < n and str(messages[i].get("role") or "") == "tool":
                tool_msg = messages[i]
                call_ids = {str(call.get("id") or "") for call in calls}
                if str(tool_msg.get("tool_call_id") or "") in call_ids:
                    out.append(dict(tool_msg))
                    consumed += 1
                else:
                    _emit(events, "repair/orphan_dropped", message=str(tool_msg.get("content") or ""), tokens_before=tokens_before)
                    result.changed = True
                    result.details.append(f"orphan tool result dropped: {tool_msg.get('tool_call_id')}")
                i += 1
            if consumed < len(calls):
                for call in calls[consumed:]:
                    stub_name = str((call.get("function") or {}).get("name") or "unknown")
                    stub_content = f"[no result: {stub_name} did not finish (incomplete)]"
                    stub = {"role": "tool", "tool_call_id": str(call.get("id") or f"call_{i:06d}"), "content": stub_content}
                    out.append(stub)
                    _emit(events, "repair/result_synthesized", message=stub_content, tokens_before=tokens_before)
                    result.changed = True
                    result.messages_touched += 1
            continue
        if role == "tool":
            _emit(events, "repair/orphan_dropped", message=str(msg.get("content") or ""), tokens_before=tokens_before)
            result.changed = True
            result.details.append("orphan tool message dropped")
            i += 1
            continue
        if role == "assistant" and not content and not has_calls:
            _emit(events, "repair/empty_dropped", message="", tokens_before=tokens_before)
            result.changed = True
            result.messages_touched += 1
            i += 1
            continue
        out.append(dict(msg))
        i += 1
    result.tokens_after = int(counter.count_messages_tokens(out))
    units = build_units(out)
    try:
        validate_units(units, out)
    except UnitValidationError as exc:
        result.degraded = True
        result.details.append(f"unit validation failed: {exc}")
    return out, result
