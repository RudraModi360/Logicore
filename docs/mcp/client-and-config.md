# MCP Client & Configuration (`MCPClientManager`)

`MCPClientManager` (`logicore/mcp/client.py`) manages stdio connections to external Model Context Protocol (MCP) servers, translates their tool definitions into Logicore/OpenAI function schemas, dispatches tool calls, and handles bounded shutdown cleanup.

## Installation

Install Logicore with the `mcp` extra (or `all`):

```bash
pip install "logicore[mcp]"
```

## Configuration Reference

### `MCPClientManager` Constructor (`logicore/mcp/client.py`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `config_path` | `str` | `"mcp.json"` | Path to a JSON file containing an `"mcpServers"` object. Ignored when `config` is provided. |
| `config` | `dict \| None` | `None` | In-memory configuration dict matching the `mcp.json` schema. Takes precedence over `config_path`. |

### `mcp.json` Schema

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "./workspace"],
      "env": {
        "NODE_ENV": "production"
      }
    },
    "sqlite": {
      "command": "uvx",
      "args": ["mcp-server-sqlite", "--db-path", "./app.db"]
    }
  }
}
```

| Server Field | Type | Required | Description |
| :--- | :--- | :---: | :--- |
| `command` | `str` | Yes | Executable name or path (resolved via `shutil.which(command) or command`). |
| `args` | `list[str]` | No | Command-line arguments passed to the server subprocess (default `[]`). |
| `env` | `dict[str, str]` | No | Explicit environment variables merged on top of `_SAFE_ENV_KEYS` (default `{}`). |

### Environment Variables & Subprocess Isolation (`_SAFE_ENV_KEYS`)

`MCPClientManager` reads no Logicore-specific environment variables itself. When spawning each MCP subprocess, it strips all process secrets (such as `OPENAI_API_KEY`, `GEMINI_API_KEY`, `AWS_SECRET_ACCESS_KEY`) and forwards **only** this minimal baseline allow-list plus any keys explicitly declared in `server_config["env"]`:

- **POSIX**: `PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `TMPDIR`, `TEMP`, `TMP`, `LANG`, `LC_ALL`
- **Windows**: `SYSTEMROOT`, `WINDIR`, `PATHEXT`, `COMSPEC`, `APPDATA`, `LOCALAPPDATA`
- **Runtimes**: `PYTHONPATH`, `VIRTUAL_ENV`, `NODE_PATH`

## Configuration Parameters

### Public Methods & State (`MCPClientManager`)

| Method / Attribute | Sync / Async | Description |
| :--- | :--- | :--- |
| `load_config() -> dict` | `async` | Returns in-memory `self.config` if set, else reads and parses `self.config_path` (returns `{}` if missing or invalid). |
| `connect_to_servers()` | `async` | Spawns background tasks for all configured servers (skipping names starting with `"logicore"` and already-connected servers), waits up to `10.0s` per server for initialization, and populates `server_tools_map`. |
| `get_tools() -> list[dict]` | `async` | Queries `session.list_tools()` on all active sessions and returns OpenAI/Logicore function schemas (`inputSchema` -> `parameters`). |
| `execute_tool(tool_name, arguments) -> dict` | `async` | Routes `tool_name` via `server_tools_map` to `session.call_tool(...)`, formats `text`, `[Image: <mimeType>]`, and `[Resource: <uri>]` blocks, and returns `{"success": True, "content": ...}` or `{"success": False, "error": ...}` when `result.isError`. |
| `cleanup()` | `async` | Signals all `server_stop_events`, waits up to `5.0s` for clean exit, cancels remaining tasks, and clears `server_tasks`, `server_stop_events`, `sessions`, and `server_tools_map`. |
| `sessions` | `dict[str, ClientSession]` | Active initialized MCP sessions keyed by server name. |
| `server_tools_map` | `dict[str, str]` | Mapping of `tool_name -> server_name` used by `ToolExecutor` for dispatch and filtering. |

### Disabling MCP Servers or Tools on `Agent`

When attached via `await agent.add_mcp_server(...)`, `ToolExecutor.get_all_tools()` honors four `disabled_tools` match patterns:
- `"<server_name>"` — disables all tools from that server.
- `"mcp_server:<server_name>"` — explicit server-scoped disable.
- `"mcp:<server_name>:<tool_name>"` — disables one tool on a specific server.
- `"<tool_name>"` — disables that tool name globally.

