# Model Context Protocol (MCP) Architecture

Logicore V3 integrates external Model Context Protocol (MCP) servers directly into the unified `ToolExecutor` dispatch pipeline while isolating server subprocesses and keeping prompt token usage bounded via `MCPAgent` deferred tool loading.

![Tools and MCP Architecture](../assets/tools-and-mcp-architecture.gif)

## End-to-End MCP Lifecycle & Tool Dispatch

```text
mcp.json / mcp_config dict
  │
  ▼
1. MCPClientManager.connect_to_servers()
   ├─ Skips any server_name starting with "logicore" (recursion guard)
   ├─ Builds minimal env from _SAFE_ENV_KEYS + server_config["env"] (no secret leakage)
   ├─ Resolves executable via shutil.which(command) or command
   └─ Spawns background asyncio.Task per server:
        stdio_client(StdioServerParameters) -> ClientSession -> session.initialize()
        ├─ Waits up to 10.0s for ready_event
        └─ Calls session.list_tools() -> populates server_tools_map[tool_name] = server_name
  │
  ▼
2. Schema Aggregation & Filtering (ToolExecutor.get_all_tools / MCPAgent.get_all_tools)
   ├─ Converts MCP tools to OpenAI/Logicore function schemas (inputSchema -> parameters)
   ├─ Filters disabled_tools by server_name, mcp_server:<srv>, mcp:<srv>:<tool>, or <tool>
   └─ Applies either:
        ├─ MCPAgent deferred loading (tool_search_regex when >20 MCP, >45 total, or >= threshold)
        └─ ToolBudgetConfig progressive disclosure (for any Agent)
  │
  ▼
3. Execution via ToolExecutor (Tier 3 Dispatch)
   ├─ Risk classification (classify_tool_risk -> fail-closed "approval" for unannotated MCP tools)
   ├─ Approval gate (on_tool_approval / allow_tools / headless guard)
   ├─ manager.execute_tool(name, args) -> session.call_tool(name, args)
   ├─ Normalizes text, [Image: mime], [Resource: uri] items and isError flag
   └─ Structured error classification (classify_tool_error + optional rotate_credentials())
  │
  ▼
4. Bounded Shutdown (await agent.cleanup() -> await manager.cleanup())
   └─ Sets all server_stop_events -> waits up to 5.0s -> cancels stragglers -> clears state
```

## Deferred Tool Loading Architecture (`MCPAgent`)

When an agent connects to multiple MCP servers (GitHub, Postgres, Slack, Jira, Drive, etc.), sending 50–100+ tool JSON schemas upfront consumes tens of thousands of prompt tokens and degrades tool selection accuracy.

![MCP Deferred Tool Loading](../assets/mcp-deferred-loading.gif)

`MCPAgent` solves this with a two-tier dynamic registry:

1. **Normal Mode**: Below the threshold, all built-in and MCP tool schemas are sent directly to the model.
2. **MCP-Only Deferred Mode (`_defer_mcp_only=True`, triggered when `total_mcp_tools > 20`)**: Built-in tools remain loaded; external MCP tools stay in `_tool_registry` and are discovered via `tool_search_regex`.
3. **Full Deferred Mode (`deferred_tools=True`, `total_tools > 45`, or `len(all_tools) >= tool_threshold`)**: Only `tool_search_regex` plus explicitly preloaded or previously discovered `_loaded_tools` are sent to the model. Every match returned by `tool_search_regex` is automatically added to `_loaded_tools` for subsequent turns.

## Key Architectural Invariants

- **Zero Secret Leakage to Subprocesses**: `MCPClientManager` never passes full `os.environ` to external MCP servers. Only 19 baseline OS/runtime keys (`_SAFE_ENV_KEYS`) plus keys explicitly declared in `server_config["env"]` are forwarded.
- **Recursion Guard**: Any server key starting with `"logicore"` is skipped during `connect_to_servers()` so a Logicore agent never recursively spawns itself.
- **Fail-Closed Approval for External Tools**: Unannotated MCP tools pass through `classify_tool_risk()` on `ToolExecutor` using their name and description; ambiguous tools default to `"approval"`.
- **Bounded Connect & Shutdown Timeouts**: Every server startup is capped at `10.0s` (`ready_event.wait`) and shutdown is capped at `5.0s` (`asyncio.wait_for` before task cancellation), preventing hung child processes from stalling application startup or exit.

## Supported Subsystems

| Subsystem | Module Path | Specification |
| :--- | :--- | :--- |
| **MCP Client Manager** | `logicore/mcp/client.py`, `logicore/mcp/__init__.py` | [Client & Config](./client-and-config.md) |
| **MCPAgent & Deferred Loading** | `logicore/agent/variants/mcp.py` | [Deferred Tool Loading](./deferred-tool-loading.md) |
| **ToolExecutor MCP Dispatch & Filtering** | `logicore/agent/tool_executor.py` | [Permissions & Parallelism](../tools/permissions-and-parallelism.md) |
