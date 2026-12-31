# Context Engine & Persistent Memory v2 Architecture

Logicore V3 divides memory into two decoupled systems that coordinate through a single compaction hook:

1. **In-Session Context Engine (`logicore/runtime/context/`)** — Keeps the active prompt inside the target model's context window on every LLM turn without losing working state, file versions, or pinned facts.
2. **Cross-Session Persistent Memory v2 (`logicore/memory/`)** — Pull-first, zero-hot-path long-term memory backed by human-readable Markdown files, a frozen `ACTIVE_INDEX`, and an isolated background daemon worker.

## End-to-End Context Engine Pipeline

![Logicore Context Engine 3-Plane Architecture](../assets/context-engine-3plane-light.png)

![Context Engine Architecture](../assets/context-engine-architecture.gif)

> **Video Walkthroughs:** Prefer a visual tour before reading the code? Watch [Context Engine Journey (MP4)](../assets/animations/context-engine-journey.mp4) ([GIF preview](../assets/animations/context-engine-journey.gif)), [Context Engine Showcase (MP4)](../assets/animations/context-engine-showcase.mp4), [Blueprint 4K (MP4)](../assets/animations/context-engine-blueprint-4k.mp4), or [Logicore Context Engine 4K (MP4)](../assets/animations/logicore-context-engine-4k.mp4).

Every turn executes through `ContextEngineAdapter` (`logicore/runtime/context/compat.py`), which defaults to `mode="experiment"` and lazily delegates to `ExperimentContextAdapter` and the 3-plane `ContextManager`:

```text
Agent Turn
  │
  ▼
ContextEngineAdapter.prepare_messages(messages, session_id)
  │
  ├──► 1. Measure & Calibrate (TokenCounter + ModelProfile + ContextV2Policy)
  │       └─ Estimates text + image tokens; live-calibrated via record_usage()
  │
  ├──► 2. 6-Strategy Maintenance Pipeline (in order when budget pressure rises)
  │       ├─ OutputDedupeStrategy   ──► deduplicates identical tool outputs & supersedes older read_file
  │       ├─ FreshnessStrategy      ──► flags stale file reads when FileTracker detects disk edits
  │       ├─ OutputClearStrategy    ──► spills outputs >= min_chars (500) to disk; leaves preview stub
  │       ├─ CompactionStrategy     ──► LLM ContextSummarizer folds old history + fires on_compaction
  │       ├─ EmergencyStrategy      ──► 4-pass backoff truncation protecting user role & pinned facts
  │       └─ RepairStrategy         ──► repairs broken assistant/tool message sequences
  │
  ├──► 3. Render 3-Plane View
  │       ├─ Plane 1: FileTracker   ──► tracked file paths, size_mtime versions, eviction epochs
  │       ├─ Plane 2: WorkingState  ──► summary, pinned facts, notes, plan, goals/milestones, step ledger, visual memory
  │       └─ Plane 3: SessionStore  ──► transcripts + content-addressed spill files
  │
  └──► Provider Gateway ──► LLM Response ──► record_usage(session_id, view_messages, actual_prompt_tokens)
```

### The Three Planes

| Plane | Class | Responsibility |
| :--- | :--- | :--- |
| **File Plane** | `FileTracker` | Tracks up to `max_tracked_files` (`200`) files using `size_mtime` versions and eviction epochs so `FreshnessStrategy` can mark outdated file reads stale. |
| **Working State Plane** | `WorkingState` | Holds durable in-session state rendered into the system context: rolling `summary`, `pinned facts` (`max_facts=40`), `notes` (`max_notes=100`), `plan` (`plan_max_chars=1200`), goals/milestones, step ledger, and visual memory. |
| **Transcript & Spill Plane** | `SessionStore` | Persists optional session transcripts and content-addressed spill files (`spill_dir_name="spill"`, `retention_days=14`, `max_snapshot_bytes=8_000_000`, `snapshot_version=2`). |

## End-to-End Persistent Memory v2 Pipeline

