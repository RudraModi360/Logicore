# Context Engine & Persistent Memory v2

Logicore V3 separates **in-session context management** from **cross-session long-term memory** so agents stay fast, KV-cache friendly, and within model token budgets across arbitrarily long runs.

- The **Context Engine** (`ContextEngineAdapter` + 3-plane `ContextManager`) keeps the active conversation inside the model's context window using deterministic deduplication, staleness detection, spill-to-disk output clearing, LLM compaction, emergency backoff truncation, and live token-counter calibration.
- **`ModelProfile` & `ContextV2Policy`** resolve model context windows and expose 17 frozen policy sub-dataclasses that tune thresholds, spill limits, compaction ratios, and emergency guards at initialization or live mid-session.
- **Persistent Memory v2** (`PersistentMemory`) is an opt-in `AgentPlugin` that freezes a compact `ACTIVE_INDEX` into the system prompt once per session (zero hot-path LLM calls) and extracts durable knowledge asynchronously on a dedicated background daemon thread with crash-safe outbox persistence, a zero-LLM salience gate, circuit breaker protection, and dual-condition monthly roll-ups.

## Supported Subsystems

| Subsystem | Primary Entry Point | Scope | Live Streaming / Async | Spec |
| :--- | :--- | :--- | :--- | :--- |
| **3-Plane Context Engine** | `ContextEngineAdapter` / `ContextManager` | Per-session active window | Async `prepare_messages()` + sync inspection helpers | [Context Engine](./context-engine.md) |
| **Model Profile & Policy Engine** | `ModelProfile` / `ContextV2Policy` | Per-agent token budgets & thresholds | Sync resolution & live `update_context_policy()` | [Policy & Compaction](./policy-and-compaction.md) |
| **Persistent Memory v2** | `PersistentMemory` (`AgentPlugin`) | Cross-session (`hybrid`, `workspace`, `global`, `custom`) | Async daemon worker thread + sync `read_memory` / `flush` | [Persistent Memory v2](./persistent-memory-v2.md) |

## Architecture & Visual Walkthrough

<p align="center">
    <a href="https://youtu.be/vN-L9lY5AM4">
        <img src="https://img.youtube.com/vi/vN-L9lY5AM4/maxresdefault.jpg" alt="Watch the Logicore Context Engine & Pipeline Walkthrough on YouTube" width="720" />
    </a>
    <br />
    <sub>▶ <a href="https://youtu.be/vN-L9lY5AM4"><strong>Watch the Context Engine &amp; Pipeline Walkthrough on YouTube</strong></a></sub>
</p>

Watch the video walkthroughs (great for beginners and intermediate users learning how the 3-plane Context Engine, compaction pipeline, and Persistent Memory v2 work):
- **[Context Engine & Pipeline Walkthrough (YouTube)](https://youtu.be/vN-L9lY5AM4)** — 3-plane Context Engine, deduplication, staleness detection, spill-to-disk clearing, compaction, and live token calibration.
- **[Persistent Memory v2 Walkthrough (YouTube)](https://youtu.be/y3Kpjww_lgo)** — How pull-first cross-session memory, `ACTIVE_INDEX`, and the background worker daemon work.
- **[Logicore V3 Full Demo (YouTube)](https://youtu.be/HTziZbTYw-k)** — End-to-end Logicore V3 demo showcase.

- **[Context & Memory Architecture](./architecture.md)** — End-to-end data flow covering the 3-plane Context Engine (`FileTracker`, `WorkingState`, `SessionStore`), the 6 pluggable maintenance strategies, the compaction piggyback callback into Persistent Memory v2, KV-cache prefix stability, and the background daemon worker lifecycle.
- **[Persistent Memory v2 Deep-Dive Reference](../persistent-memory-v2-architecture.md)** — Extended design notes and storage layout reference for Persistent Memory v2.

## Subsystem Specifications

- **[Context Engine](./context-engine.md)** — `ContextEngineAdapter` facade, `ContextManager`, 3-plane state (`FileTracker`, `WorkingState`, `SessionStore`), all 6 maintenance strategies, `TokenCounter` live calibration, `ContextTelemetry`, `force_compact()`, and `memory_snapshot()`.
- **[Policy & Compaction](./policy-and-compaction.md)** — `ModelProfile` 4-tier resolution, `KNOWN_REGISTRY`, tier ratios, derived token formulas, all 17 `ContextV2Policy` sub-dataclasses, `configure_context()`, `update_context_policy()`, and `context_diagnostics()`.
- **[Persistent Memory v2](./persistent-memory-v2.md)** — `PersistentMemory` plugin lifecycle, `PersistentMemoryConfig`, 4 storage scopes and hybrid domain routing, `SalienceGate`, `MemoryDaemonWorker` (JSONL outbox, retries, circuit breaker, dead-letter log), `DualConditionRollup`, `ReadMemoryTool` / `SaveMemoryTool`, and taxonomy enums.

## Quick Start: Composing Context Policy + Persistent Memory

```python
import asyncio
from logicore import SmartAgent, PersistentMemory, PersistentMemoryConfig

async def main():
    agent = SmartAgent(
        provider="ollama",
        model="qwen2.5:7b",
    )

    # 1. Tune the 3-plane Context Engine for your model and budget
    agent.configure_context(
        context_mode="experiment",
        context_policy={
            "limits": {"trigger_ratio": 0.75, "clear_target_ratio": 0.62},
            "clear": {"min_chars": 500, "spill_enabled": True},
            "compact": {"summary_max_chars": 4500, "digest_enabled": True},
        },
        save_transcripts=True,
    )

    # 2. Attach opt-in Persistent Memory v2 (hybrid workspace + global scope)
    memory = PersistentMemory(
        PersistentMemoryConfig(
            scope="hybrid",
            worker_provider="ollama",
            enable_explicit_save_tool=True,
        )
    )
    agent.use(memory)

    try:
        response = await agent.run("Remember that we deploy staging builds on Fridays.")
        print(response)

        # Inspect live context diagnostics and memory worker health
        print("Context:", agent.context_diagnostics())
        print("Memory:", memory.health())
    finally:
        # Flush any buffered turn deltas and cleanly stop the background daemon
        memory.flush(drain=True)
        memory.close()

asyncio.run(main())
```

## Configuration Summary

| Control Surface | How to Configure | Effect |
| :--- | :--- | :--- |
| **Model window & ratios** | `ModelProfile.resolve(model_name, model_config)` or `agent.configure_context(context_profile=...)` | Sets `context_length`, `masking_ratio`, `compression_ratio`, and derived token thresholds. |
| **Fine-grained context policy** | `agent.configure_context(context_policy={...})` or `agent.update_context_policy(partial)` | Overrides any of the 17 frozen `ContextV2Policy` sub-dataclasses. |
| **Memory root directory** | `PersistentMemoryConfig(global_dir=...)` or `LOGICORE_MEMORY_DIR` | Priority: explicit `global_dir` > `LOGICORE_MEMORY_DIR` > `settings.paths.memory_dir`. |
| **Memory scope & routing** | `PersistentMemoryConfig(scope="hybrid", domain_routing={...})` | Controls whether domains write to `workspace`, `global`, or `custom` directories. |

## Related Documentation

- **[Agents, Variants & Plugins](../agents/README.md)** — How `CoreAgent` hooks `prepare_messages()`, `AFTER_TURN`, and `agent.use()` plugins into the turn loop.
- **[Storage & Persistence](../storage/README.md)** — SQLite session storage, media snapshots, and execution logs.
- **[Providers & Gateways](../providers/README.md)** — Model providers used for both the main agent loop and the Persistent Memory v2 background worker.
