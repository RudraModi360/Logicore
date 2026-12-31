"""Tool-call fallback parser (XML/Hermes + fenced JSON) and argument normalization.

Directly ported from ``context_agent/agent.py`` and composed cleanly with
Logicore's existing ``extract_tool_calls_from_text`` and ``invalid_json_args``.
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from logicore.gateway.base import extract_tool_calls_from_text, invalid_json_args

# Some chat templates (Qwen/Hermes/GGUF) render function calls as XML inside
# `content` instead of populating native `tool_calls`. Only complete
# <tool_call>...</tool_call> blocks are recognized so ordinary prose is safe.
_TOOL_CALL_RE = re.compile(r"<\s*tool_call\b[^>]*>(.*?)<\s*/\s*tool_call\s*>", re.I | re.S)
_FUNCTION_NAME_RE = re.compile(r"<\s*function\s*=\s*([A-Za-z0-9_.-]+)\s*>", re.I)
_PARAMETER_RE = re.compile(
    r"<\s*parameter\s*=\s*([A-Za-z0-9_.-]+)\s*>(.*?)<\s*/\s*parameter\s*>",
    re.I | re.S,
)

_STRAY_MARKERS = ("<|", "<tool_call", "<invoke", "<function=")


def parse_text_tool_calls(
    text: str,
    allowed_tools: Optional[Iterable[str]] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Return ``(clean_text, calls)`` extracted from ``<tool_call>`` XML/JSON blocks.

    Handles both Qwen/Hermes XML (``<function=name><parameter=k>v</parameter>``)
    and a JSON object inside ``<tool_call>{...}</tool_call>``. Scalar parameters
    that are valid JSON (numbers, booleans, arrays, objects) are coerced; other
    values remain strings. When ``allowed_tools`` is provided, unregistered names
    are ignored so quoted examples in prose never execute.
    """
    if not text or "<tool_call" not in text.lower():
        return text, []
    allowed = set(allowed_tools) if allowed_tools is not None else None
    calls: List[Dict[str, Any]] = []
    spans: List[Tuple[int, int]] = []
    for match in _TOOL_CALL_RE.finditer(text):
        body = match.group(1) or ""
        name_match = _FUNCTION_NAME_RE.search(body)
        name = ""
        args: Dict[str, Any] = {}
        if name_match:
            name = name_match.group(1)
            for param in _PARAMETER_RE.finditer(body):
                key, raw = param.group(1), param.group(2).strip()
                value: Any = raw
                try:
                    decoded = json.loads(raw)
                    if isinstance(decoded, (int, float, bool, list, dict)):
                        value = decoded
                except (ValueError, TypeError):
                    logger.debug("Ignored exception in logicore/agent/tool_call_parser.py:%d", 60, exc_info=True)
                args[key] = value
        else:
            json_match = re.search(r"\{.*\}", body, re.S)
            if json_match:
                raw_json = json_match.group(0)
                try:
                    data = json.loads(raw_json)
                    if isinstance(data, dict):
                        name = str(data.get("name") or data.get("function") or "").strip()
                        raw_args = data.get("arguments")
                        if raw_args is None and "params" in data:
                            raw_args = data.get("params")
                        if raw_args is None and "args" in data:
                            raw_args = data.get("args")
                        if isinstance(raw_args, str) and raw_args.strip():
                            try:
                                raw_args = json.loads(raw_args)
                            except json.JSONDecodeError as exc:
                                raw_args = invalid_json_args(raw_args, exc)
                        if isinstance(raw_args, dict):
                            args = raw_args
                except (ValueError, TypeError):
                    name = ""
        if name and (allowed is None or name in allowed):
            calls.append({
                "id": f"call_xml_{name}_{len(calls)}",
                "type": "function",
                "function": {"name": name, "arguments": args},
            })
            spans.append(match.span())
    if not calls:
        return text, []
    cleaned = text
    for start, end in reversed(spans):
        cleaned = cleaned[:start] + cleaned[end:]
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip(), calls


