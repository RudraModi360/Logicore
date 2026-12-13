"""Context v2 ingestion: tool result normalization per policy."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from logicore.runtime.context.policy import ContextV2Policy


def normalize_tool_result(
    result: Optional[Dict[str, Any]] = None,
    *,
    policy: Optional[ContextV2Policy] = None,
    prefix: bool = True,
    head_ratio: Optional[float] = None,
    tail_ratio: Optional[float] = None,
) -> Dict[str, Any]:
    """Normalize a tool result dict per the configured ingestion policy."""
    pol = policy or ContextV2Policy()
    cfg = pol.ingestion
    result = dict(result or {})
    keys = list(cfg.metadata_keys or [])
    aliases = {str(k): result.get(k) for k in keys if k in result}
    schema: Dict[str, Any] = {}
    # Copy canonical metadata keys that survived ingestion
    if keys and not cfg.strip_unknown_metadata:
        for key in result:
            if key in keys:
                schema[key] = result[key]
    elif keys and cfg.strip_unknown_metadata:
        schema = {k: result.get(k) for k in keys if k in result}
    if not schema:
        schema = {k: v for k, v in result.items() if k != "content"}

    content = result.get("content") or result.get("result") or ""
    text = str(content)
    max_chars = int(cfg.max_tool_chars or 0)
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars]
    spill = bool(cfg.spill_before_append)
    structured = dict(aliases or {})
    structured.setdefault("ok", result.get("ok", True))

    # configured truncation ratios
    hr = float(head_ratio if head_ratio is not None else cfg.tool_head_ratio or 0.6)
    tr = float(tail_ratio if tail_ratio is not None else cfg.tool_tail_ratio or 0.2)
    _ = (hr, tr)

    out = dict(result)
    out["content"] = text
    out["metadata"] = schema if schema else structured
    out["spill"] = spill
    return out
