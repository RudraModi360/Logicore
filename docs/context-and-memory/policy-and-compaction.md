# Policy & Compaction (`ModelProfile` & `ContextV2Policy`)

Logicore V3 computes token budgets deterministically from two layers:

1. **`ModelProfile` (`logicore/runtime/model_profile.py`)** — Resolves a model's context window, tier (`small`, `standard`, `large`), and derived token thresholds using a 4-tier priority chain.
2. **`ContextV2Policy` (`logicore/runtime/context/policy.py`)** — 17 frozen sub-dataclasses governing measurement, trigger ratios, spill thresholds, compaction, deduplication, file freshness, emergency truncation, ingestion, rendering, and telemetry.

## Installation

Both `ModelProfile` and `ContextV2Policy` ship in the core Logicore package:

```bash
pip install logicore
```

## Configuration Reference

### `ModelProfile.resolve(model_name, model_config=None)`

`ModelProfile.resolve(...)` determines the active profile in strict 4-tier priority order:

| Priority | Source Tag | Resolution Rule |
| :--- | :--- | :--- |
| **1. Explicit Config** | `"config"` | Uses values supplied in `model_config` (`context_length`, `tier`, `masking_ratio`, `compression_ratio`). |
| **2. Known Registry** | `"registry"` | Matches `KNOWN_REGISTRY` entries (`gpt-4o-mini`, `claude-3-haiku`, `llama3:8b`, `qwen2.5:7b`, `qwen3.5:0.8b`, `gemma4:cloud`, `gpt-4o`, `nemotron-3-ultra:cloud`, `claude-3-5-sonnet`, `gemini-1.5-pro`, `gemini-1.5-flash`, `gemini-2.5-pro`, `gemini-2.5-flash`). |
| **3. Name Heuristic** | `"heuristic"` | `SMALL_NAME_TAGS` (`0.5b`, `0.8b`, `1b`, `3b`, `7b`, `8b`, `mini`) -> `small` (`32768`); `LARGE_NAME_TAGS` (`pro`, `sonnet`, `opus`, `large`) -> `large` (`200000`). |
| **4. Fallback** | `"fallback"` | Defaults to `tier="standard"`, `context_length=64000`. |

### Tier Ratios & Aliases

| Tier | Accepted Aliases | `masking_ratio` | `compression_ratio` |
| :--- | :--- | :---: | :---: |
| **`small`** | `tiny` | `0.55` | `0.75` |
| **`standard`** | `medium`, `mid` | `0.65` | `0.80` |
| **`large`** | `big`, `xl` | `0.70` | `0.85` |

### Derived Token Formulas (`ctx = context_length`)

| Derived Property | Formula |
| :--- | :--- |
| `compression_threshold_tokens` | `max(1000, int(ctx * compression_ratio))` |
| `protection_threshold_tokens` | `max(1000, int(ctx * (1 - masking_ratio)))` |
| `min_prunable_tokens` | `max(500, int(ctx * 0.125))` |
| `distillation_threshold_tokens` | `max(500, int(ctx * 0.10))` |
| `distillation_excerpt_chars` | `max(200, ctx // 40)` |
| `reserved_response_tokens` | `min(4096, int(ctx * 0.25))` |
| `hard_limit_tokens` | `int((ctx - reserved_response_tokens) * (1 - 0.05))` |
| `system_prompt_max_tokens` | `min(16000, int(ctx * 0.15))` |
| `preserve_recent_count` | `clamp(ctx // 4000, 5, 40)` |

### Environment Variables

No mandatory environment variables are required for `ModelProfile` or `ContextV2Policy`; configure them via `agent.configure_context(...)`, `agent.update_context_policy(...)`, or provider `model_config` dicts.

## Configuration Parameters

### All 17 `ContextV2Policy` Sub-Dataclasses

