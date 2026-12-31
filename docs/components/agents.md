# Agents, Variants & Plugins (Moved)

The Agents, Variants & Plugins documentation has moved to [`docs/agents/`](../agents/README.md), organized into a landing page, architecture deep dive, and individual specification guides:

- **[Agents Overview & Variant Matrix](../agents/README.md)**
- **[Architecture & Turn Pipeline](../agents/architecture.md)** (`InputEnricher → Session Scope → ChatOrchestrator → ContextEngine → ResilientGateway → ToolExecutor → StorageBridge`)
- **[Core `Agent`](../agents/core-agent.md)** (7-arg core runtime, `from_components()`, fluent `configure_*()`, streaming & approvals)
- **[`BasicAgent` & `@tool`](../agents/basic-agent.md)** (custom Python functions, `BaseTool`, `create_agent()`, `chat_sync()`)
- **[`SmartAgent`](../agents/smart-agent.md)** (`"smart"` preset, solo reasoning prompt, `reason()`, `status()`)
- **[`CopilotAgent`](../agents/copilot-agent.md)** (`"copilot"` preset, `explain_code`, `review_file`, `write_code`, `fix_bug`, `discuss`)
- **[`MCPAgent`](../agents/mcp-agent.md)** (MCP servers, `tool_search_regex` deferred loading, session TTL cleanup)
- **[Retry, Failover & Self-Healing Recovery](../agents/retry-and-recovery.md)** (`ResilientGateway`, `RetryPolicy`, `RuntimeConfig`, `TurnRetryState`, `TurnRecoveryController`, `ToolExecutor` auto-heal, `FeedbackHandler`, built-in hooks)
- **[Sessions & Custom `AgentPlugin` Guide](../agents/sessions-and-plugins.md)** (`AgentSession`, `RecoveryState`, `@runtime_checkable AgentPlugin`)
