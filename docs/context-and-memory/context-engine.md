# Context Engine (`ContextEngineAdapter` & `ContextManager`)

The Context Engine keeps active agent conversations inside the model's context window using a 3-plane state model (`FileTracker`, `WorkingState`, `SessionStore`), 6 pluggable maintenance strategies, and live token-counter calibration.

## Installation

The Context Engine is built into the core Logicore package with no additional dependencies:

```bash
pip install logicore
```

## Configuration Reference

### `ContextEngineAdapter` Constructor & Agent Wiring

Most developers configure the Context Engine through `CoreAgent.configure_context(...)`, which initializes and configures `ContextEngineAdapter` (`logicore/runtime/context/compat.py`):

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `context_mode` | `str` | `"experiment"` | Engine mode. `"experiment"` delegates lazily to `ExperimentContextAdapter` (the 3-plane `ContextManager`). |
| `context_profile` | `ModelProfile \| dict \| None` | `None` | Explicit `ModelProfile` or config dict overriding auto-detected `context_length`, `masking_ratio`, `compression_ratio`, and `tier`. |
| `context_policy` | `ContextV2Policy \| dict \| None` | `None` | Full or partial policy mapping merged onto `ContextV2Policy` defaults (see [Policy & Compaction](./policy-and-compaction.md)). |
| `save_transcripts` | `bool` | `False` | When `True`, persists session transcripts via `SessionStore`. |

### `ContextManager` Direct Constructor (`logicore/runtime/context/experiment/`)

When instantiating the underlying 3-plane manager directly for custom harnesses or tests:

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `cfg` | `ContextConfig` | *(required)* | Resolved runtime configuration derived from `ModelProfile` and `ContextV2Policy`. |
| `counter` | `TokenCounter` | *(required)* | Token estimator (`chars_per_token=3.4` default; `3.6` under `MeasurePolicy`) with live usage calibration. |
| `llm` | `LLMProvider` | *(required)* | Provider used by `CompactionStrategy` (`ContextSummarizer`) to fold older turns. |
| `files` | `FileTracker` | *(required)* | File read/write/staleness version tracker and eviction epoch store. |
| `state` | `WorkingState` | *(required)* | In-session working state (summary, pinned facts, notes, plan, goals/milestones, step ledger, visual memory). |
| `store` | `SessionStore` | *(required)* | Transcript and content-addressed spill file store. |
| `tool_schemas` | `list[dict]` | *(required)* | Active tool JSON schemas accounted for in prompt token budgeting. |
| `on_compact` | `Callable \| None` | `None` | Optional callback fired when compaction runs (used by Persistent Memory v2 to flush turn deltas before folding). |

### Environment Variables

The Context Engine reads no mandatory environment variables; all paths and limits default from `ContextV2Policy` and `settings.paths`.

## Configuration Parameters

### Public Facade Methods (`ContextEngineAdapter`)

| Method | Sync / Async | Description |
| :--- | :--- | :--- |
| `prepare_messages(messages, session_id="default")` | `async` | Runs the 6-strategy maintenance pipeline and returns the budget-safe message list for the next LLM turn. |
| `record_usage(session_id, view_messages, actual_prompt_tokens)` | `sync` | Feeds provider-reported prompt tokens into `TokenCounter.calibrate_view(...)` to sharpen future token estimates. |
| `set_compaction_callback(callback)` | `sync` | Registers a hook invoked before/during compaction (used by `PersistentMemory`). |
| `set_tool_schemas(schemas)` | `sync` | Updates the active tool schemas included in token budget calculations. |
| `sync_policy(policy)` | `sync` | Applies a live `ContextV2Policy` update without resetting session state. |
| `force_compact(session_id="default")` | `sync` / `async`* | Forces an immediate compaction pass on the target session. |
| `memory_snapshot(session_id="default")` | `sync` | Returns a serializable snapshot of `WorkingState`, tracked files, and budget metadata. |
| `get_budget_status()` | `sync` | Returns current token budget utilization, thresholds, and active ratio status. |
| `get_session_context(session_id="default")` | `sync` | Returns the underlying session context container for inspection. |
| `bind_session_messages(session_id, messages)` | `sync` | Binds an external message list to a session ID. |
| `delete_session(session_id)` | `sync` | Releases in-memory context state for a session. |
| `inject_hint(messages, message)` | `sync` | Injects a prioritized system/instruction hint into the message stream. |
| `remove_hint(messages, hint)` | `sync` | Removes a previously injected hint from the message stream. |
| `agent_vision_enabled(session_id=None)` | `sync` | Reports whether vision/multimodal accounting is active for the session. |
| `note_vision_event(session_id, action, **details)` | `sync` | Records a multimodal/visual memory event into `WorkingState`. |

### The 6 Pluggable Maintenance Strategies

