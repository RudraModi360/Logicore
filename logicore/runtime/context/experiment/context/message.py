"""Pure helpers over the conversation message list."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


def public_message(m: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(m)
    # The trace keeps the reasoning (it explains why a call was made), but raw
    # oversized in-memory backups are dropped: full payloads live in spill/ or transcript.jsonl.
    if "_meta" in out:
        out["_meta"] = {k: v for k, v in out["_meta"].items() if k not in ("full", "full_args")}
    return out


def _reasoning_of(m: Dict[str, Any]) -> str:
    """Chain-of-thought stored beside a message, under either accepted name."""
    value = m.get("reasoning_content")
    if not value:
        value = m.get("reasoning")
    return value if isinstance(value, str) else ""


def cap_reasoning(text: str, limit: int) -> str:
    """Bound the echoed reasoning so it cannot crowd out the real context.

    A full chain of thought can run thousands of tokens. Only its tail carries
    the decision the model actually acts on, so keep head + tail and mark the cut.
    The result never exceeds ``limit`` characters, marker included.
    """
    text = (text or "").strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    head = max(120, int(limit * 0.35))
    marker = f"...[reasoning trimmed {len(text) - limit} chars]..."
    # tail = limit - head - marker - the two newlines that join them
    tail = limit - head - len(marker) - 2
    if tail <= 0:
        marker = "...[reasoning trimmed]"
        tail = limit - head - len(marker) - 2
    if tail <= 0:
        return text[:limit]
    return f"{text[:head]}\n{marker}\n{text[-tail:]}"


def clean_message(m: Dict[str, Any], reasoning_chars: int = 1200) -> Dict[str, Any]:
    # Deviation (DEVIATIONS.md #5): preserve content parts and provider replay keys
    # when the hosting adapter attached them; text strategies use `content` text.
    _meta = m.get("_meta") or {}
    _parts = _meta.get("parts") if isinstance(_meta, dict) else None
    out = {"role": m["role"], "content": _parts if isinstance(_parts, list) else (m.get("content") or "")}
    if m.get("gemini_content") is not None:
        out["gemini_content"] = m["gemini_content"]
    if m.get("tool_call_ids") is not None:
        out["tool_call_ids"] = m["tool_call_ids"]
    if m.get("thought_signature") is not None:
        out["thought_signature"] = m["thought_signature"]
    if m.get("tool_calls"):
        out["tool_calls"] = m["tool_calls"]
    if m["role"] == "tool" and m.get("tool_name"):
        out["tool_name"] = m["tool_name"]
    if m["role"] == "tool" and (m.get("_meta") or {}).get("tool_call_id"):
        out["tool_call_id"] = m["_meta"]["tool_call_id"]
    # Echo the assistant's own reasoning back: servers that split chain-of-thought
    # (Splash/llama.cpp/vLLM) otherwise re-derive it from scratch every turn.
    if m.get("role") == "assistant":
        reasoning = cap_reasoning(_reasoning_of(m), reasoning_chars)
        if reasoning:
            out["reasoning_content"] = reasoning
    return out


def message_units(history: List[Dict[str, Any]]) -> List[Tuple[int, int]]:
    """Indivisible groups: a user msg, a final assistant msg, or assistant(tool_calls)+its results."""
    out, h, i = [], history, 0
    while i < len(h):
        if h[i]["role"] == "assistant" and h[i].get("tool_calls"):
            end = min(len(h), i + 1 + len(h[i]["tool_calls"]))
            out.append((i, end))
            i = end
        else:
            out.append((i, i + 1))
            i += 1
    return out


def content_text(content: Any) -> str:
    """Plain text of a message content that may be str or OpenAI-style parts."""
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


def message_images(m: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Image descriptors attached to a stored message (`_meta["images"]`)."""
    imgs = ((m or {}).get("_meta") or {}).get("images") or []
    return [i for i in imgs if isinstance(i, dict)]


def image_placeholder(img: Dict[str, Any]) -> str:
    name = img.get("source_name") or img.get("path") or "image"
    dims = f"{img.get('width')}x{img.get('height')}" if img.get("width") else "?"
    return f"[image: {name} ({dims}) — cleared; call view_image('{img.get('path', '')}') only if missing from notes or needing a closer crop]"


def stub_message(m: Dict[str, Any], text: str) -> None:
    meta = m.setdefault("_meta", {})
    # Keep the original text available to the compaction summariser so a stub
    # never destroys the only copy of a finding (freshness/dedupe stubs used
    # to overwrite content without saving it).
    if "full" not in meta:
        meta["full"] = content_text(m.get("content") or "")
    meta["stubbed"] = True
    # A stubbed observation must not keep sending its (possibly large) image.
    if meta.get("images"):
        meta.setdefault("images_cleared", meta.pop("images"))
    m["content"] = text