def recover_text_tool_calls(
    text: str,
    allowed_tools: Optional[Iterable[str]] = None,
    max_calls: int = 8,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Recover text-embedded tool calls (XML/Hermes first, then fenced/bare JSON).

    Returns ``(clean_text, calls)``.
    """
    if not text or not text.strip():
        return text, []
    allowed_list = list(allowed_tools) if allowed_tools is not None else None
    cleaned, xml_calls = parse_text_tool_calls(text, allowed_tools=allowed_list)
    if xml_calls:
        return cleaned, xml_calls[:max_calls]
    json_calls = extract_tool_calls_from_text(text, allowed_list, max_calls=max_calls)
    if json_calls:
        return text, json_calls
    return text, []


def strip_stray_tool_markup(text: str) -> str:
    """Remove complete ``<tool_call>`` blocks and truncate at dangling tool markers."""
    cleaned, _ignored = parse_text_tool_calls(text or "")
    lower = cleaned.lower()
    cut = len(cleaned)
    for marker in _STRAY_MARKERS:
        idx = lower.find(marker.lower())
        if idx != -1:
            cut = min(cut, idx)
    return cleaned[:cut].rstrip()


def strip_truncated_tool_call_tail(text: str) -> str:
    """Strip an unclosed trailing ``<tool_call>...`` when a reply hit token limit."""
    if not text or "<tool_call>" not in text.lower():
        return text
    return re.sub(r"<tool_call>.*$", "", text, flags=re.S | re.I).strip()


def normalize_tool_calls(calls: Any) -> List[Dict[str, Any]]:
    """Normalize provider tool calls (nested dict, flat dict, or SDK object).

    Backfills deterministic ``id`` values when absent, preserves ``extra_content`` /
    ``thought_signature``, and converts invalid JSON argument strings into
    structured ``__invalid_json__`` diagnostic dicts so callers can emit clear
    self-repair errors instead of silently executing ``{}``.
    """
    out: List[Dict[str, Any]] = []
    for idx, call in enumerate(calls or []):
        extra = None
        thought_sig = None
        if isinstance(call, dict):
            fn = call.get("function")
            if isinstance(fn, dict):
                name = str(fn.get("name") or call.get("name") or "")
                args = fn.get("arguments")
                if args is None:
                    args = call.get("arguments", {})
                call_id = call.get("id") or fn.get("id")
            else:
                name = str(call.get("name") or call.get("tool_name") or call.get("tool") or "")
                args = call.get("arguments")
                if args is None:
                    args = call.get("args", call.get("params", {}))
                call_id = call.get("id")
            extra = call.get("extra_content")
            thought_sig = call.get("thought_signature")
        elif hasattr(call, "function"):
            fn_obj = getattr(call, "function", None)
            name = str(getattr(fn_obj, "name", "") or "") if fn_obj is not None else ""
            args = getattr(fn_obj, "arguments", {}) if fn_obj is not None else {}
            call_id = getattr(call, "id", None)
            extra = getattr(call, "extra_content", None)
            thought_sig = getattr(call, "thought_signature", None)
        else:
            continue

        if isinstance(args, str):
            raw_args = args
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError as exc:
                args = invalid_json_args(raw_args, exc)
        if not isinstance(args, dict):
            args = {}

        if not call_id:
            call_id = f"call_{name or 'tool'}_{idx}"
        normalized: Dict[str, Any] = {
            "id": str(call_id),
            "type": "function",
            "function": {"name": name, "arguments": args},
        }
        if extra:
            normalized["extra_content"] = extra
        if thought_sig is not None:
            normalized["thought_signature"] = thought_sig
        out.append(normalized)
    return out


def is_invalid_json_args(args: Any) -> bool:
    """True when ``args`` carries an ``invalid_json_args`` diagnostic payload."""
    return isinstance(args, dict) and "__invalid_json__" in args


def format_invalid_json_error(tool_name: str, args: Dict[str, Any]) -> str:
    """Build an actionable self-repair message for malformed tool-call JSON."""
    detail = str(args.get("__invalid_json_error__") or "invalid JSON")
    raw_len = int(args.get("__invalid_json_len__") or len(str(args.get("__invalid_json__") or "")))
    truncated = bool(args.get("__invalid_json_truncated__"))
    collision = bool(args.get("__invalid_json_collision__"))
    snippet = str(args.get("__invalid_json__") or "")[:180]
    hints: List[str] = []
    if collision:
        hints.append(
            "Detected '}{' — multiple JSON argument objects collided into one call. "
            "Emit each tool call as a separate entry in tool_calls with its own valid JSON object."
        )
    if truncated:
        hints.append(
            "Arguments appear truncated before the closing '}'. "
            "Keep the call smaller (or use chunked/sequential writes for large files) and re-issue."
        )
    if not hints:
        hints.append(
            "Check escaping of quotes/backslashes/newlines inside string values and re-issue valid JSON."
        )
    return (
        f"Tool '{tool_name}' received invalid JSON arguments: {detail} (raw_len={raw_len}). "
        + " ".join(hints)
        + (f"\nPreview: {snippet}" if snippet else "")
    )


__all__ = [
    "invalid_json_args",
    "parse_text_tool_calls",
    "recover_text_tool_calls",
    "strip_stray_tool_markup",
    "strip_truncated_tool_call_tail",
    "normalize_tool_calls",
    "is_invalid_json_args",
    "format_invalid_json_error",
]
