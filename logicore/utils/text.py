"""Shared text-shaping helpers used across agent, tools, and context engine."""

from __future__ import annotations

import json
import re
from typing import Any

_THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
_THINK_UNCLOSED_RE = re.compile(r"<think>.*$", re.S | re.I)


def strip_think(text: str) -> str:
    text = _THINK_RE.sub("", text or "")
    if "</think>" in text.lower():
        text = re.split(r"</think>", text, flags=re.I)[-1]
    text = _THINK_UNCLOSED_RE.sub("", text)
    return text.strip()


def extract_think(text: str) -> tuple[str, str]:
    """Return ``(visible_text, reasoning_text)`` split from inline ``<think>`` blocks."""
    raw = text or ""
    if "<think>" not in raw.lower() and "</think>" not in raw.lower():
        return raw.strip(), ""
    thoughts = []
    for match in re.finditer(r"<think>(.*?)</think>", raw, re.S | re.I):
        part = match.group(1).strip()
        if part:
            thoughts.append(part)
    remainder = _THINK_RE.sub("", raw)
    if "</think>" in remainder.lower():
        head, tail = re.split(r"</think>", remainder, maxsplit=1, flags=re.I)
        if head.strip():
            thoughts.insert(0, head.strip())
        remainder = tail
    unclosed = _THINK_UNCLOSED_RE.search(remainder)
    if unclosed:
        tail_thought = re.sub(r"^<think>", "", unclosed.group(0), flags=re.I).strip()
        if tail_thought:
            thoughts.append(tail_thought)
        remainder = remainder[:unclosed.start()]
    return remainder.strip(), "\n\n".join(thoughts).strip()


def head_tail(text: str, head: int, tail: int) -> str:
    if len(text) <= head + tail:
        return text
    omitted = len(text) - head - tail
    return text[:head] + f"\n...[{omitted} chars omitted]...\n" + (text[-tail:] if tail else "")


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def short_args(args: Any, limit: int = 120) -> str:
    try:
        raw = json.dumps(args, ensure_ascii=False, default=str)
    except Exception:
        raw = str(args)
    return clip(raw, limit)


def around(line: str, pos: int, width: int = 240) -> str:
    if len(line) <= width:
        return line
    start = max(0, pos - width // 2)
    end = min(len(line), start + width)
    return ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")
