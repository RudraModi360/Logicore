"""Endpoint error classification helpers for provider gateways."""

from __future__ import annotations

import re
from typing import Optional, Tuple

TRUNCATED_FINISH_REASONS = frozenset({
    "length",
    "max_tokens",
    "max_tokens_reached",
    "max_output_tokens",
    "token_limit",
    "incomplete",
})

_SAFETY_RE = re.compile(
    r"(content[_\s-]?filter|content[_\s-]?policy|safety|moderation|"
    r"policy[_\s-]?violation|unsafe|prohibited|blocked by safety|"
    r"responsible\s+ai|harmful|hate\s+speech|sexual\s+content)",
    re.I,
)

_IMAGE_CAP_RE = re.compile(
    r"(image[_\s-]?(?:input|url|data|part|content)?.*(?:not\s+support|unsupported|invalid|disabled|expected\s+text|must\s+be\s+a\s+string)|"
    r"(?:does|do)\s+not\s+support\s+(?:image|vision|multimodal|media)|"
    r"unknown\s+(?:variant|type).*image|"
    r"vision.*not\s+support|"
    r"multimodal.*not\s+support|"
    r"model\s+is\s+not\s+a\s+vlm|"
    r"missing\s+image\s+projector|"
    r"mmproj)",
    re.I,
)

_CONTEXT_LEN_RE = re.compile(
    r"(context[_\s-]?length|maximum\s+context|too\s+many\s+tokens|"
    r"prompt\s+is\s+too\s+long|exceeds?\s+(?:the\s+)?(?:context|token)\s+limit|"
    r"context\s+window\s+exceeded)",
    re.I,
)

_PARAM_UNSUPPORTED_RE = re.compile(
    r"(unrecognized\s+request\s+argument|unknown\s+parameter|unsupported\s+parameter|"
    r"extra\s+inputs?\s+are\s+not\s+permitted|not\s+supported\s+with\s+this\s+model)",
    re.I,
)

_RATE_LIMIT_RE = re.compile(r"(rate[_\s-]?limit|too\s+many\s+requests|quota\s+exceeded)", re.I)
_AUTH_RE = re.compile(r"(invalid[_\s-]?api[_\s-]?key|unauthorized|authentication|forbidden)", re.I)


def extract_error_info(exc: BaseException) -> Tuple[Optional[int], str]:
    """Return ``(status_code, normalized_text)`` from an SDK or HTTP exception."""
    from .base import _endpoint_error_info

    status, snippet = _endpoint_error_info(exc)
    combined = f"{exc} {snippet}".strip()
    return status, combined


def is_truncated_reason(finish_reason: Optional[str]) -> bool:
    if not finish_reason:
        return False
    norm = str(finish_reason).strip().lower()
    if norm in TRUNCATED_FINISH_REASONS:
        return True
    # Handle SDK enum strings like "FinishReason.MAX_TOKENS"
    tail = norm.rsplit(".", 1)[-1]
    return tail in TRUNCATED_FINISH_REASONS


def is_safety_error(exc: BaseException) -> bool:
    """Return True if the error indicates moderation/safety filtering."""
    _status, text = extract_error_info(exc)
    return bool(_SAFETY_RE.search(text))


def is_image_capability_error(exc: BaseException) -> bool:
    """Return True only when an endpoint rejects image input as unsupported.

    Safety/moderation blocks return False so callers never silently strip
    images and retry past a policy refusal.
    """
    status, text = extract_error_info(exc)
    if _SAFETY_RE.search(text):
        return False
    if status is not None and status not in (400, 404, 415, 422):
        return False
    return bool(_IMAGE_CAP_RE.search(text)) or (
        "must be a string" in text.lower() and "content" in text.lower()
    )


def classify_endpoint_error(exc: BaseException) -> str:
    """Classify an endpoint failure into a canonical recovery category."""
    status, text = extract_error_info(exc)
    if _SAFETY_RE.search(text):
        return "safety_moderation"
    if status in (401, 403) or _AUTH_RE.search(text):
        return "auth"
    if status == 429 or _RATE_LIMIT_RE.search(text):
        return "rate_limit"
    if _IMAGE_CAP_RE.search(text) or ("must be a string" in text.lower() and "content" in text.lower()):
        return "image_capability"
    if _CONTEXT_LEN_RE.search(text):
        return "context_length"
    if status in (400, 422) and _PARAM_UNSUPPORTED_RE.search(text):
        return "param_unsupported"
    if status is not None and status >= 500:
        return "transient"
    if status == 408 or isinstance(exc, TimeoutError):
        return "timeout"
    return "unknown"
