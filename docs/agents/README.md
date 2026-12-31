# Agents, Variants & Plugins

Logicore's agent layer is built around a **minimal 7-argument core `Agent`** that performs zero disk writes, loads zero hidden tools, and spawns zero background threads by default. Production capabilities—tools, workspace permissions, context policies, vision, reasoning, skills, planning, telemetry, storage, and persistent memory—are composed explicitly via fluent `configure_*()` methods and `.use(plugin)`.

---

## Agent Variants

| Agent Class | Description | Documentation | Pre-Loaded Tools | Streaming |
|---|---|---|---|---|
| **`Agent`** (`logicore.agent.base`) | Zero-side-effect core runtime with full fluent configuration, multi-session locking, and `from_components()` DI. | [core-agent.md](./core-agent.md) | None *(opt-in)* | ✓ |
| **`BasicAgent`** (`logicore.agent.variants.basic`) | High-level wrapper for custom Python functions (`@tool`) and `BaseTool` instances, with `chat_sync()` convenience. | [basic-agent.md](./basic-agent.md) | Passed `tools` (or `"chatbot"` if none) | ✓ |
| **`SmartAgent`** (`logicore.agent.variants.smart`) | Complex multi-step reasoning agent with solo reasoning system prompt, `reason()`, and `status()`. | [smart-agent.md](./smart-agent.md) | `"smart"` preset | ✓ |
| **`CopilotAgent`** (`logicore.agent.variants.copilot`) | Coding-specialized agent (`role="copilot"`) with `explain_code()`, `review_file()`, `write_code()`, `fix_bug()`, and `discuss()`. | [copilot-agent.md](./copilot-agent.md) | `"copilot"` preset | ✓ |
| **`MCPAgent`** (`logicore.agent.variants.mcp`) | External MCP server agent with `tool_search_regex` deferred tool loading, session TTL cleanup, and MCP schema export. | [mcp-agent.md](./mcp-agent.md) | Default + MCP *(auto-deferred)* | ✓ |

---

## Architecture & Internals

- **[Architecture & Internals](./architecture.md)** — Full turn execution pipeline (`User Input → InputEnricher → Session Scope → ChatOrchestrator → ContextEngine → ResilientGateway → ToolExecutor → StorageBridge → StreamEmitter`), per-session isolation (`asyncio.Lock` + `ContextVar` + `ToolContext`), `Agent.from_components()` DI, and shutdown lifecycle.
- **[Retry, Failover & Self-Healing Recovery](./retry-and-recovery.md)** — Complete 5-layer recovery stack: `ResilientGateway` & `RetryPolicy` presets on `agent.gateway`, `RuntimeConfig` (`RetryConfig`, `LoopDetectionConfig`, `ToolConfig`), `TurnRetryState` one-shot guards, `TurnRecoveryController` (truncation, server caps, pivots, parrot detection), idempotent `ToolExecutor` auto-retries, `FeedbackHandler`, and `register_builtin_hooks()`.

---

## Per-Agent Guides

- **[Core `Agent`](./core-agent.md)** — 7-arg constructor, `from_components()`, all 9 `configure_*()` methods, retry/runtime config, full public method reference, streaming APIs, approvals, and `cleanup()`.
- **[`BasicAgent` & `@tool`](./basic-agent.md)** — Rapid custom-tool agents, `create_agent()`, `@tool` decorator, and synchronous `chat_sync()`.
- **[`SmartAgent`](./smart-agent.md)** — `"smart"` preset, solo reasoning prompt, `reason()`, and `status()`.
- **[`CopilotAgent`](./copilot-agent.md)** — `"copilot"` preset, coding helpers (`review_file`, `fix_bug`, `write_code`, `explain_code`), and isolated `discuss()`.
- **[`MCPAgent`](./mcp-agent.md)** — Connecting MCP servers, `tool_search_regex` deferred loading thresholds (`>20` MCP / `>45` total), and session TTL management.
- **[Retry, Failover & Self-Healing](./retry-and-recovery.md)** — Configuring `agent.gateway` retries/failover, `agent.runtime_config`, loop detection, truncation recovery, and built-in hooks.

---

## Fluent Configuration & Plugin Summary

All five agent classes share the same fluent chaining API (every method returns `self`):

```python
from logicore import Agent
from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager
from logicore.memory import PersistentMemory, PersistentMemoryConfig

storage = StorageManager.from_backends(
    db=SqliteBackend("./sessions.db"),
    media=LocalMediaBackend("./media"),
)
memory = PersistentMemory(PersistentMemoryConfig(scope="hybrid"))

agent = (
    Agent(provider="ollama", model="qwen3:8b", model_config={"context_length": 32768})
    .configure_prompt(custom_instructions="Be concise and verify tool outputs.")
    .configure_tools(tool_preset="smart")
    .configure_permissions(workspace_root="./workspace", allow_tools={"read_file", "search_text"})
    .configure_context(context_mode="experiment", save_transcripts=False)
    .configure_vision(vision="auto")
    .configure_reasoning("medium")
    .configure_skills(skill_roots=["./custom_skills"])
    .configure_planning(plan_mode=False, load_plan_tools=False)
    .configure_telemetry(telemetry=True, debug=False)
    .use(storage)
    .use(memory)
)
```

---

## Sessions & Building Custom Plugins

Want to inspect `AgentSession` / `RecoveryState`, manage multi-tenant session isolation, or attach custom subsystems via `agent.use(plugin)`? See **[Sessions & Custom `AgentPlugin` Guide](./sessions-and-plugins.md)**.
