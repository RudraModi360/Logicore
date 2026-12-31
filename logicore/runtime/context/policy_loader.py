"""Policy loader: mapping/dict -> ContextV2Policy with unknown-key errors."""

from __future__ import annotations

from typing import Any, Dict

from logicore.runtime.context.policy import ContextV2Policy
from logicore.runtime.context.policy_validation import (
    PolicyValidationError,
    validate_flat_keys,
    validate_mapping_keys,
)


def _flatten(prefix: str, value: Any, out: Dict[str, Any]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            _flatten(child, item, out)
    else:
        out[prefix] = value


def flatten_mapping(mapping: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in mapping.items():
        _flatten(str(key), value, out)
    return out


def _apply(policy: ContextV2Policy, flat: Dict[str, Any]) -> ContextV2Policy:
    for key, value in flat.items():
        parts = str(key).split(".")
        group = parts[0]
        field_name = parts[-1]
        if group in ("version", "enabled", "mode", "default_tier", "default_window", "default_provider"):
            if group == "version":
                object.__setattr__(policy, "version", int(value))
            elif group == "enabled":
                object.__setattr__(policy, "enabled", bool(value))
            elif group == "mode":
                object.__setattr__(policy, "mode", str(value))
            elif group == "default_tier":
                object.__setattr__(policy, "default_tier", str(value))
            elif group == "default_window":
                object.__setattr__(policy, "default_window", int(value))
            elif group == "default_provider":
                object.__setattr__(policy, "default_provider", str(value))
            continue
        section = getattr(policy, group, None)
        if section is None or not hasattr(section, field_name):
            raise PolicyValidationError(f"unknown policy key: {key}")
        object.__setattr__(section, field_name, value)
    return policy


class PolicyLoader:
    @staticmethod
    def from_mapping(mapping: Dict[str, Any]) -> ContextV2Policy:
        flat: Dict[str, Any] = {}
        for key, value in mapping.items():
            _flatten(str(key), value, flat)
        errors = validate_flat_keys(flat)
        if errors:
            raise PolicyValidationError("; ".join(errors))
        policy = ContextV2Policy()
        return _apply(policy, flat)

    @staticmethod
    def to_mapping(policy: ContextV2Policy) -> Dict[str, Any]:
        out: Dict[str, Any] = {"version": policy.version, "enabled": policy.enabled, "mode": policy.mode}
        out["default_tier"] = policy.default_tier
        out["default_window"] = policy.default_window
        out["default_provider"] = policy.default_provider
        for group in (
            "store", "measure", "limits", "units", "clear", "compact", "dedupe", "freshness",
            "emergency", "ingestion", "render", "ledger", "instructions", "retrieval", "events",
        ):
            out[group] = getattr(policy, group)
        return out
