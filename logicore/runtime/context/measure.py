"""Context measurement: counter port, measurement, tool schemas, output reserve."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from logicore.runtime.context.policy import ContextV2Policy, MeasurePolicy
from logicore.runtime.context.token_estimator import TokenEstimator


class CounterPort:
    """Protocol for token counters used by stages (S3)."""

    def count_text(self, text: str) -> int: ...

    def count_messages(self, messages: List[Dict[str, Any]]) -> int: ...

    def count_tools(self, tools: Optional[List[Dict[str, Any]]]) -> int: ...


class TokenCounterAdapter:
    """Adapter that wraps the shared TokenEstimator behind CounterPort."""

    def __init__(self, estimator: Optional[TokenEstimator] = None, policy: Optional[MeasurePolicy] = None) -> None:
        self.estimator = estimator or TokenEstimator()
        self.policy = policy or MeasurePolicy()

    def count_text(self, text: str) -> int:
        return int(self.estimator.count_tokens(text))

    def count_messages(self, messages: List[Dict[str, Any]]) -> int:
        return int(self.estimator.count_messages_tokens(messages))

    def count_tools(self, tools: Optional[List[Dict[str, Any]]]) -> int:
        if not tools:
            return 0
        total_chars = 0
        for tool in tools:
            try:
                total_chars += len(json.dumps(tool, sort_keys=True, separators=(",", ":")))
            except TypeError:
                total_chars += len(str(tool))
        chars_per_token = float(self.policy.chars_per_token or 4.0)
        schema_tokens = int((total_chars / chars_per_token) * float(self.policy.tool_schema_factor or 1.0))
        return max(schema_tokens, 0)


@dataclass
class Measurement:
    tokens: int = 0
    tool_schema_tokens: int = 0
    image_tokens: int = 0
    reserved_output_tokens: int = 0
    usable_tokens: int = 0
    prompt_limit: int = 0
    source: str = "estimator"
    warnings: Optional[List[str]] = None

    def __post_init__(self) -> None:
        if self.warnings is None:
            self.warnings = []


@dataclass
class ContextBudget:
    measurement: Measurement
    policy: ContextV2Policy
    prompt_limit: int
    trigger_tokens: float
    clear_target_tokens: float
    hard_stop_tokens: float

    @classmethod
    def from_measurement(cls, measurement: Measurement, policy: ContextV2Policy, window: Optional[int] = None) -> "ContextBudget":
        resolved_policy = policy
        reserve = int(measurement.reserved_output_tokens)
        usable = max(0, int(measurement.tokens) - reserve)
        effective_limit = int(measurement.prompt_limit) if measurement.prompt_limit else max(
            int(resolved_policy.measure.min_prompt_tokens),
            int(usable * float(resolved_policy.measure.safety_margin)) - int(measurement.tool_schema_tokens),
        )
        return cls(
            measurement=measurement,
            policy=resolved_policy,
            prompt_limit=int(effective_limit),
            trigger_tokens=float(effective_limit * float(resolved_policy.limits.trigger_ratio)),
            clear_target_tokens=float(effective_limit * float(resolved_policy.limits.clear_target_ratio)),
            hard_stop_tokens=float(effective_limit * float(resolved_policy.limits.hard_stop_ratio)),
        )


def build_measurement(
    *,
    messages: Optional[List[Dict[str, Any]]] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    images: int = 0,
    policy: Optional[ContextV2Policy] = None,
    estimator: Optional[TokenEstimator] = None,
    window: Optional[int] = None,
) -> Measurement:
    """Build a deterministic pre-request measurement from policy + estimator."""
    resolved_policy = policy or ContextV2Policy()
    port = TokenCounterAdapter(estimator=estimator, policy=resolved_policy.measure)
    messages = messages or []
    tokens = int(port.count_messages(messages))
    tool_schema_tokens = int(port.count_tools(tools))
    image_tokens = int(images) * int(resolved_policy.measure.image_tokens)
    reserve_ratio = float(resolved_policy.measure.reserve_output_ratio or 0.0)
    reserve_cap = float(resolved_policy.measure.reserve_output_cap or 0.0)
    reserve_floor = float(resolved_policy.measure.reserve_output_floor or 0.0)
    window_tokens = int(window or resolved_policy.default_window)
    reserve_tokens = resolved_policy.measure.reserve_output_tokens or int(min(reserve_cap, max(reserve_floor, reserve_ratio * window_tokens)))
    prompt_limit = max(int(resolved_policy.measure.min_prompt_tokens), int((tokens - int(reserve_tokens)) * float(resolved_policy.measure.safety_margin)) - int(tool_schema_tokens))
    return Measurement(
        tokens=tokens,
        tool_schema_tokens=tool_schema_tokens,
        image_tokens=image_tokens,
        reserved_output_tokens=int(reserve_tokens),
        usable_tokens=int(tokens - int(reserve_tokens)),
        prompt_limit=int(prompt_limit),
        source="estimator",
        warnings=[],
    )
