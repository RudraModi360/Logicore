"""Zero-LLM SalienceGate — deterministic pre-LLM filter for memory deltas.

Runs before any background-LLM call. Trivial acknowledgements and empty
deltas are dropped with 0 LLM calls, which keeps local Ollama workers cheap.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from logicore.memory.config import PersistentMemoryConfig

_TRIVIAL = {
    "ok", "okay", "k", "yes", "yep", "yeah", "no", "nope", "sure", "go ahead",
    "continue", "thanks", "thank you", "thx", "great", "good", "nice",
    "perfect", "awesome", "done", "looks good", "try again", "retry",
    "got it", "understood", "alright", "fine", "cool", "wow", "hi", "hello",
    "hey", "bye", "goodbye", "test", "testing",
}
_TRIVIAL_RE = re.compile(r"^[\s\W_]+$")


def _text_of(msg: Dict[str, Any]) -> str:
    content = msg.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return str(content or "")


def is_trivial_text(text: str) -> bool:
    norm = " ".join((text or "").strip().lower().split()).strip("!.? ")
    if not norm:
        return True
    if _TRIVIAL_RE.match(norm):
        return True
    return norm in _TRIVIAL


class SalienceGate:
    """Decides whether a buffered delta is worth one background LLM call."""

    def __init__(self, config: PersistentMemoryConfig):
        self.config = config

    def delta_chars(self, delta: List[Dict[str, Any]]) -> int:
        total = 0
        for msg in delta or []:
            role = msg.get("role", "")
            if role == "system":
                continue
            if role in ("user", "assistant"):
                total += len(_text_of(msg).strip())
        return total

    def user_texts(self, delta: List[Dict[str, Any]]) -> List[str]:
        return [_text_of(m) for m in (delta or []) if m.get("role") == "user"]

    def salient_turn_count(self, delta: List[Dict[str, Any]]) -> int:
        """Count user turns carrying substantive (non-trivial) content."""
        return sum(1 for t in self.user_texts(delta) if not is_trivial_text(t) and len(t.strip()) >= 10)

    def is_salient(self, delta: List[Dict[str, Any]]) -> bool:
        if not delta:
            return False
        if self.delta_chars(delta) < self.config.min_delta_chars:
            return False
        users = self.user_texts(delta)
        if users and all(is_trivial_text(t) for t in users):
            return False
        # Only mechanical tool traffic and no substantive user/assistant text.
        substantive = [
            m for m in delta
            if m.get("role") in ("user", "assistant") and not is_trivial_text(_text_of(m))
        ]
        return bool(substantive)
