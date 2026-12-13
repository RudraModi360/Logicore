"""Context v2 durable store: single write API over units + ledger."""

from __future__ import annotations

import copy
import time
from typing import Any, Dict, List, Mapping, Optional

from logicore.runtime.context.instructions import Instruction, rank_instructions
from logicore.runtime.context.ledger import ContextLedger
from logicore.runtime.context.units import Unit, UnitValidationError, build_units, validate_units


class ContextStore:
    """Single durable write surface for context (S4/S11)."""

    def __init__(self, *, prefix: str = "u_", token_counter: Optional[Any] = None) -> None:
        self.prefix = prefix
        self.token_counter = token_counter
        self._units: List[Unit] = []
        self._unit_messages: Dict[str, List[Dict[str, Any]]] = {}
        self._ledger = ContextLedger()
        self._pending_group: Optional[str] = None
        self._seq = 0
        self._instructions: List[Instruction] = []

    # ------------------------------------------------------------------ lifecycle
    def reset(self) -> None:
        self._units = []
        self._unit_messages = {}
        self._ledger = ContextLedger()
        self._pending_group = None
        self._seq = 0
        self._instructions = []

    def begin_turn(self, user_text: str) -> str:
        return self.append_user(user_text)

    # ------------------------------------------------------------------ durable appends
    def append_user(self, content: Any, *, meta: Optional[Dict[str, Any]] = None) -> str:
        self._seq += 1
        unit_id = f"{self.prefix}{len(self._units) + 1:06d}"
        message = {
            "role": "user",
            "content": content,
            "ctx": {
                "id": f"m_{self._seq:06d}",
                "seq": self._seq,
                "unit": unit_id,
                "turn": self._seq,
                "kind": "user",
                "source": "user",
            },
        }
        if meta:
            message["ctx"].update({k: v for k, v in meta.items() if k in ("path", "display", "version", "range", "lines", "total_lines", "exit_code", "stdout", "stderr", "artifacts", "pagination", "duration_ms", "mime", "bytes", "ok")})
        unit = Unit(id=unit_id, kind="user", message_ids=(message["ctx"]["id"],), turn=int(message["ctx"]["turn"]), tokens=1)
        self._units.append(unit)
        self._unit_messages[unit_id] = [message]
        return unit_id

    def append_assistant(self, content: Any, *, tool_calls: Optional[List[Dict[str, Any]]] = None, meta: Optional[Dict[str, Any]] = None) -> str:
        if tool_calls:
            self._seq += 1
            group_id = f"{self.prefix}{len(self._units) + 1:06d}"
            assistant_message = {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
                "ctx": {
                    "id": f"m_{self._seq:06d}",
                    "seq": self._seq,
                    "unit": group_id,
                    "turn": self._seq,
                    "kind": "assistant",
                    "source": "assistant",
                },
            }
            unit = Unit(id=group_id, kind="tool_group", message_ids=(assistant_message["ctx"]["id"],), turn=int(assistant_message["ctx"]["turn"]), tokens=1)
            self._units.append(unit)
            self._unit_messages[group_id] = [assistant_message]
            self._pending_group = group_id
            return group_id
        self._seq += 1
        unit_id = f"{self.prefix}{len(self._units) + 1:06d}"
        message = {
            "role": "assistant",
            "content": content,
            "ctx": {
                "id": f"m_{self._seq:06d}",
                "seq": self._seq,
                "unit": unit_id,
                "turn": self._seq,
                "kind": "assistant",
                "source": "assistant",
            },
        }
        unit = Unit(id=unit_id, kind="assistant", message_ids=(message["ctx"]["id"],), turn=int(message["ctx"]["turn"]), tokens=1)
        self._units.append(unit)
        self._unit_messages[unit_id] = [message]
        return unit_id

    def append_tool_result(self, name: str, args: Any, payload: Any, *, ok: bool, meta: Optional[Dict[str, Any]] = None) -> str:
        owner = self._pending_group
        if owner is None:
            owner = f"{self.prefix}{len(self._units) + 1:06d}"
            synthetic = Unit(id=owner, kind="synthetic", message_ids=(), turn=self._seq, tokens=1)
            self._units.append(synthetic)
            self._pending_group = owner
        self._seq += 1
        message = {
            "role": "tool",
            "name": name,
            "tool_call_id": f"call_{self._seq:06d}",
            "content": payload,
            "ctx": {
                "id": f"m_{self._seq:06d}",
                "seq": self._seq,
                "unit": owner,
                "turn": self._seq,
                "kind": "tool",
                "tool": name,
                "args": args,
                "ok": bool(ok),
                "source": "tool",
            },
        }
        if meta:
            message["ctx"].update({k: v for k, v in meta.items() if k in ("path", "display", "version", "range", "lines", "total_lines", "exit_code", "stdout", "stderr", "artifacts", "pagination", "duration_ms", "mime", "bytes", "ok")})
        if owner in self._unit_messages and self._unit_messages[owner]:
            self._unit_messages[owner].append(message)
        else:
            self._unit_messages[owner] = [message]
        self._pending_group = None
        return owner

    def append_raw(self, message: Dict[str, Any]) -> str:
        ctx = dict((message or {}).get("ctx") or {})
        unit_id = str(ctx.get("unit") or f"{self.prefix}{len(self._units) + 1:06d}")
        entry = dict(message)
        entry["ctx"] = ctx
        if unit_id not in self._unit_messages:
            unit = Unit(id=unit_id, kind=str(ctx.get("kind") or "synthetic"), message_ids=(str(ctx.get("id") or ""),), turn=int(ctx.get("turn") or 0), tokens=1)
            self._units.append(unit)
        self._unit_messages.setdefault(unit_id, []).append(entry)
        return unit_id

    # ------------------------------------------------------------------ ledger
    def add_fact(self, kind: str, text: str, *, source: str, turn: int = 0, pinned: bool = True) -> str:
        return self._ledger.add_fact(kind, text, source=source, turn=turn, pinned=pinned).id

    def set_plan(self, plan: str) -> None:
        self._ledger.set_plan(plan)

    def set_note(self, key: str, value: str) -> None:
        self._ledger.set_note(key, value)

    def add_url(self, url: str, title: str = "") -> None:
        self._ledger.add_url(url, title)

    def add_saved(self, path: str, desc: str = "") -> None:
        self._ledger.add_saved(path, desc)

    def set_summary(self, text: str, meta: Optional[Dict[str, Any]] = None) -> None:
        self._ledger.set_summary(text, meta)

    @property
    def ledger(self) -> ContextLedger:
        return self._ledger

    # ------------------------------------------------------------------ instructions
    def add_instruction(self, kind: str, text: str, *, scope: str = "turn", source: str = "agent", priority: int = 0, dedupe_key: Optional[str] = None) -> str:
        if not text:
            return ""
        if dedupe_key:
            for existing in self._instructions:
                if existing.dedupe_key == dedupe_key:
                    return existing.id
        instruction = Instruction(id=f"i_{len(self._instructions) + 1:06d}", kind=kind, text=text, scope=scope, source=source, priority=priority, created_at=time.time(), dedupe_key=dedupe_key)
        self._instructions.append(instruction)
        return instruction.id

    def clear_instructions(self, *, scope: Optional[str] = None, kind: Optional[str] = None) -> int:
        before = len(self._instructions)
        self._instructions = [i for i in self._instructions if (scope is None or i.scope != scope) and (kind is None or i.kind != kind)]
        return before - len(self._instructions)

    def active_instructions(self, *, scope: Optional[str] = None) -> List[Instruction]:
        items = [i for i in self._instructions if scope is None or i.scope == scope]
        return rank_instructions(items, None)

    # ------------------------------------------------------------------ reads
    def units(self) -> List[Unit]:
        return list(self._units)

    def messages(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for unit in self._units:
            for message in self._unit_messages.get(unit.id, []):
                out.append({k: v for k, v in message.items() if k != "ctx"})
        return out

    def transcript(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for unit in self._units:
            for message in self._unit_messages.get(unit.id, []):
                out.append(copy.deepcopy(message))
        return out

    def stats(self) -> Dict[str, Any]:
        return {
            "units": len(self._units),
            "messages": sum(len(v) for v in self._unit_messages.values()),
            "facts": len(self._ledger.facts),
            "summary_chars": len(self._ledger.summary),
            "instructions": len(self._instructions),
        }

    # ------------------------------------------------------------------ persistence hooks
    def snapshot(self) -> Dict[str, Any]:
        return {
            "units": [vars(u) for u in self._units],
            "ledger": self._ledger.to_dict(),
            "messages": [copy.deepcopy(m) for m in self.transcript()],
            "instructions": [i.to_dict() for i in self._instructions],
        }

    def restore(self, data: Optional[Dict[str, Any]]) -> None:
        if not data:
            self.reset()
            return
        units = [Unit(**u) for u in data.get("units") or []]
        self._units = list(units)
        self._ledger = ContextLedger.from_dict(data.get("ledger"))
        self._unit_messages = {u.id: [] for u in self._units}
        for message in data.get("messages") or []:
            ctx = message.get("ctx") or {}
            unit_id = ctx.get("unit")
            if unit_id in self._unit_messages:
                self._unit_messages[unit_id].append(copy.deepcopy(message))
        self._instructions = [Instruction.from_dict(i) for i in data.get("instructions") or []]
        self._pending_group = None
        self._seq = 0

    def prune(self, max_units: Optional[int]) -> int:
        if max_units is None:
            return 0
        keep = int(max_units)
        if keep <= 0:
            removed = len(self._units)
            self._units = []
            self._unit_messages = {}
            return removed
        if len(self._units) <= keep:
            return 0
        removed = len(self._units) - keep
        self._units = self._units[-keep:]
        self._unit_messages = {u.id: self._unit_messages.get(u.id, []) for u in self._units}
        return removed
