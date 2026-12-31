"""Policy validation and policy-mapping errors."""

from __future__ import annotations

from typing import Any, Dict, List

from logicore.runtime.context.policy import ContextV2Policy


class PolicyValidationError(ValueError):
    """Raised when policy input contains an unknown or malformed key."""


_GROUP_FIELDS: Dict[str, tuple] = {
    "store": ("root", "transcript_enabled", "transcript_fsync", "snapshot_every_n_changes", "retention_days", "prune_on_start", "spill_dir_name", "content_addressed_spill", "max_snapshot_bytes", "replay_transcript_on_restore", "snapshot_version"),
    "measure": ("counter_backend", "chars_per_token", "safety_margin", "tool_schema_factor", "include_tools_in_prompt_count", "image_tokens", "role_overhead_tokens", "prime_tokens", "reserve_output_ratio", "reserve_output_cap", "reserve_output_floor", "reserve_output_tokens", "calibrate", "calibration_min", "calibration_max", "calibration_ema", "force_compact_ratio", "tool_schema_warn_ratio", "min_prompt_tokens", "max_prompt_tokens"),
    "limits": ("trigger_ratio", "clear_target_ratio", "keep_ratio", "compact_overshoot_ratio", "hard_stop_ratio", "per_tier"),
    "units": ("recent_units_min", "recent_units_max", "recent_unit_token_estimate", "fallback_unit_ratio", "min_unit_tokens", "median_sample_units", "emergency_keep_units", "validate_on_render"),
    "clear": ("enabled", "min_chars", "arg_shrink_threshold_chars", "arg_shrink_head_chars", "spill_enabled", "read_tools", "keep_units", "max_units_per_pass", "stub_preview_chars", "stub_template"),
    "compact": ("enabled", "chunk_ratio", "chunk_chars_per_token", "chunk_overhead_chars", "chunk_min_chars", "summary_max_chars", "summary_tokens", "summary_min_chars", "summary_head_ratio", "condense_enabled", "condense_target_words", "condense_attempts", "render_user_head", "render_user_tail", "render_assistant_head", "render_assistant_tail", "render_call_args_chars", "render_result_head", "render_result_tail", "render_reserve_tokens", "digest_enabled", "digest_line_chars", "digest_head", "digest_tail", "digest_header", "idempotent_min_gain_tokens", "schema", "system_prompt_ref", "exclude_setup_instructions"),
    "dedupe": ("enabled", "exact_signature", "supersede_reads", "supersede_read_tools", "scan_window", "duplicate_stub", "supersede_stub"),
    "freshness": ("enabled", "on_ingest", "before_render", "refresh_min_interval_calls", "max_tracked_files", "mark_stale_on_restore", "stale_stub", "version_algorithm", "hash_algo", "hash_prefix_chars"),
    "emergency": ("enabled", "passes", "backoff", "clear_keep_units", "clear_min_chars", "truncate_attempts", "truncate_min_chars", "truncate_head_divisor", "truncate_head_floor", "truncate_tail_divisor", "truncate_tail_floor", "protect_roles", "protect_pinned_facts"),
    "ingestion": ("max_tool_chars", "max_unit_ratio", "max_user_ratio", "user_head_ratio", "user_tail_ratio", "tool_head_ratio", "tool_tail_ratio", "metadata_keys", "strip_unknown_metadata", "spill_before_append", "max_args_chars"),
    "render": ("one_system_message", "system_prompt_source", "include_tools_in_system_prompt", "ensure_first_user", "first_user_prefix", "memory_header", "memory_footer", "working_state_header", "working_state_max_chars", "tail_mode", "tail_role", "ephemeral_header", "sanitize_private_keys", "strip_empty_messages", "drop_roles", "max_images_per_message"),
    "ledger": ("summary_in_system", "facts_in_system", "notes_in_system", "max_summary_chars", "max_facts", "max_fact_chars", "max_notes_chars", "max_notes", "plan_max_chars", "max_urls", "urls_in_tail", "max_saved", "saved_in_tail", "max_files_in_tail", "file_line_chars", "current_request_chars", "tail_separator"),
    "instructions": ("max_active", "max_chars_per_instruction", "max_total_chars", "default_scope", "dedupe_by_key", "priority_order", "drop_lowest_priority_on_overflow"),
    "retrieval": ("enabled", "max_tokens", "max_items", "source", "as_instruction_kind", "min_score", "dedupe_across_turns"),
    "events": ("enabled", "sink", "max_in_memory", "emit_budget_events", "emit_stage_noops", "include_message_ids", "include_policy_hash", "debug_jsonl"),
}

_ROOT_KEYS = {
    "version", "enabled", "mode", "default_tier", "default_window", "default_provider",
    "providers", "tiers", "models", "sessions",
}
_KNOWN_GROUPS = set(_GROUP_FIELDS) | {
    "providers", "tiers", "models", "sessions",
}


def _known_group_fields(group: str) -> tuple:
    if group in _GROUP_FIELDS:
        return _GROUP_FIELDS[group]
    if group in ("providers", "tiers", "models", "sessions"):
        return ()
    return ()


def validate_policy(policy: ContextV2Policy) -> List[str]:
    errors: List[str] = []
    for name, fields in _GROUP_FIELDS.items():
        section = getattr(policy, name, None)
        if section is None:
            errors.append(f"policy.{name} must be a policy object")
            continue
        if not hasattr(section, "__dataclass_fields__"):
            continue
        for field_name in fields:
            if field_name not in type(section).__dataclass_fields__:
                errors.append(f"policy.{name}.{field_name} is not a known field")
    return errors


def validate_flat_keys(flat: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    for key, value in flat.items():
        parts = str(key).split(".")
        group = parts[0]
        field_name = parts[-1]
        if group in _GROUP_FIELDS or group in ("providers", "tiers", "models", "sessions"):
            known = _known_group_fields(group)
            if known and field_name not in known:
                errors.append(f"unknown policy key: {key}")
            continue
        if group in _ROOT_KEYS:
            continue
        errors.append(f"unknown policy key: {key}")
    return errors


def validate_mapping_keys(mapping: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    for key, value in mapping.items():
        key_str = str(key)
        if not isinstance(value, dict):
            parts = key_str.split(".")
            group = parts[0]
            field_name = parts[-1] if len(parts) > 1 else key_str
            if group in _GROUP_FIELDS or group in ("providers", "tiers", "models", "sessions"):
                known = _known_group_fields(group)
                if known and field_name not in known:
                    errors.append(f"unknown policy key: {key_str}")
                continue
            if group in _ROOT_KEYS:
                continue
        errors.append(f"unknown policy key: {key_str}")
    return errors