## Streaming / Sync vs. Async

- **All `MCPClientManager` operations are strictly `async`** (`load_config`, `connect_to_servers`, `get_tools`, `execute_tool`, `cleanup`) and require a running `asyncio` event loop.
- **No synchronous wrapper exists** on `MCPClientManager`; in synchronous scripts, wrap agent lifecycle calls in `asyncio.run(...)` and always call `await agent.cleanup()` (or `await manager.cleanup()`) inside a `finally` block.
- **Streaming agent turns**: MCP tools execute seamlessly inside `agent.stream(...)` and `agent.stream_run(...)` turns, emitting standard `tool_call_start` and `tool_call_end` events.

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **Stdio MCP Server Transport** | Supported | Uses `mcp.client.stdio.stdio_client` + `StdioServerParameters`. |
| **Multiple Concurrent MCP Servers** | Supported | Each server runs in its own background `asyncio.Task` with independent `ready_event` and `stop_event`. |
| **Subprocess Environment Secret Isolation** | Supported | Forwards only `_SAFE_ENV_KEYS` + explicit per-server `env` dict. |
| **Recursion Guard** | Supported | Automatically skips server names starting with `"logicore"`. |
| **Text, Image & Resource Result Extraction** | Supported | Extracts `text` verbatim and formats `image` (`[Image: mime]`) and `resource` (`[Resource: uri]`) items. |
| **Bounded Connect (10s) & Cleanup (5s) Timeouts** | Supported | Prevents stuck servers from hanging startup or shutdown. |
| **Remote HTTP / SSE MCP Transport** | Unsupported | `MCPClientManager` currently implements stdio transport only; wrap remote MCP endpoints via a local stdio bridge (e.g., `mcp-remote`) if needed. |
| **MCP Prompts & Sampling Callbacks** | Unsupported | `MCPClientManager` exposes MCP tools (`list_tools` / `call_tool`) only. |

## Usage Recipes

### Attaching MCP Servers to a Standard `Agent`

```python
import asyncio
from logicore import Agent

async def main():
    agent = (
        Agent(provider="gemini", model="gemini-2.5-flash")
        .configure_tools(tool_preset="minimal")
        .configure_permissions(allow_tools={"read_file"})
    )

    await agent.add_mcp_server(config_path="mcp.json")
    try:
        print(await agent.chat("Use the connected MCP tools to inspect the database schema."))
    finally:
        await agent.cleanup()

asyncio.run(main())
```

### Passing Per-Server Credentials Safely Without Leaking Global Env

```python
mcp_config = {
    "mcpServers": {
        "github": {
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-github"],
            "env": {
                "GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_your_scoped_token"
            },
        }
    }
}
```

### Standalone `MCPClientManager` Inspection

```python
import asyncio
from logicore.mcp import MCPClientManager

async def inspect_servers():
    manager = MCPClientManager(config_path="mcp.json")
    await manager.connect_to_servers()
    try:
        tools = await manager.get_tools()
        print("Connected servers:", list(manager.sessions.keys()))
        print("Discovered tools:", [t["function"]["name"] for t in tools])
    finally:
        await manager.cleanup()

asyncio.run(inspect_servers())
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`Timeout connecting to <server>` after 10s** | Executable is downloading packages on first run (e.g., `npx` cold start) or failing before stdio handshake. | Pre-install the server binary globally or run it once manually to warm caches, then verify it speaks MCP over stdio. |
| **MCP server fails with missing API key even though it is in `.env`** | `_SAFE_ENV_KEYS` intentionally strips non-baseline env vars from subprocesses. | Pass required keys explicitly in that server's `"env"` object inside `mcp.json` or `mcp_config`. |
| **Server named `"logicore-*"` is silently skipped** | Recursion guard skips any `server_name.startswith("logicore")`. | Rename the server entry in `mcpServers` if it is a distinct external server. |
| **`ValueError: Tool <name> not found in external servers`** | `connect_to_servers()` was not awaited, or two servers exported the same tool name (last connected wins in `server_tools_map`). | Ensure `await agent.init_mcp_servers()` / `await manager.connect_to_servers()` completed and verify `manager.server_tools_map`. |
