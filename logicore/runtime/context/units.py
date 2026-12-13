"""Context v2 units: grouping of messages into indivisible durable units."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence


UNIT_KINDS = ("user", "assistant", "tool_group", "synthetic")


@dataclass(frozen=True)
class Unit:
    id: str
    kind: str
    message_ids: tuple = ()
    turn: int = 0
    tokens: int = 0


class UnitValidationError(ValueError):
    """Raised when the unit sequence violates the durable unit invariants."""


def _msg_id(msg: Mapping[str, Any], index: int) -> str:
    ctx = msg.get("ctx") if isinstance(msg, dict) else None
    ctx_map = ctx if isinstance(ctx, dict) else {}
    raw = ctx_map.get("id") or (msg or {}).get("id")
    if raw:
        return str(raw)
    return f"m_{index:06d}"


def _estimate_message_tokens(msg: Mapping[str, Any]) -> int:
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        chars = sum(len(str(p.get("text") or "")) for p in content if isinstance(p, dict))
    else:
        chars = len(str(content or ""))
    return max(1, chars // 4)


def _group_tokens(
    messages: Sequence[Mapping[str, Any]],
    indices: Sequence[int],
    token_counter: Optional[Callable[[Sequence[Mapping[str, Any]]], int]] = None,
) -> int:
    if token_counter is not None:
        try:
            return int(token_counter([messages[i] for i in indices]))
        except Exception:
            pass
    return int(sum(_estimate_message_tokens(messages[i]) for i in indices))


def build_units(
    messages: Sequence[Mapping[str, Any]],
    *,
    token_counter: Optional[Callable[[Sequence[Mapping[str, Any]]], int]] = None,
    prefix: str = "u_",
) -> List[Unit]:
    """Group a message list into indivisible units.

    Grouping rules:
    - ``user`` -> single-message unit.
    - ``assistant`` without tool calls -> single-message unit.
    - ``assistant`` with tool calls -> ``tool_group`` with the assistant
      message plus exactly N following tool results (N = len(tool_calls)).
    - orphan ``tool`` message -> ``synthetic`` unit (repair owns the parent).
    """
    counter = itertools.count(1)
    units: List[Unit] = []
    messages = list(messages)
    n = len(messages)

    def make(kind: str, ids: List[str], turn: int, tokens: int) -> Unit:
        return Unit(id=f"{prefix}{next(counter):06d}", kind=kind, message_ids=tuple(ids), turn=turn, tokens=tokens)

    i = 0
    while i < n:
        msg = messages[i]
        role = str(msg.get("role") or "user").lower()
        turn = int(msg.get("turn") or 0) or 0
        if role == "assistant" and msg.get("tool_calls"):
            calls = list(msg.get("tool_calls") or [])
            indices = [i]
            j = i + 1
            taken: List[int] = []
            while j < n and len(taken) < len(calls) and str(messages[j].get("role") or "").lower() == "tool":
                taken.append(j)
                j += 1
            indices.extend(taken)
            units.append(make("tool_group", [f"m_{idx:06d}" for idx in indices], turn, _group_tokens(messages, indices, token_counter)))
            i = j
            continue
        kind = "user" if role == "user" else ("synthetic" if role == "tool" else "assistant")
        units.append(make(kind, [f"m_{i:06d}"], turn, _group_tokens(messages, [i], token_counter)))
        i += 1
    return units


def validate_units(
    units: Sequence[Unit],
    messages: Optional[Sequence[Mapping[str, Any]]] = None,
) -> None:
    """Assert the durable unit invariants.

    1. every message belongs to exactly one unit;
    2. a tool group contains exactly N results after repair;
    3. unit ranges are contiguous and ordered;
    4. no unit is empty.
    """
    flat: List[str] = []
    for unit in units:
        if unit.kind not in UNIT_KINDS:
            raise UnitValidationError(f"unknown unit kind: {unit.kind!r}")
        if not unit.message_ids:
            raise UnitValidationError(f"empty unit: {unit.id}")
        ids = list(unit.message_ids)
        if len(set(ids)) != len(ids):
            raise UnitValidationError(f"unit {unit.id} has duplicate message ids")
        flat.extend(ids)

    if messages is not None:
        expected = [_msg_id(m, idx) for idx, m in enumerate(messages)]
        if flat != expected:
            raise UnitValidationError(
                f"unit coverage mismatch: units={flat} messages={expected}"
            )

    for unit in units:
        if unit.kind == "tool_group":
            by_id: Dict[str, Mapping[str, Any]] = {}
            if messages is not None:
                for idx, m in enumerate(messages):
                    mid = _msg_id(m, idx)
                    if mid in unit.message_ids:
                        by_id[mid] = m
            group_msgs = [by_id[mid] for mid in unit.message_ids if mid in by_id]
            assistant_msgs = [m for m in group_msgs if str(m.get("role") or "").lower() == "assistant"]
            tool_msgs = [m for m in group_msgs if str(m.get("role") or "").lower() == "tool"]
            if len(assistant_msgs) != 1:
                raise UnitValidationError(f"tool group {unit.id} must hold exactly one assistant message")
            if len(tool_msgs) != len(assistant_msgs[0].get("tool_calls") or []):
                raise UnitValidationError(f"tool group {unit.id} must hold exactly N tool results")

    # contiguity: unit message ranges must be ordered and non-overlapping.
    seen: set = set()
    previous_end: Optional[int] = None
    ordered = True
    for unit in units:
        ids = sorted(int(mid.split("_")[-1]) for mid in unit.message_ids)
        for value in ids:
            if value in seen:
                ordered = False
            seen.add(value)
        if previous_end is not None and ids and ids[0] <= previous_end:
            ordered = False
        if ids:
            previous_end = ids[-1]
    if not ordered:
        raise UnitValidationError("unit ranges must be contiguous and ordered")