Every sub-dataclass is frozen (`@dataclass(frozen=True)`) to prevent accidental mutation mid-turn. Pass partial nested dicts to `agent.configure_context(context_policy={...})` or `agent.update_context_policy({...})`:

| Sub-Policy Key | Dataclass | Key Fields & Defaults |
| :--- | :--- | :--- |
| `store` | `StorePolicy` | `retention_days=14`, `spill_dir_name="spill"`, `content_addressed_spill=True`, `max_snapshot_bytes=8_000_000`, `snapshot_version=2` |
| `measure` | `MeasurePolicy` | `counter_backend="auto"`, `chars_per_token=3.6`, `safety_margin=0.92`, `reserve_output_ratio=0.08`, `reserve_output_cap=10240`, `reserve_output_floor=1024`, `force_compact_ratio=0.97`, `min_prompt_tokens=2000` |
| `limits` | `LimitsPolicy` | `trigger_ratio=0.75`, `clear_target_ratio=0.62`, `keep_ratio=0.35`, `compact_overshoot_ratio=1.05`, `hard_stop_ratio=0.98` |
| `units` | `UnitsPolicy` | `recent_units_min=2`, `recent_units_max=16`, `emergency_keep_units=1` |
| `clear` | `ClearPolicy` | `min_chars=500`, `arg_shrink_threshold_chars=600`, `spill_enabled=True` |
| `compact` | `CompactPolicy` | `chunk_ratio=0.5`, `summary_max_chars=4500`, `condense_target_words=300`, `digest_enabled=True` |
| `dedupe` | `DedupePolicy` | `exact_signature=True`, `supersede_reads=True` |
| `freshness` | `FreshnessPolicy` | `max_tracked_files=200`, `version_algorithm="size_mtime"` |
| `emergency` | `EmergencyPolicy` | `passes=4`, `backoff=0.6`, `protect_roles=["user"]`, `protect_pinned_facts=True` |
| `ingestion` | `IngestionPolicy` | `max_tool_chars=5000`, `max_args_chars=4000`, `spill_before_append=True` |
| `render` | `RenderPolicy` | `one_system_message=True`, `working_state_max_chars=4500`, `sanitize_private_keys=True` |
| `ledger` | `LedgerPolicy` | `max_facts=40`, `max_notes=100`, `plan_max_chars=1200` |
| `instruction` | `InstructionPolicy` | `max_active=12`, `priority_order=["safety", "correction", "retry", "routing", "operational", "reasoning", "retrieval", "other"]` |
| `retrieval` | `RetrievalPolicy` | `enabled=False`, `max_tokens=1200` |
| `event` | `EventPolicy` | `sink="telemetry"`, `max_in_memory=500` |
| `provider` | `ProviderPolicy` | Provider-specific context window and capability overrides. |
| `tier` / `model` | `TierPolicy` / `ModelPolicy` | Per-tier ratio presets and per-model policy overrides. |

### Agent Policy Methods

| Method | Signature | Description |
| :--- | :--- | :--- |
| `configure_context` | `agent.configure_context(context_policy=None, context_profile=None, context_mode="experiment", save_transcripts=False)` | Initializes or reconfigures the Context Engine, profile, and policy. |
| `update_context_policy` | `agent.update_context_policy(partial: dict)` | Deep-merges a partial policy dict into the active frozen `ContextV2Policy` and calls `context_engine.sync_policy(...)`. |
| `context_diagnostics` | `agent.context_diagnostics() -> dict` | Returns resolved `ModelProfile`, active `ContextV2Policy` summary, budget utilization, and telemetry stats. |

## Streaming / Sync vs. Async

