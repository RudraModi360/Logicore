"""Context v2 policy tree: dataclasses, defaults, derived math."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class StorePolicy:
    root: str = ""
    transcript_enabled: bool = True
    transcript_fsync: bool = False
    snapshot_every_n_changes: int = 1
    retention_days: int = 14
    prune_on_start: bool = True
    spill_dir_name: str = "spill"
    content_addressed_spill: bool = True
    max_snapshot_bytes: int = 8_000_000
    replay_transcript_on_restore: bool = True
    snapshot_version: int = 2


@dataclass(frozen=True)
class MeasurePolicy:
    counter_backend: str = "auto"
    chars_per_token: float = 3.6
    safety_margin: float = 0.92
    tool_schema_factor: float = 1.10
    include_tools_in_prompt_count: bool = True
    image_tokens: int = 1000
    role_overhead_tokens: int = 4
    prime_tokens: int = 3
    reserve_output_ratio: float = 0.08
    reserve_output_cap: float = 10240.0
    reserve_output_floor: float = 1024.0
    reserve_output_tokens: Optional[float] = None
    calibrate: bool = True
    calibration_min: float = 0.5
    calibration_max: float = 3.0
    calibration_ema: float = 0.0
    force_compact_ratio: float = 0.97
    tool_schema_warn_ratio: float = 0.35
    min_prompt_tokens: int = 2000
    max_prompt_tokens: Optional[float] = None


@dataclass(frozen=True)
class LimitsPolicy:
    trigger_ratio: float = 0.75
    clear_target_ratio: float = 0.62
    keep_ratio: float = 0.35
    compact_overshoot_ratio: float = 1.05
    hard_stop_ratio: float = 0.98
    per_tier: Dict[str, "TierPolicy"] = field(default_factory=dict)


@dataclass(frozen=True)
class UnitsPolicy:
    recent_units_min: int = 2
    recent_units_max: int = 16
    recent_unit_token_estimate: float = 0.0
    fallback_unit_ratio: float = 0.01
    min_unit_tokens: int = 200
    median_sample_units: int = 6
    emergency_keep_units: int = 1
    validate_on_render: bool = True


@dataclass(frozen=True)
class ClearPolicy:
    enabled: bool = True
    min_chars: int = 500
    arg_shrink_threshold_chars: int = 600
    arg_shrink_head_chars: int = 200
    spill_enabled: bool = True
    read_tools: List[str] = field(default_factory=lambda: ["read_file"])
    keep_units: Optional[int] = None
    max_units_per_pass: int = 0
    stub_preview_chars: int = 200
    stub_template: str = "{tool} {args} {chars} {preview} {path}"


@dataclass(frozen=True)
class CompactPolicy:
    enabled: bool = True
    chunk_ratio: float = 0.5
    chunk_chars_per_token: float = 3.0
    chunk_overhead_chars: int = 6500
    chunk_min_chars: int = 3000
    summary_max_chars: int = 4500
    summary_tokens: float = 900.0
    summary_min_chars: int = 80
    summary_head_ratio: float = 0.7
    condense_enabled: bool = True
    condense_target_words: int = 300
    condense_attempts: int = 1
    render_user_head: int = 2200
    render_user_tail: int = 500
    render_assistant_head: int = 1200
    render_assistant_tail: int = 200
    render_call_args_chars: int = 300
    render_result_head: int = 900
    render_result_tail: int = 300
    render_reserve_tokens: float = 700.0
    digest_enabled: bool = True
    digest_line_chars: int = 140
    digest_head: int = 1200
    digest_tail: int = 400
    digest_header: str = "\n## Auto-digest (summarizer unavailable)\n"
    idempotent_min_gain_tokens: float = 200.0
    schema: Dict[str, Any] = field(default_factory=dict)
    system_prompt_ref: str = "agent"
    exclude_setup_instructions: bool = True


@dataclass(frozen=True)
class DedupePolicy:
    enabled: bool = True
    exact_signature: bool = True
    supersede_reads: bool = True
    supersede_read_tools: List[str] = field(default_factory=lambda: ["read_file"])
    scan_window: int = 0
    duplicate_stub: str = "{tool} {args} {chars} {preview} {path}"
    supersede_stub: str = "{tool} {args} {chars} {preview} {path}"


@dataclass(frozen=True)
class FreshnessPolicy:
    enabled: bool = True
    on_ingest: bool = True
    before_render: bool = True
    refresh_min_interval_calls: int = 0
    max_tracked_files: int = 200
    mark_stale_on_restore: bool = True
    stale_stub: str = "{tool} {args} {chars} {preview} {path}"
    version_algorithm: str = "size_mtime"
    hash_algo: str = "sha1"
    hash_prefix_chars: int = 8


@dataclass(frozen=True)
class EmergencyPolicy:
    enabled: bool = True
    passes: int = 4
    backoff: float = 0.6
    clear_keep_units: int = 1
    clear_min_chars: int = 200
    truncate_attempts: int = 12
    truncate_min_chars: int = 1200
    truncate_head_divisor: int = 4
    truncate_head_floor: int = 400
    truncate_tail_divisor: int = 8
    truncate_tail_floor: int = 200
    protect_roles: List[str] = field(default_factory=lambda: ["user"])
    protect_pinned_facts: bool = True


@dataclass(frozen=True)
class IngestionPolicy:
    max_tool_chars: int = 5000
    max_unit_ratio: float = 0.30
    max_user_ratio: float = 0.25
    user_head_ratio: float = 0.70
    user_tail_ratio: float = 0.20
    tool_head_ratio: float = 0.60
    tool_tail_ratio: float = 0.20
    metadata_keys: List[str] = field(default_factory=lambda: [
        "path", "display", "version", "range", "lines", "total_lines", "exit_code",
        "stdout", "stderr", "artifacts", "pagination", "duration_ms", "mime", "bytes", "ok",
    ])
    strip_unknown_metadata: bool = False
    spill_before_append: bool = True
    max_args_chars: int = 4000


@dataclass(frozen=True)
class RenderPolicy:
    one_system_message: bool = True
    system_prompt_source: str = "agent"
    include_tools_in_system_prompt: bool = False
    ensure_first_user: bool = True
    first_user_prefix: str = "[Earlier messages were compacted into SESSION MEMORY.] Current request from the user:\n"
    memory_header: str = "\n\n=== SESSION MEMORY (background; the newest user message takes priority) ===\n"
    memory_footer: str = "\n=== END SESSION MEMORY ==="
    working_state_header: str = "[WORKING STATE - automatic bookkeeping, not written by the user. Their request is the last real user message above.]\n"
    working_state_max_chars: int = 4500
    tail_mode: str = "merge"
    tail_role: str = "user"
    ephemeral_header: str = ""
    sanitize_private_keys: bool = True
    strip_empty_messages: bool = True
    drop_roles: List[str] = field(default_factory=list)
    max_images_per_message: int = 0


@dataclass(frozen=True)
class LedgerPolicy:
    summary_in_system: bool = True
    facts_in_system: bool = True
    notes_in_system: bool = True
    max_summary_chars: int = 4500
    max_facts: int = 40
    max_fact_chars: int = 400
    max_notes_chars: int = 3000
    max_notes: int = 100
    plan_max_chars: int = 1200
    max_urls: int = 30
    urls_in_tail: int = 8
    max_saved: int = 30
    saved_in_tail: int = 6
    max_files_in_tail: int = 12
    file_line_chars: int = 220
    current_request_chars: int = 2500
    tail_separator: str = "\n\n"


@dataclass(frozen=True)
class InstructionPolicy:
    max_active: int = 12
    max_chars_per_instruction: int = 2000
    max_total_chars: int = 6000
    default_scope: str = "turn"
    dedupe_by_key: bool = True
    priority_order: List[str] = field(default_factory=lambda: [
        "safety", "correction", "retry", "routing", "operational", "reasoning", "retrieval", "other",
    ])
    drop_lowest_priority_on_overflow: bool = True


@dataclass(frozen=True)
class RetrievalPolicy:
    enabled: bool = False
    max_tokens: int = 1200
    max_items: int = 8
    source: str = "memory"
    as_instruction_kind: str = "retrieval"
    min_score: float = 0.0
    dedupe_across_turns: bool = True


@dataclass(frozen=True)
class EventPolicy:
    enabled: bool = True
    sink: str = "telemetry"
    max_in_memory: int = 500
    emit_budget_events: bool = True
    emit_stage_noops: bool = False
    include_message_ids: bool = True
    include_policy_hash: bool = True
    debug_jsonl: bool = False


@dataclass(frozen=True)
class ProviderPolicy:
    system_mode: str = "single_first"
    system_role: str = "system"
    tool_call_style: str = "openai"
    supports_multiple_system: bool = False
    coerce_tool_role: bool = False
    drop_empty_content: bool = True
    developer_role: bool = False
    tool_schema_multiplier: float = 1.0
    image_token_model: str = "fixed"


@dataclass(frozen=True)
class TierPolicy:
    window: int = 128000
    trigger_ratio: float = 0.75
    clear_target_ratio: float = 0.62
    keep_ratio: float = 0.35
    recent_units_max: int = 16
    summary_max_chars: int = 4500
    chunk_min_chars: int = 3000
    max_tool_chars: int = 5000
    reserve_output_ratio: float = 0.08


@dataclass(frozen=True)
class ModelPolicy:
    match: str
    window: Optional[int] = None
    tier: Optional[str] = None
    provider: Optional[str] = None
    aliases: List[str] = field(default_factory=list)
    max_output_tokens: Optional[int] = None
    overrides: Dict[str, Any] = field(default_factory=dict)
    priority: int = 0


@dataclass(frozen=True)
class ContextV2Policy:
    version: int = 2
    enabled: bool = True
    mode: str = "active"
    default_tier: str = "standard"
    default_window: int = 128000
    default_provider: str = "openai"
    store: StorePolicy = field(default_factory=StorePolicy)
    measure: MeasurePolicy = field(default_factory=MeasurePolicy)
    limits: LimitsPolicy = field(default_factory=LimitsPolicy)
    units: UnitsPolicy = field(default_factory=UnitsPolicy)
    clear: ClearPolicy = field(default_factory=ClearPolicy)
    compact: CompactPolicy = field(default_factory=CompactPolicy)
    dedupe: DedupePolicy = field(default_factory=DedupePolicy)
    freshness: FreshnessPolicy = field(default_factory=FreshnessPolicy)
    emergency: EmergencyPolicy = field(default_factory=EmergencyPolicy)
    ingestion: IngestionPolicy = field(default_factory=IngestionPolicy)
    render: RenderPolicy = field(default_factory=RenderPolicy)
    ledger: LedgerPolicy = field(default_factory=LedgerPolicy)
    instructions: InstructionPolicy = field(default_factory=InstructionPolicy)
    retrieval: RetrievalPolicy = field(default_factory=RetrievalPolicy)
    events: EventPolicy = field(default_factory=EventPolicy)
    providers: Dict[str, ProviderPolicy] = field(default_factory=dict)
    tiers: Dict[str, TierPolicy] = field(default_factory=dict)
    models: List[ModelPolicy] = field(default_factory=list)
    sessions: Dict[str, Dict[str, Any]] = field(default_factory=dict)