| Strategy | Trigger Condition | Behavior |
| :--- | :--- | :--- |
| **`OutputDedupeStrategy`** | Always active (`DedupePolicy`) | Removes duplicate tool outputs with identical signatures (`exact_signature=True`) and supersedes older `read_file` outputs for the same path (`supersede_reads=True`). |
| **`FreshnessStrategy`** | File modified on disk (`FreshnessPolicy`) | Checks `FileTracker` (`size_mtime` versions, up to `max_tracked_files=200`) and marks outdated file-read tool outputs as stale so the model does not rely on old contents. |
| **`OutputClearStrategy`** | Output >= `min_chars` (`500`) under budget pressure (`ClearPolicy`) | Spills large tool outputs to content-addressed files under `spill/` (`spill_enabled=True`) and replaces inline content with a compact preview stub; shrinks large tool call arguments over `arg_shrink_threshold_chars` (`600`). |
| **`CompactionStrategy`** | Prompt crosses `trigger_ratio` (`0.75`) (`CompactPolicy`) | Runs LLM-backed `ContextSummarizer` to fold older turns into `WorkingState.summary` (`summary_max_chars=4500`, `condense_target_words=300`), writes to `episodic_sink`, and fires `on_compaction`. |
| **`EmergencyStrategy`** | Prompt still above `hard_stop_ratio` (`0.98`) (`EmergencyPolicy`) | Runs up to `passes=4` backoff truncation passes (`backoff=0.6`) while protecting `user` role messages (`protect_roles=["user"]`) and `pinned` working-state facts (`protect_pinned_facts=True`). |
| **`RepairStrategy`** | Post-maintenance validation | Repairs orphaned tool calls, missing tool results, or broken role alternations before sending messages to the provider. |

### Telemetry (`ContextTelemetry` & `MaintainPass`)

Every `prepare_messages()` cycle records a `MaintainPass` event categorized as `compressed`, `masked`, `emergency`, or `skipped`. Inspect recent history with:
- `telemetry.recent(count=6)` — Last `N` maintenance passes.
- `telemetry.summary()` — Aggregate counts and token savings across the session.

## Streaming / Sync vs. Async

- **Message preparation (`prepare_messages`) is `async`** because `CompactionStrategy` invokes the configured `LLMProvider` to summarize older turns when the compaction threshold is reached.
- **State inspection, calibration, and hint helpers are synchronous** (`record_usage`, `get_budget_status`, `memory_snapshot`, `sync_policy`, `inject_hint`, `remove_hint`).
- **If running in synchronous Python scripts**: wrap calls in `asyncio.run(...)` or call the agent through `agent.run_sync(...)` where available; `prepare_messages()` does not have a blocking sync wrapper.
- **Streaming compatibility**: Context maintenance runs **before** each streaming or non-streaming LLM call; streamed response deltas are appended after completion and calibrated via `record_usage()` once provider usage metadata arrives.

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **3-Plane State Separation** | Supported | Dedicated `FileTracker`, `WorkingState`, and `SessionStore` planes. |
| **Content-Addressed Spill to Disk** | Supported | Large tool outputs spill to `spill/` with preview stubs; original content stays retrievable. |
| **Live Token Counter Calibration** | Supported | `TokenCounter.calibrate_view(text_estimated, raw_image_estimated, actual)` adapts estimation ratio from real provider token counts. |
| **File Staleness Detection** | Supported | `size_mtime` tracking via `FileTracker` flags stale `read_file` outputs automatically. |
| **Compaction Callback Hook** | Supported | `set_compaction_callback()` lets plugins (such as Persistent Memory v2) flush raw turns before folding. |
| **Emergency Role & Fact Protection** | Supported | `EmergencyStrategy` preserves `user` messages and pinned facts during multi-pass truncation. |
| **Automatic Semantic Vector Retrieval in Context Engine** | Unsupported (disabled by default) | `RetrievalPolicy.enabled` defaults to `False`; use [Persistent Memory v2](./persistent-memory-v2.md) for cross-session retrieval. |
| **Mid-Stream Context Compaction** | Unsupported | Compaction executes between turns inside `prepare_messages()`, never mid-token during an active stream. |

## Usage Recipes

### Inspecting Live Diagnostics and Budget Status

```python
from logicore import SmartAgent

agent = SmartAgent(provider="ollama", model="qwen2.5:7b")
agent.configure_context(context_mode="experiment", save_transcripts=True)

# After one or more turns:
diagnostics = agent.context_diagnostics()
budget = agent.context_engine.get_budget_status()
snapshot = agent.context_engine.memory_snapshot(session_id="default")

print("Diagnostics:", diagnostics)
print("Budget:", budget)
print("Working state keys:", list(snapshot.keys()))
```

### Registering a Custom Compaction Callback

```python
def on_before_compact(session_id, messages_to_compact):
    print(f"Compacting {len(messages_to_compact)} messages in session {session_id}")

agent.context_engine.set_compaction_callback(on_before_compact)
```

### Calibrating Token Estimates with Actual Provider Usage

```python
# Called automatically by CoreAgent after each LLM response;
# call manually when building a custom loop around ContextEngineAdapter.
agent.context_engine.record_usage(
    session_id="default",
    view_messages=prepared_messages,
    actual_prompt_tokens=14_820,
)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Context compacts too early on a large-context model** | Model name not in `KNOWN_REGISTRY`, falling back to `standard` (`64000`). | Pass explicit `context_profile={"context_length": 128000, "tier": "large"}` to `agent.configure_context(...)`. |
| **Provider returns context-length exceeded error** | Estimated `chars_per_token` was too optimistic before calibration, or `safety_margin` is too high. | Ensure `record_usage()` is called after every turn, or lower `measure.safety_margin` (default `0.92`) and `limits.trigger_ratio` (default `0.75`). |
| **Tool output replaced by a stub when full text was needed** | `OutputClearStrategy` spilled outputs `>= 500` chars under pressure. | Raise `clear.min_chars` or `limits.clear_target_ratio`, or read the spilled file path printed in the stub. |
| **Stale file contents persist in long coding sessions** | More than `200` unique files were read, evicting older entries from `FileTracker`. | Increase `freshness.max_tracked_files` in `context_policy`. |
