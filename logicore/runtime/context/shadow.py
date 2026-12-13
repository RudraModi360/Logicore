"""Context v2 shadow comparison: v2 view vs legacy view."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from logicore.runtime.context.policy import ContextV2Policy
from logicore.runtime.context.token_estimator import TokenEstimator


@dataclass
class ShadowComparison:
    comparable: bool = True
    structural_ok: bool = True
    v2_tokens: int = 0
    legacy_tokens: int = 0
    token_delta: int = 0
    within_tolerance: bool = True
    details: List[str] = field(default_factory=list)


def compare_views(
    v2_view: Optional[List[Dict[str, Any]]],
    legacy_view: Optional[List[Dict[str, Any]]],
    *,
    policy: Optional[ContextV2Policy] = None,
    events: Optional[Any] = None,
    token_counter: Optional[Any] = None,
) -> ShadowComparison:
    """Compare the v2 logical view against the legacy view (shadow mode)."""
    comparison = ShadowComparison()
    v2_messages = [m for m in (v2_view or []) if isinstance(m, dict)]
    legacy_messages = [m for m in (legacy_view or []) if isinstance(m, dict)]
    ok = True
    for name, messages in (("v2", v2_messages), ("legacy", legacy_messages)):
        for message in messages:
            if "ctx" in message or "full" in message:
                ok = False
                comparison.details.append(f"{name} view carries private keys")
    if policy is not None and policy.render is not None and policy.render.one_system_message:
        system_count = sum(1 for m in v2_messages if str(m.get("role") or "") == "system")
        if system_count != 1:
            ok = False
            comparison.details.append(f"v2 view system count={system_count}")
    counter = token_counter or TokenEstimator()
    comparison.v2_tokens = int(counter.count_messages_tokens(v2_messages))
    comparison.legacy_tokens = int(counter.count_messages_tokens(legacy_messages))
    comparison.token_delta = comparison.v2_tokens - comparison.legacy_tokens
    comparison.structural_ok = ok
    comparison.comparable = ok
    comparison.within_tolerance = ok and abs(comparison.token_delta) <= 0.05 * max(comparison.v2_tokens, comparison.legacy_tokens, 1)
    return comparison
