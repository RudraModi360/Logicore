# Persistent Memory v2 (`PersistentMemory`)

Persistent Memory v2 (`logicore/memory/`) is an opt-in `AgentPlugin` providing pull-first, KV-cache-safe, cross-session long-term memory. It freezes a compact `ACTIVE_INDEX` into the agent's prompt once per session, exposes on-demand memory tools to the model, and extracts new memories asynchronously on a dedicated background daemon thread with crash-safe outbox persistence and automatic monthly roll-ups.

> **Deep-Dive Reference**: For storage directory internals and design rationale, see [Persistent Memory v2 Architecture Reference](../persistent-memory-v2-architecture.md).

<p align="center">
    <a href="https://youtu.be/y3Kpjww_lgo">
        <img src="https://img.youtube.com/vi/y3Kpjww_lgo/maxresdefault.jpg" alt="Watch the Persistent Memory v2 Walkthrough on YouTube" width="720" />
    </a>
    <br />
    <sub>▶ <a href="https://youtu.be/y3Kpjww_lgo"><strong>Watch the Persistent Memory v2 Walkthrough on YouTube</strong></a></sub>
</p>

## Installation

Persistent Memory v2 is included in the core Logicore package. Install the provider SDK you intend to use for the background `worker_provider` (defaults to `"ollama"`):

```bash
pip install logicore
```

## Configuration Reference

### `PersistentMemory` Constructor (`logicore/memory/plugin.py`)

```python
from logicore import PersistentMemory, PersistentMemoryConfig

memory = PersistentMemory(config=PersistentMemoryConfig(...))
agent.use(memory)
```

- **Opt-in invariant**: Zero threads, zero hooks, zero tools, and zero disk writes exist until `agent.use(memory)` (which calls `memory.attach_to(agent)`) is invoked.
- **Context manager support**: `PersistentMemory` supports `with PersistentMemory(...) as memory:` and `memory.close()` / `agent.unuse(memory)` for deterministic shutdown.

