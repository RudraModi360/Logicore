"""Context v2 durable ledger: rolling summary, facts, plan, notes, saved refs."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class Fact:
    id: str
    kind: str  # correction | decision | constraint | requirement | blocker
    text: str
    source: str  # user | feedback | hook | summarizer
    turn: int = 0
    pinned: bool = True


@dataclass
class ContextLedger:
    summary: str = ""
    summary_meta: Dict[str, Any] = field(default_factory=dict)
    plan: str = ""
    notes: Dict[str, str] = field(default_factory=dict)
    facts: List[Fact] = field(default_factory=list)
    urls: "OrderedDict[str, str]" = field(default_factory=OrderedDict)
    saved: List[Dict[str, Any]] = field(default_factory=list)
    files: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    current_request: str = ""

    def add_fact(self, kind: str, text: str, *, source: str, turn: int = 0, pinned: bool = True) -> Fact:
        fact = Fact(id=f"f_{len(self.facts) + 1:06d}", kind=kind, text=text, source=source, turn=turn, pinned=pinned)
        self.facts.append(fact)
        return fact

    def set_plan(self, plan: str) -> None:
        self.plan = plan or ""

    def set_note(self, key: str, value: str) -> None:
        if key:
            self.notes[str(key)] = value or ""

    def add_url(self, url: str, title: str = "") -> None:
        if url:
            self.urls[str(url)] = title or ""

    def add_saved(self, path: str, desc: str = "") -> None:
        self.saved.append({"path": path, "description": desc})

    def set_summary(self, text: str, meta: Optional[Dict[str, Any]] = None) -> None:
        self.summary = text or ""
        self.summary_meta = dict(meta or {})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "summary": self.summary,
            "summary_meta": dict(self.summary_meta),
            "plan": self.plan,
            "notes": dict(self.notes),
            "facts": [
                {
                    "id": f.id,
                    "kind": f.kind,
                    "text": f.text,
                    "source": f.source,
                    "turn": f.turn,
                    "pinned": f.pinned,
                }
                for f in self.facts
            ],
            "urls": dict(self.urls),
            "saved": list(self.saved),
            "files": {k: dict(v) for k, v in self.files.items()},
            "current_request": self.current_request,
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "ContextLedger":
        if not data:
            return cls()
        ledger = cls()
        ledger.summary = str(data.get("summary") or "")
        ledger.summary_meta = dict(data.get("summary_meta") or {})
        ledger.plan = str(data.get("plan") or "")
        ledger.notes = dict(data.get("notes") or {})
        ledger.facts = [
            Fact(
                id=str(f.get("id") or f"f_{i + 1:06d}"),
                kind=str(f.get("kind") or "other"),
                text=str(f.get("text") or ""),
                source=str(f.get("source") or "agent"),
                turn=int(f.get("turn") or 0),
                pinned=bool(f.get("pinned", True)),
            )
            for i, f in enumerate(data.get("facts") or [])
        ]
        ledger.urls = OrderedDict(data.get("urls") or {})
        ledger.saved = list(data.get("saved") or [])
        ledger.files = {str(k): dict(v) for k, v in (data.get("files") or {}).items()}
        ledger.current_request = str(data.get("current_request") or "")
        return ledger
