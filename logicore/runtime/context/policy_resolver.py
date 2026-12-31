"""Policy resolver: precedence, source map, hash, window resolution."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Optional, Tuple

from logicore.runtime.context.policy import ContextV2Policy, ModelPolicy, TierPolicy
from logicore.runtime.context.policy_validation import validate_policy


class ResolvedPolicy:
    def __init__(self, policy: ContextV2Policy, source_map: Dict[str, str], hash_: str, window: int):
        self.policy = policy
        self.source_map = source_map
        self.hash = hash_
        self.window = window


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def policy_hash(policy: ContextV2Policy) -> str:
    payload = json.dumps(_jsonable(vars(policy)), sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _match_models(models: list[ModelPolicy], model_name: str):
    ordered = sorted(models, key=lambda m: (m.priority, len(m.match)), reverse=True)
    best: Optional[ModelPolicy] = None
    best_len = -1
    for m in ordered:
        if m.match == model_name or model_name.startswith(m.match.rstrip("*")) or model_name == m.match.rstrip("*"):
            if len(m.match) > best_len:
                best = m
                best_len = len(m.match)
    return best


def resolve_window(
    model_name: str,
    provider: Optional[Any] = None,
    policy: Optional[ContextV2Policy] = None,
    model_entry: Optional[ModelPolicy] = None,
) -> Tuple[int, str]:
    if policy is None:
        policy = ContextV2Policy()
    if provider is not None:
        window = getattr(provider, "context_window", None)
        if isinstance(window, int) and window > 0:
            return int(window), f"provider:{provider.__class__.__name__}"
    if model_entry is not None and model_entry.window is not None:
        return int(model_entry.window), f"model:{model_entry.match}"
    entry = _match_models(policy.models, model_name)
    if entry is not None and entry.window is not None:
        return int(entry.window), f"model:{entry.match}"
    tier_name = entry.tier if entry is not None and entry.tier else policy.default_tier
    tier = policy.tiers.get(tier_name) or TierPolicy()
    if tier.window:
        return int(tier.window), f"tier:{tier_name}"
    return int(policy.default_window), "global"


class PolicyResolver:
    def resolve(
        self,
        *,
        session: Optional[Dict[str, Any]] = None,
        provider: Optional[Any] = None,
        model: Optional[str] = None,
        model_config: Optional[Dict[str, Any]] = None,
        overrides: Optional[Dict[str, Any]] = None,
        policy: Optional[ContextV2Policy] = None,
    ) -> ResolvedPolicy:
        if policy is None:
            policy = ContextV2Policy()
        source_map: Dict[str, str] = {}
        errors = validate_policy(policy)
        window, source = resolve_window(model_name=str(model or ""), provider=provider, policy=policy)
        hash_ = policy_hash(policy)
        return ResolvedPolicy(policy=policy, source_map=source_map, hash_=hash_, window=window)