- **`ModelProfile.resolve()`, `configure_context()`, `update_context_policy()`, and `context_diagnostics()` are all synchronous** and safe to call before `await agent.run(...)` or between turns.
- **Compaction execution** triggered by `LimitsPolicy.trigger_ratio` or `MeasurePolicy.force_compact_ratio` runs asynchronously inside `prepare_messages()`.
- **If you need deterministic compaction without waiting for the threshold**: call `force_compact()` between turns.

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **4-Tier Automatic Model Window Detection** | Supported | Explicit config -> `KNOWN_REGISTRY` -> name-tag heuristic -> `64000` fallback. |
| **Live Mid-Session Policy Updates** | Supported | `agent.update_context_policy(partial)` updates thresholds without dropping session history. |
| **Immutable Frozen Policy Snapshots** | Supported | All 17 sub-dataclasses are frozen, preventing partial mutation bugs during async turns. |
| **Spill-Before-Append Ingestion Guard** | Supported | `IngestionPolicy.spill_before_append=True` caps raw tool outputs at `max_tool_chars=5000` before entering history. |
| **Instruction Priority Ordering** | Supported | `InstructionPolicy.priority_order` enforces `safety > correction > retry > routing > operational > reasoning > retrieval > other`. |
| **Per-Turn Dynamic Tier Re-Inference** | Unsupported | `ModelProfile` is resolved at setup or via `configure_context()`; changing models requires updating the profile explicitly. |

## Usage Recipes

### Resolving and Inspecting a `ModelProfile`

```python
from logicore.runtime.model_profile import ModelProfile

profile = ModelProfile.resolve(
    "qwen2.5:7b",
    model_config={"context_length": 32768, "tier": "small"},
)

print("Source:", profile.source)
print("Compression threshold:", profile.compression_threshold_tokens)
print("Hard limit:", profile.hard_limit_tokens)
print("Preserve recent count:", profile.preserve_recent_count)
```

### Tightening Compaction & Spill Policy for Local 8B Models

```python
from logicore import SmartAgent

agent = SmartAgent(provider="ollama", model="llama3:8b")
agent.configure_context(
    context_profile={"context_length": 16384, "tier": "small"},
    context_policy={
        "limits": {
            "trigger_ratio": 0.70,
            "clear_target_ratio": 0.55,
            "keep_ratio": 0.30,
        },
        "clear": {
            "min_chars": 350,
            "arg_shrink_threshold_chars": 400,
            "spill_enabled": True,
        },
        "compact": {
            "summary_max_chars": 2500,
            "condense_target_words": 200,
        },
        "ingestion": {
            "max_tool_chars": 3000,
            "spill_before_append": True,
        },
    },
)
```

### Updating Policy Live Mid-Session

```python
# Relax spill threshold during a code-review phase
agent.update_context_policy({
    "clear": {"min_chars": 1500},
    "ledger": {"max_facts": 60},
})

print(agent.context_diagnostics())
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`TypeError` or validation error on `update_context_policy`** | Passing an unknown sub-policy key or wrong field type. | Match the exact 17 sub-policy keys (`store`, `measure`, `limits`, `units`, `clear`, `compact`, `dedupe`, `freshness`, `emergency`, `ingestion`, `render`, `ledger`, `instruction`, `retrieval`, `event`, `provider`, `tier`/`model`). |
| **Compaction never triggers until emergency truncation** | `trigger_ratio` set higher than `hard_stop_ratio` or `force_compact_ratio`. | Keep `clear_target_ratio < trigger_ratio < force_compact_ratio < hard_stop_ratio` (defaults: `0.62 < 0.75 < 0.97 < 0.98`). |
| **Custom fine-tuned model gets `64000` context length** | Model name does not match `KNOWN_REGISTRY` or `SMALL_NAME_TAGS` / `LARGE_NAME_TAGS`. | Pass `context_profile={"context_length": <tokens>, "tier": "small"|"standard"|"large"}` explicitly. |
| **System prompt gets truncated unexpectedly** | System prompt exceeded `system_prompt_max_tokens` (`min(16000, int(ctx * 0.15))`). | Keep system instructions concise or move reference material into [Persistent Memory v2](./persistent-memory-v2.md) or [Skills](../skills/README.md). |
