"""Normalized chat reply returned by an LLM adapter."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Dict, Optional

_TRUNCATED_REASONS = frozenset({"length", "max_tokens", "max_tokens_reached", "token_limit"})


def invalid_json_args(raw_args: str, exc: json.JSONDecodeError) -> Dict[str, Any]:
    """Structured error payload for unparseable tool-call arguments."""
    stripped = raw_args.strip()
    return {
        "__invalid_json__": raw_args[:300],
        "__invalid_json_error__": f"{exc.msg} (at char {exc.pos} of {len(raw_args)})",
        "__invalid_json_len__": len(raw_args),
        "__invalid_json_truncated__": bool(stripped and not stripped.endswith("}")),
    }


def message_reasoning(message: Dict[str, Any]) -> Optional[str]:
    """The reasoning text a backend put beside ``content``, if any.

    Local reasoning servers (Splash, llama.cpp, vLLM) split chain-of-thought
    into its own field so a client never renders it as an answer. That is the
    field those models actually spend their output budget on, so a caller that
    ignores it sees an "empty response" from a model that was mid-thought.
    """
    if not isinstance(message, dict):
        return None
    for key in ("reasoning_content", "reasoning", "thinking_content"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def completion_reasoning_tokens(usage: Any) -> Optional[int]:
    """Backend-reported tokens spent on reasoning (vLLM/Splash detail block)."""
    if not isinstance(usage, dict):
        return None
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict):
        value = details.get("reasoning_tokens")
        if isinstance(value, int):
            return value
    return None


@dataclass
class LLMReply:
    message: Dict[str, Any]
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    # Timing reported by the backend where available.
    tokens_per_second: Optional[float] = None
    time_to_first_token: Optional[float] = None
    prefill_tokens_per_second: Optional[float] = None
    duration: Optional[float] = None
    # --- reasoning models (Qwen3.x via Splash / llama.cpp / vLLM) ---
    reasoning: Optional[str] = None          # kept out of `message` on purpose
    finish_reason: Optional[str] = None      # "stop" | "length" | "tool_calls"
    reasoning_tokens: Optional[int] = None   # from usage completion_tokens_details

    # ------------------------------------------------------------- helpers
    @property
    def is_truncated(self) -> bool:
        """The backend cut generation off because it hit the token limit."""
        return (self.finish_reason or "").strip().lower() in _TRUNCATED_REASONS

    @property
    def is_empty(self) -> bool:
        """No visible text and no tool call: nothing to run, nothing to say."""
        content = self.message.get("content")
        text = content.strip() if isinstance(content, str) else ""
        return not text and not self.message.get("tool_calls")

    @property
    def reasoning_only(self) -> bool:
        """The reply was nothing but chain-of-thought.

        This is the Qwen3-style failure seen in the field: the model spends its
        whole ``max_tokens`` budget in the thinking block, so ``content`` is
        empty, ``tool_calls`` is missing, and only ``reasoning_content`` has
        text. Re-asking unchanged reproduces it verbatim, which is why it used
        to look like an "empty response after 3 attempts".
        """
        return self.is_empty and bool(self.reasoning)

    def empty_kind(self) -> str:
        """Why an empty reply was empty. Empty '' when it is not empty."""
        if not self.is_empty:
            return ""
        if self.reasoning_only:
            return "reasoning_only"
        if self.is_truncated:
            return "truncated"
        return "blank"

    def describe_empty(self) -> str:
        """One-line, log-friendly explanation for an empty reply."""
        kind = self.empty_kind()
        if not kind:
            return ""
        tokens = self.reasoning_tokens if self.reasoning_tokens is not None else len(self.reasoning or "")
        extra = ""
        if self.reasoning_tokens is None and self.reasoning:
            extra = " (reasoning_tokens unreported)"
        return (
            f"empty reply: {kind} (finish_reason={self.finish_reason!r}, "
            f"reasoning_chars_or_tokens={tokens}{extra})"
        )