# `MCPAgent` (`logicore.agent.variants.mcp`)

`MCPAgent` is an `Agent` subclass designed for **Model Context Protocol (MCP)** integrations and large tool catalogs (20–100+ tools). It adds `mcp.json` / dict server initialization, **deferred regex tool loading (`tool_search_regex`)** to avoid overflowing model context windows, session TTL cleanup, session lifecycle callbacks, and MCP schema export.

---

## Installation

```bash
pip install "logicore[mcp]"
# Plus your provider extra, e.g.:
pip install "logicore[ollama]"
```

---

## Configuration Reference

### Constructor Parameters (`MCPAgent.__init__`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `provider` | `LLMProvider \| str` | `"ollama"` | Provider factory name or pre-built `LLMProvider`. |
| `model` | `str \| None` | `None` | Model or deployment ID. |
| `api_key` | `str \| None` | `None` | Explicit API key override. |
| `endpoint` | `str \| None` | `None` | Explicit endpoint override. |
| `system_prompt` | `str \| None` | `None` | Optional override; defaults to `role="mcp"` prompt. |
| `max_iterations` | `int` | `40` | Maximum LLM ↔ tool iterations per turn. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & provider capability overrides (see [Configuration Parameters](#configuration-parameters)). |
| `session_timeout` *(kw-only)* | `int` | `3600` | Idle seconds after which `cleanup_stale_sessions()` removes a session. |
| `mcp_config_path` *(kw-only)* | `str \| None` | `None` | Path to an `mcp.json` server configuration file. |
| `mcp_config` *(kw-only)* | `dict \| None` | `None` | Inline MCP server configuration dictionary. |
| `deferred_tools` *(kw-only)* | `bool` | `False` | Explicitly force deferred `tool_search_regex` mode from the start. |
| `tool_threshold` *(kw-only)* | `int` | `15` | Tool count threshold for auto-enabling deferred mode in `get_all_tools()`. |

### MCP & Deferred-Loading Methods

| Method | Description |
|---|---|
| `await init_mcp_servers()` | Connects configured MCP servers, registers tools into `_tool_registry`, and selects normal / MCP-only deferred / full deferred mode. (Also invoked lazily on first `chat()`.) |
| `register_tool_deferred(schema, preload=False)` | Registers an external tool schema in `_tool_registry` (optionally preloading it immediately). |
| `preload_tools(tool_names)` | Marks specific registered tools as immediately visible to the model without requiring a `tool_search_regex` call. |
| `get_registry_stats()` | Returns `total_registered`, `loaded`, `deferred`, `deferred_mode`, `auto_deferred`, `threshold`, `tool_names`. |
| `set_session_callbacks(on_session_created=None, on_session_destroyed=None)` | Registers lifecycle hooks invoked by `create_session()` and `destroy_session()`. |
| `cleanup_stale_sessions() -> int` | Destroys sessions idle longer than `session_timeout` and returns the count removed. |
| `await list_mcp_tools_schema()` / `await export_mcp_config(filepath="mcp_tools.json")` | Exports active tool schemas with `dangerous` and `requires_approval` metadata. |
| `get_session_history(session_id)` / `clear_session_history(session_id, keep_system=True)` | Inspects or resets per-session history. |

---

## Configuration Parameters

### Deferred Tool Loading Thresholds

During `init_mcp_servers()` (when `deferred_tools=False`), `MCPAgent` chooses between three modes automatically:

| Condition | Selected Mode | Tools Sent to Model Initially |
|---|---|---|
| `total_mcp_tools <= 20` and `total_tools <= 45` (and `< tool_threshold` in `get_all_tools()`) | **Normal** | All built-in + MCP tools sent directly. |
| `total_mcp_tools > 20` | **MCP-only deferred** (`_defer_mcp_only=True`) | All built-in tools + `tool_search_regex` + any discovered/preloaded MCP tools. |
| `total_tools > 45` (or explicit `deferred_tools=True`) | **Full deferred** | Only `tool_search_regex` + discovered/preloaded tools. |

### `model_config` (`ModelProfile`) Keys

All `ModelProfile` keys (`context_length`, `model_tier`, `masking_ratio`, `compression_ratio`, `preserve_recent_count`, `reserved_response_cap`, wire flags) apply identically to [`Agent`](./core-agent.md).

---

## Streaming vs. Non-Streaming

`MCPAgent` supports all `Agent` streaming methods (`stream_run`, `astream`, `stream`, `stream_sync`) and non-streaming `await chat(...)`.

> **Important**: `chat()` lazily calls `await self._lazy_init_mcp()` automatically. If you call `stream()` / `stream_run()` as your very first turn before any `chat()` call, invoke `await agent.init_mcp_servers()` once at startup so MCP servers are connected before streaming begins.  
> **If streaming is unsupported by your provider/proxy:** use `await agent.chat(user_input, session_id=...)`.

### Streaming (`init_mcp_servers()` + `stream()`)

```python
import asyncio
from logicore import MCPAgent

async def main():
    agent = MCPAgent(
        provider="openai",
        model="gpt-4o",
        mcp_config_path="mcp.json",
        deferred_tools=True,
    )
    await agent.init_mcp_servers()

    async for ev in agent.stream("List all sheets in Q4.xlsx and summarize revenue."):
        if ev.type == "token":
            print(ev.data.get("delta", ""), end="", flush=True)
        elif ev.type == "tool_call_start":
            print(f"\n[tool] {ev.data['name']}")

    await agent.cleanup()

asyncio.run(main())
```

### Non-Streaming (`chat()`)

```python
reply = await agent.chat("Export the summary to a new tab.", session_id="analyst-1")
print(reply)
print(agent.get_registry_stats())
```

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| MCP server connections (`mcp.json` / inline dict) | Supported | Connects via `MCPClientManager` and cleanly closes subprocesses in `await agent.cleanup()`. |
| Deferred tool discovery (`tool_search_regex`) | Supported | Case-insensitive regex search over tool names & descriptions; matches auto-load immediately (max 50 per search). |
| Preloading critical tools (`preload_tools`) | Supported | Keeps frequently used tools always loaded alongside `tool_search_regex`. |
| Session TTL & lifecycle callbacks | Supported | `session_timeout`, `cleanup_stale_sessions()`, `on_session_created`, `on_session_destroyed`. |
| Fluent `configure_*()` & `.use()` | Supported | Full chaining parity with core `Agent`. |
| Coding helpers (`review_file`, `fix_bug`) | **Unsupported** | Use [`CopilotAgent`](./copilot-agent.md) (you can still call `await copilot.add_mcp_server(...)`). |

---

## Usage Recipes

### 1. Preloading High-Frequency Tools in Deferred Mode

```python
agent = MCPAgent(
    provider="gemini",
    model="gemini-2.5-flash",
    mcp_config_path="mcp.json",
    deferred_tools=True,
)
await agent.init_mcp_servers()
agent.preload_tools(["read_file", "excel_list_sheets"])
print(agent.get_registry_stats())
```

### 2. Multi-User Server with Stale Session Cleanup

```python
agent.set_session_callbacks(
    on_session_created=lambda sid: print(f"Opened {sid}"),
    on_session_destroyed=lambda sid: print(f"Closed {sid}"),
)
# Periodically reap idle sessions older than session_timeout (3600s default)
removed = agent.cleanup_stale_sessions()
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ImportError: mcp` | MCP extra not installed. | Run `pip install "logicore[mcp]"`. |
| MCP tools missing on first `stream()` call | `init_mcp_servers()` is only called lazily inside `chat()`. | Call `await agent.init_mcp_servers()` once before `stream()` / `stream_run()`. |
| Model doesn't see an MCP tool in deferred mode | Tool hasn't been discovered via `tool_search_regex` or preloaded yet. | Let the model call `tool_search_regex` or preload key tools via `agent.preload_tools([...])`. |
| Orphaned MCP subprocesses on exit | `cleanup()` was not awaited. | Always run `await agent.cleanup()` in a `try/finally` block. |