![Persistent Memory v2 Architecture](../assets/persistent-memory-v2-architecture.gif)

Persistent Memory v2 is strictly **opt-in**: zero threads, zero hooks, zero tools, and zero disk writes exist until you call `agent.use(PersistentMemory(config))`.

```text
agent.use(PersistentMemory(config))
  │
  ├──► 1. Startup Freeze (KV-Cache Safe)
  │       └─ Loads ACTIVE_INDEX once into agent._persistent_memory_index (0 ms hot-path LLM)
  │
  ├──► 2. Tool Registration (Pull-First Reads)
  │       ├─ Registers read_memory (ReadMemoryTool: read-only, concurrency-safe)
  │       └─ Optionally registers save_memory (SaveMemoryTool when enable_explicit_save_tool=True)
  │
  ├──► 3. Hot-Path Write Capture (< 0.2 ms)
  │       ├─ AFTER_TURN hook (priority=150) appends turn delta to in-memory buffer
  │       └─ Triggers flush on: idle_flush_seconds (90s), checkpoint_salient_turns (6),
  │          max_delta_chars (8000), max_delta_messages (40), compaction callback, or close()
  │
  ├──► 4. Zero-LLM SalienceGate
  │       └─ Drops empty deltas, deltas < min_delta_chars (80), and trivial acknowledgements
  │
  └──► 5. MemoryDaemonWorker (Dedicated Daemon Thread + Private Asyncio Loop)
          ├─ Crash-safe JSONL Outbox (queue/pending_jobs.jsonl) for extract jobs
          ├─ RetryPolicy exponential backoff + Circuit Breaker (5 failures -> 60s cooldown)
          ├─ Dead-letter log (logs/worker_errors.jsonl) for exhausted jobs
          ├─ Groundedness Guard (is_grounded) before persisting facts
          └─ DualConditionRollup (merges old non-protected entries into monthly arc_YYYY_MM digests)
```

## Compaction Piggyback Integration

When `PersistentMemory.attach_to(agent)` runs, it registers `self._on_compaction` via:

```python
agent.context_engine.set_compaction_callback(self._on_compaction)
```

Whenever `CompactionStrategy` is about to fold older turns into a rolling summary, it invokes the compaction callback first. `PersistentMemory` immediately flushes the buffered session delta to the outbox before those raw turns disappear from the active context window—ensuring durable preferences, decisions, and facts are extracted before compression.

## KV-Cache Prefix Stability Invariant

Modern LLM providers cache the tokenized prompt prefix. Mutating the system prompt on every turn invalidates that cache and increases latency and cost. Logicore preserves prefix stability across both systems:

- **Persistent Memory v2** loads `ACTIVE_INDEX` **once** at `attach_to(agent)` and freezes it in `agent._persistent_memory_index`. Background extractions update files on disk for future sessions and on-demand `read_memory` calls without mutating the current session's system prompt prefix.
- **Context Engine** enforces `RenderPolicy.one_system_message=True` and `sanitize_private_keys=True`, keeping system instructions consolidated and predictable while deferring compaction until `LimitsPolicy.trigger_ratio` (`0.75`) is crossed.

## Supported Subsystems

| Subsystem | Module Path | Specification |
| :--- | :--- | :--- |
| **Context Engine Facade & 3-Plane Manager** | `logicore/runtime/context/compat.py`, `logicore/runtime/context/experiment/` | [Context Engine](./context-engine.md) |
| **Model Profile Resolver** | `logicore/runtime/model_profile.py` | [Policy & Compaction](./policy-and-compaction.md) |
| **Context V2 Policy (17 Sub-Dataclasses)** | `logicore/runtime/context/policy.py` | [Policy & Compaction](./policy-and-compaction.md) |
| **Persistent Memory v2 Plugin & Daemon** | `logicore/memory/` | [Persistent Memory v2](./persistent-memory-v2.md) |
| **Persistent Memory v2 Design Reference** | `docs/persistent-memory-v2-architecture.md` | [Deep-Dive Architecture](../persistent-memory-v2-architecture.md) |
