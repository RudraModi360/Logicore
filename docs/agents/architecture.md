# Agent Architecture & Execution Internals

Logicore's `Agent` is an explicit orchestrator composed of small, single-responsibility collaborators (`InputEnricher`, `ChatOrchestrator`, `ContextEngineAdapter`, `ResilientGateway`, `ToolExecutor`, and `StorageBridge`). Every optional subsystem—storage, persistent memory, skills, planning, MCP servers, and telemetry—attaches cleanly without bloating the core constructor.

![Logicore V3 Modular Architecture](../assets/logicore-architecture.gif)

---

## Full-System Turn Pipeline

```text
User Input (str or multimodal content list)
  │
  ▼
1. Session Scope (Agent._session_scope)
  │  Acquires per-session asyncio.Lock (prevents concurrent turn races)
  │  Sets ContextVar (_active_session_id) & scoped ToolContext (workspace_root, allow_tools, task_manager)
  ▼
2. InputEnricher (logicore/agent/input_enricher.py)
  │  Resolves file/media references and multimodal payloads (checks _is_vision_enabled())
  ▼
3. Per-Session ChatOrchestrator (Agent._orchestrator_for_session)
  │  Isolates SemanticLoopGuard, FeedbackHandler, TurnRetryState, and vision status per session_id
  ▼
4. ContextEngineAdapter + ModelProfile (logicore/runtime/context/)
  │  Applies ContextV2Policy, masking/distillation/compaction, and system prompt assembly
  ▼
5. ResilientGateway → ProviderGateway → Provider SDK
  │  Streams tokens/reasoning/tool_calls into StreamEmitter (or buffers for chat())
  ▼
6. ToolExecutor & ParallelBatcher (logicore/agent/tool_executor.py)
  │  Enforces approval gates (allow_tools, approval_timeout, on_tool_approval)
  │  Executes read-only tools concurrently; serializes mutating/destructive tools
  ▼
7. Persistence & Output (StorageBridge + AgentPlugin hooks)
  │  Runs _persist_session_async() under asyncio.shield() while holding session lock
  │  Emits final StreamEventType.DONE / returns response string
```

---

## Supported Agent Classes

All built-in agent classes share the core `Agent` engine and fluent `configure_*()` / `.use()` surface:

| Class | Module | Inheritance | Core Role | Detailed Guide |
|---|---|---|---|---|
| `Agent` | `logicore.agent.base` | Base class | Zero-side-effect modular runtime (`from_components()` DI) | [Core Agent](./core-agent.md) |
| `BasicAgent` | `logicore.agent.variants.basic` | Wraps `Agent` | Fast custom-tool wrapper (`@tool`, `create_agent`, `chat_sync`) | [BasicAgent](./basic-agent.md) |
| `SmartAgent` | `logicore.agent.variants.smart` | `Agent` subclass | Multi-step reasoning (`"smart"` preset, solo prompt, `reason()`) | [SmartAgent](./smart-agent.md) |
| `CopilotAgent` | `logicore.agent.variants.copilot` | `Agent` subclass | Coding assistant (`"copilot"` preset, `review_file`, `fix_bug`, `discuss`) | [CopilotAgent](./copilot-agent.md) |
| `MCPAgent` | `logicore.agent.variants.mcp` | `Agent` subclass | MCP server client + `tool_search_regex` deferred loading | [MCPAgent](./mcp-agent.md) |

---

## Composable Internal Components (`Agent.from_components`)

Instead of subclassing `Agent` to override internal mechanics, inject custom components directly via `Agent.from_components(...)`:

| Component | Default Class | Responsibility |
|---|---|---|
| `tool_executor` | `ToolExecutor` | Tool registration, approval gating (`approval_timeout`, `allow_tools`), workspace confinement, MCP dispatch. |
| `input_enricher` | `InputEnricher` | Async multimodal & file-reference input enrichment prior to LLM dispatch. |
| `chat_orchestrator` | `ChatOrchestrator` | Iterative LLM ↔ tool loop, semantic loop detection, turn recovery, streaming emission. |

```python
from logicore.agent import Agent
from logicore.agent.tool_executor import ToolExecutor

custom_executor = ToolExecutor(approval_timeout=30.0, workspace_root="./sandbox")
agent = Agent.from_components(
    provider="ollama",
    model="qwen3:8b",
    tool_executor=custom_executor,
)
```

---

## Session Isolation & Concurrency Guarantees

1. **Stable default session**: Calling `agent.chat("...")` or `agent.stream_run("...")` without `session_id` defaults to `session_id="default"`, preserving conversation history across consecutive turns. Pass `new_session=True` to mint a fresh `session-<8hex>` ID.
2. **Per-session `asyncio.Lock`**: `_session_scope(session_id)` serializes concurrent turns on the same `session_id` while allowing distinct sessions to run concurrently on the same `Agent` instance.
3. **Per-session `ChatOrchestrator` clone**: `_orchestrator_for_session(session_id)` shallow-copies the base orchestrator with fresh `SemanticLoopGuard`, `FeedbackHandler`, and `TurnRetryState` so loop counters and vision fallbacks never bleed across sessions.
4. **Scoped `ToolContext` (`ContextVar`)**: Workspace root, `allow_tools`, `approval_timeout`, and per-session `TaskManager` are bound via `contextvars.ContextVar` (never mutating global `os.environ`).
5. **Shielded persistence**: `_persist_session_async()` wraps the threaded storage write in `asyncio.shield()` inside the session lock so a cancelled consumer cannot leave a partial write racing the next turn.
6. **Active-run guards**: `clear_session()` and `delete_session()` raise `RuntimeError` if a turn is currently running on that `session_id`.

---

## Vision Routing & Dedicated `vision_model`

`Agent.configure_vision(vision="auto", vision_model=None)` controls multimodal behavior:
- `"auto"` *(default)*: Enables image payloads when `provider.supports(ProviderCapability.VISION)` is `True` (and automatically degrades if the orchestrator records `_vision_rejected`).
- `"on"` / `"off"`: Explicitly forces vision on or off.
- `vision_model`: Accepts either a model string (resolved using the primary provider's credentials/endpoint) or an `LLMProvider` instance; `get_vision_gateway()` lazily builds and caches a `ResilientGateway` for it.

---

## 5-Layer Retry, Loop Recovery & Self-Healing

Every `Agent` automatically coordinates five complementary recovery layers—from `ResilientGateway` transport retries and failover (`agent.gateway`), through `RuntimeConfig` retry/loop/tool thresholds (`agent.runtime_config`), `TurnRetryState` one-shot per-attempt circuit breakers, `TurnRecoveryController` truncation/pivot/parrot recovery, down to idempotent `ToolExecutor` auto-retries, `FeedbackHandler` correction hints, and `register_builtin_hooks()`.

See **[Retry, Failover & Self-Healing Recovery](./retry-and-recovery.md)** for every configurable policy, threshold, environment variable, and code example.

---

## Shutdown Lifecycle (`await agent.cleanup()`)

Always call `await agent.cleanup()` before exiting long-lived apps or servers:
1. Closes all connected `MCPClientManager` server subprocesses.
2. Drains and closes attached `StorageManager` off the event loop (`drain_timeout=2.0`).
3. Flushes and stops all attached `AgentPlugin`s (such as `PersistentMemory`'s crash-safe outbox daemon) via `asyncio.to_thread(plugin.close)`.