### `PersistentMemoryConfig` Constructor Parameters (`logicore/memory/config.py`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `scope` | `str` | `"hybrid"` | Storage scope: `"hybrid"`, `"workspace"`, `"global"`, or `"custom"`. |
| `workspace_dir` | `str \| Path \| None` | `None` | Workspace root used for `"workspace"` and `"hybrid"` scopes (`<workspace>/.logicore/memory`). |
| `global_dir` | `str \| Path \| None` | `None` | Explicit global memory root. Overrides `LOGICORE_MEMORY_DIR` and `settings.paths.memory_dir`. |
| `custom_dir` | `str \| Path \| None` | `None` | Required when `scope="custom"`. |
| `domain_routing` | `dict[str, str] \| None` | `None` | Custom per-domain write routing overrides in `"hybrid"` mode (`"global"` or `"workspace"`). |
| `worker_provider` | `str` | `"ollama"` | Provider name used by `MemoryDaemonWorker` for background extraction and digest roll-ups. |
| `worker_model` | `str \| None` | `None` | Model name for the background worker (defaults to the provider's default model). |
| `max_retries` | `int` | `3` | Retry attempts per outbox job before moving to dead-letter log. |
| `retry_base_delay` | `float` | `1.0` | Base delay in seconds for exponential retry backoff. |
| `circuit_failure_threshold` | `int` | `5` | Consecutive worker failures required to trip the circuit breaker. |
| `circuit_cooldown_seconds` | `float` | `60.0` | Cooldown window in seconds before the circuit breaker probes recovery. |
| `max_active_index_lines` | `int` | `100` | Maximum entries kept in `ACTIVE_INDEX` before `DualConditionRollup` archives older items. |
| `retention_days` | `int` | `30` | Age threshold in days for standard roll-up eligibility. |
| `rollup_batch_size` | `int` | `25` | Minimum batch size archived during busy-month fallback roll-ups. |
| `enable_rollup` | `bool` | `True` | Enables or disables automatic `DualConditionRollup`. |
| `index_summary_max_chars` | `int` | `160` | Maximum character length of each one-line `ACTIVE_INDEX` summary. |
| `idle_flush_seconds` | `float` | `90.0` | Seconds of session inactivity before buffered deltas flush to the worker. |
| `checkpoint_salient_turns` | `int` | `6` | Number of salient turns before triggering a checkpoint flush. |
| `min_delta_chars` | `int` | `80` | Minimum delta character length required to pass `SalienceGate`. |
| `max_delta_chars` | `int` | `8000` | Buffer character cap that triggers an immediate flush. |
| `max_delta_messages` | `int` | `40` | Buffer message count cap that triggers an immediate flush. |
| `drain_timeout` | `float` | `2.0` | Default timeout in seconds when draining the worker queue on shutdown/`atexit`. |
| `read_max_chars` | `int` | `4000` | Maximum characters returned by `read_memory` in a single tool call. |
| `read_max_results` | `int` | `3` | Maximum memory files returned by a query-based `read_memory` call. |
| `enable_explicit_save_tool` | `bool` | `False` | When `True`, registers `save_memory` (`SaveMemoryTool`) alongside `read_memory`. |
| `debug` | `bool` | `False` | Enables verbose worker diagnostics. |

### Environment Variables

| Variable | Priority | Description |
| :--- | :--- | :--- |
| `LOGICORE_MEMORY_DIR` | 2nd (after explicit `global_dir`, before `settings.paths.memory_dir`) | Overrides the global Persistent Memory v2 directory path. |

## Configuration Parameters

### Storage Scopes & Hybrid Domain Routing

| Scope | Read Behavior | Write Behavior | Outbox Location |
| :--- | :--- | :--- | :--- |
| **`"hybrid"`** *(default)* | Workspace shadows global on ID/query collisions. | `GLOBAL_ROUTED_DOMAINS` (`identity`, `preferences`, `relationships`) -> `global`; all others (`knowledge`, `domain`, `operational`, `additional_learning`) -> `workspace`. Overridable via `domain_routing`. | `workspace` |
| **`"workspace"`** | Reads `<workspace>/.logicore/memory` only. | Writes all domains to `<workspace>/.logicore/memory`. | `workspace` |
| **`"global"`** | Reads global memory directory only. | Writes all domains to global memory directory. | `global` |
| **`"custom"`** | Reads `custom_dir` only. | Writes all domains to `custom_dir`. | `custom_dir` |

### Taxonomy Enums (`logicore/memory/types.py`)

| Enum | Values |
| :--- | :--- |
| **`MemoryDomain`** | `identity`, `preferences`, `relationships`, `knowledge`, `domain`, `additional_learning`, `operational` |
| **`MemoryKind`** | `fact`, `guideline`, `context`, `pointer`, `lesson` |
| **`MemoryStability`** | `stable`, `evolving`, `volatile`, `ephemeral` |
| **`MemoryScope`** | `workspace`, `global`, `custom`, `archive` |

### Background Pipeline Mechanics

1. **Startup Freeze (`attach_to`)**: Loads `ACTIVE_INDEX` once and freezes it into `agent._persistent_memory_index` (0 ms hot-path LLM overhead, KV-cache safe). Registers `read_memory` (`ReadMemoryTool`, read-only and concurrency-safe), optionally `save_memory` (`SaveMemoryTool`), an `AFTER_TURN` hook (`persistent_memory_after_turn`, `priority=150`, `< 0.2 ms` in-memory append), and `agent.context_engine.set_compaction_callback(self._on_compaction)`.
2. **Zero-LLM `SalienceGate` (`salience.py`)**: Drops empty deltas, deltas shorter than `min_delta_chars` (`80`), and trivial acknowledgements (`ok`, `thanks`, `continue`, punctuation-only) with zero LLM calls.
3. **`MemoryDaemonWorker` (`worker.py`)**: Runs on a dedicated daemon thread (`name="memory-worker"`) with its own private `asyncio` event loop.
   - Persists `extract` jobs to a crash-safe JSONL outbox (`queue/pending_jobs.jsonl`) and recovers pending jobs on startup; lightweight `touch` and `rollup_check` jobs stay in-memory.
   - Applies exponential `RetryPolicy` backoff and a circuit breaker (`circuit_failure_threshold=5`, `circuit_cooldown_seconds=60.0`). Exhausted jobs are written to `logs/worker_errors.jsonl`.
   - Enforces `is_grounded()` before saving extracted or explicit memories.
   - Registers an `atexit` drain handler using `drain_timeout`.
4. **`DualConditionRollup` (`rollup.py`)**:
   - **Condition 1**: If `active_lines <= max_active_index_lines` (`100`), keep all active entries.
   - **Condition 2**: If `active_lines > cap`, roll up non-protected entries older than `retention_days` (`30`); if still over cap (busy-month fallback), archive the oldest `max(rollup_batch_size, needed)` non-protected entries.
   - **Protected entries**: Never rolled up if `pinned=True` OR (`domain == IDENTITY` and `stability == STABLE`).
   - **Zero-data-loss ordering**: Writes the monthly digest (`arc_YYYY_MM`) atomically **before** moving raw files to `archive/files/` (falls back to a deterministic summary if the digest LLM call fails).

### Public API Methods (`PersistentMemory`)

| Method | Description |
| :--- | :--- |
| `attach_to(agent)` / `detach_from(agent)` | Attaches or detaches the plugin (normally called via `agent.use(memory)` / `agent.unuse(memory)`). |
| `close()` | Flushes pending buffers and cleanly stops `MemoryDaemonWorker`. |
| `flush(drain=True, timeout=None)` | Flushes buffered session deltas into the outbox and optionally waits for the worker to drain. |
| `reset_session(session_id=None)` | Clears in-memory delta buffers for one or all sessions. |
| `read_memory(memory_id=None, query=None, **kwargs)` | Direct Python access to the pull-first memory reader (mirrors `ReadMemoryTool`). |
| `save_memory(title, body, domain="knowledge", kind="fact", importance=0.7, pinned=False, **kwargs)` | Validates `is_grounded(body)` and writes a memory record directly. |
| `enqueue_delta(delta, session_id="default")` | Manually submits a text delta through `SalienceGate` to the worker queue. |
| `frozen_index_text()` | Returns the frozen `ACTIVE_INDEX` string currently injected into the agent prompt. |
| `health()` | Returns worker liveness, circuit breaker state, outbox depth, and error counters. |
| `stats()` | Returns active entry counts, archive counts, and extraction telemetry. |

## Streaming / Sync vs. Async

- **Hot-path agent turns (streaming and non-streaming)**: The `AFTER_TURN` hook is synchronous and non-blocking (`< 0.2 ms` in-memory buffer append), so it never stalls token streaming.
- **Background extraction**: Runs asynchronously inside `MemoryDaemonWorker`'s private event loop on its own daemon thread.
- **Direct Python methods** (`read_memory`, `save_memory`, `flush`, `health`, `stats`, `close`) are synchronous and safe to call from both sync and async code.
- **Legacy `MemoryManager`**: Retained only as a deprecated shim; migrate new code to `PersistentMemory`.

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **Opt-In Zero-Overhead Attachment** | Supported | Zero threads, tools, hooks, or files until `agent.use(PersistentMemory(...))`. |
| **KV-Cache Safe Frozen Index** | Supported | `ACTIVE_INDEX` loads once per session into `agent._persistent_memory_index`. |
| **Pull-First Concurrency-Safe Reads** | Supported | `ReadMemoryTool` (`read_memory`) is read-only and concurrency-safe. |
| **Explicit Agent-Driven Saves** | Supported (opt-in) | Set `enable_explicit_save_tool=True` to register `SaveMemoryTool` (`save_memory`). |
| **Crash-Safe JSONL Outbox & Recovery** | Supported | Pending `extract` jobs survive crashes in `queue/pending_jobs.jsonl` and replay on startup. |
| **Circuit Breaker & Dead-Letter Log** | Supported | Trips after 5 failures for 60s; exhausted jobs land in `logs/worker_errors.jsonl`. |
| **Monthly Archive Roll-Ups with Protected Entries** | Supported | `DualConditionRollup` preserves `pinned=True` and stable `identity` entries. |
| **Automatic Live Re-Injection of New Memories Mid-Session** | Unsupported (by design) | Preserves KV-cache prefix stability; newly extracted memories are readable via `read_memory` and appear in `ACTIVE_INDEX` on the next session. |
| **Ungrounded / Speculative Memory Persistence** | Unsupported (blocked) | `is_grounded()` rejects ungrounded claims in both automatic extraction and `save_memory()`. |

## Usage Recipes

### Hybrid Memory with Explicit `save_memory` Tool and Graceful Drain

```python
import asyncio
from logicore import SmartAgent, PersistentMemory, PersistentMemoryConfig

async def main():
    agent = SmartAgent(provider="openai", model="gpt-4o-mini")
    memory = PersistentMemory(
        PersistentMemoryConfig(
            scope="hybrid",
            workspace_dir="./my-project",
            worker_provider="ollama",
            worker_model="qwen2.5:7b",
            enable_explicit_save_tool=True,
        )
    )
    agent.use(memory)

    try:
        await agent.run("I prefer concise bullet points and pytest over unittest.")
        # Direct programmatic save (pinned so it is never rolled up)
        memory.save_memory(
            title="Testing Convention",
            body="This repository uses pytest with asyncio_mode=auto.",
            domain="operational",
            kind="guideline",
            importance=0.9,
            pinned=True,
        )
        print("Frozen index:\n", memory.frozen_index_text())
    finally:
        memory.flush(drain=True, timeout=5.0)
        memory.close()

asyncio.run(main())
```

### Custom Domain Routing & Health Monitoring

```python
from logicore import PersistentMemory, PersistentMemoryConfig

memory = PersistentMemory(
    PersistentMemoryConfig(
        scope="hybrid",
        domain_routing={
            "operational": "global",  # Share operational guidelines across projects
            "knowledge": "workspace",
        },
        max_active_index_lines=120,
        retention_days=45,
    )
)

# Inspect worker health and statistics
print("Health:", memory.health())
print("Stats:", memory.stats())
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **No memories are extracted after short chats** | Deltas were shorter than `min_delta_chars` (`80`) or matched trivial acknowledgements in `SalienceGate`. | Provide substantive turn content or lower `min_delta_chars`, and call `memory.flush(drain=True)` before process exit. |
| **Worker stops extracting and `health()` shows open circuit** | `worker_provider` (default `"ollama"`) is unreachable or failing (`circuit_failure_threshold=5`). | Verify the worker provider is running, check `logs/worker_errors.jsonl`, or switch `worker_provider` / `worker_model`. |
| **`ValueError` on `scope="custom"`** | `custom_dir` was omitted. | Pass `custom_dir="/path/to/memory"` when using `scope="custom"`. |
| **Newly saved memory does not appear in `frozen_index_text()` immediately** | By design, `ACTIVE_INDEX` is frozen once at `attach_to(agent)` to preserve KV-cache prefix stability. | Query the memory immediately with `read_memory(query=...)`; it will appear in `ACTIVE_INDEX` on the next session attach. |
| **`save_memory` rejects input** | Content failed the `is_grounded(body)` guard. | Pass concrete, grounded factual statements rather than empty or speculative text. |
