# Model Context Protocol (MCP)

Logicore V3 connects any agent to external **Model Context Protocol (MCP)** tool servers over stdio—supporting both direct `Agent.add_mcp_server(...)` attachment and `MCPAgent`'s automatic **deferred tool loading** (`tool_search_regex`) for scaling to dozens or hundreds of external tools without exhausting model context windows.

- **`MCPClientManager` (`logicore/mcp/client.py`)** — Manages stdio MCP server subprocesses from `mcp.json` or an in-memory config dict, isolates subprocess environments via a minimal safe allow-list (`_SAFE_ENV_KEYS`), maps external tools into OpenAI/Logicore schemas, and guarantees bounded 5-second shutdown cleanup.
- **Deferred Tool Loading (`MCPAgent` & `tool_search_regex`)** — Automatically switches to on-demand regex tool discovery when MCP tools exceed `20` (MCP-only deferral), total tools exceed `45`, or total tools cross `tool_threshold` (`15`), keeping prompt token overhead flat even across large server fleets.

## Supported Subsystems

| Subsystem | Primary Entry Point | Transport / Scope | Async / Streaming | Spec |
| :--- | :--- | :--- | :--- | :--- |
| **MCP Client & Server Config** | `MCPClientManager`, `Agent.add_mcp_server()` | Local stdio (`StdioServerParameters`) via `mcp.json` or dict | Fully `async` (`connect_to_servers`, `get_tools`, `execute_tool`, `cleanup`) | [Client & Config](./client-and-config.md) |
| **Deferred Tool Loading** | `MCPAgent`, `TOOL_SEARCH_SCHEMA` (`tool_search_regex`) | Per-agent dynamic tool registry + session TTL management | Lazy async server init on first `chat()` or explicit `await init_mcp_servers()` | [Deferred Tool Loading](./deferred-tool-loading.md) |

## Architecture

- **[MCP Architecture](./architecture.md)** — End-to-end connection lifecycle, embedded diagrams (`tools-and-mcp-architecture.gif` and `mcp-deferred-loading.gif`), subprocess environment isolation, recursion guard, `ToolExecutor` approval & risk integration, and deferred loading flow.

## Subsystem Specifications

- **[Client & Config](./client-and-config.md)** — `MCPClientManager` API, `mcp.json` schema, `_SAFE_ENV_KEYS` secret-leak protection, 10s connect / 5s cleanup bounds, `CallToolResult` content normalization, disabled-server/tool filtering, and troubleshooting.
- **[Deferred Tool Loading](./deferred-tool-loading.md)** — `MCPAgent` 5 keyword-only MCP args, auto-deferral rules (`>20` MCP tools, `>45` total tools, `tool_threshold=15`), `tool_search_regex` schema & behavior, `preload_tools()`, `register_tool_deferred()`, `get_registry_stats()`, `export_mcp_config()`, and session TTL cleanup.

## Quick Start: Connecting External MCP Servers

```python
import asyncio
from logicore import MCPAgent

async def main():
    agent = (
        MCPAgent(
            provider="openai",
            model="gpt-4o-mini",
            mcp_config={
                "mcpServers": {
                    "filesystem": {
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-filesystem", "./workspace"],
                    }
                }
            },
            deferred_tools=False,
            tool_threshold=15,
        )
        .configure_permissions(workspace_root="./workspace")
    )

    try:
        # Optional explicit init (otherwise runs lazily on first chat)
        await agent.init_mcp_servers()
        print("Registry stats:", agent.get_registry_stats())
        print(await agent.chat("List the files exposed by the MCP filesystem server."))
    finally:
        await agent.cleanup()

asyncio.run(main())
```

## Configuration Summary

| Control Surface | How to Configure | Effect |
| :--- | :--- | :--- |
| **MCP server config** | `mcp_config_path="mcp.json"` or `mcp_config={"mcpServers": {...}}` | Spawns stdio MCP servers and registers their tools on `ToolExecutor`. |
| **Disable specific MCP servers or tools** | `disabled_tools={"mcp_server:github", "mcp:github:delete_repo"}` | Excludes entire servers or individual MCP tools from `ToolExecutor.get_all_tools()`. |
| **Deferred discovery** | `MCPAgent(..., deferred_tools=True, tool_threshold=15)` | Replaces upfront schemas with `tool_search_regex` and loads tools on demand. |
| **Schema-token budget (any `Agent`)** | `ToolBudgetConfig(mode="auto", threshold_pct=25.0)` | Defers non-core/MCP tools when schema tokens exceed the context budget (see [Built-In Tools & Presets](../tools/builtin-tools-and-presets.md)). |

## Related Documentation

- **[Tools, Approvals & Parallelism](../tools/README.md)** — How `ToolExecutor` classifies risk, enforces approvals, and caches or retries MCP tool calls.
- **[MCPAgent Variant Spec](../agents/mcp-agent.md)** — Agent-level view of `MCPAgent` alongside `BasicAgent`, `SmartAgent`, and `CopilotAgent`.
- **[Skills System](../skills/README.md)** — Pairing MCP servers with `SKILL.md` workflow instructions.
