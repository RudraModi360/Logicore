# Deferred Tool Loading (`MCPAgent` & `tool_search_regex`)

When connecting multiple MCP servers, tool schemas can quickly balloon to 50–100+ tools and overwhelm the model's context window. `MCPAgent` (`logicore/agent/variants/mcp.py`) implements **dynamic deferred tool loading** backed by a built-in `tool_search_regex` discovery tool, plus multi-session TTL lifecycle management and MCP schema export.

## Installation

Install Logicore with the `mcp` extra:

```bash
pip install "logicore[mcp]"
```

## Configuration Reference

### `MCPAgent` Constructor (`logicore/agent/variants/mcp.py`)

`MCPAgent` accepts the 7 standard `Agent` arguments plus 5 keyword-only MCP parameters:

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `provider`, `model`, `api_key`, `endpoint`, `system_prompt`, `max_iterations`, `model_config` | Standard `Agent` args | `provider="ollama"`, `max_iterations=40` | Core agent configuration (see [Core Agent](../agents/core-agent.md)). |
| `session_timeout` *(kw-only)* | `int` | `3600` | Inactivity TTL in seconds used by `cleanup_stale_sessions()`. |
| `mcp_config_path` *(kw-only)* | `str \| None` | `None` | Path to `mcp.json`. Sets `supports_tools=True` when provided. |
| `mcp_config` *(kw-only)* | `dict \| None` | `None` | In-memory `mcpServers` dict. Sets `supports_tools=True` when provided. |
| `deferred_tools` *(kw-only)* | `bool` | `False` | Explicitly forces full deferred tool loading from startup regardless of tool count. |
| `tool_threshold` *(kw-only)* | `int` | `15` | Auto-deferral threshold checked in `get_all_tools()` when `deferred_tools=False`. |

### `TOOL_SEARCH_SCHEMA` (`tool_search_regex`)

When deferred mode is active, `MCPAgent` exposes `tool_search_regex` to the model:

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `pattern` *(required)* | `string` | — | Case-insensitive Python regex matched against both tool `name` and `description` (e.g., `"read\|write"`, `"github.*issue"`, `".*"`). |
| `limit` | `integer` | `10` | Maximum number of matching tools to return (hard-capped at `50`). |

Each match returns compact metadata (`name`, `description` truncated to 150 chars, `dangerous`, `requires_approval`, `loaded`) and **automatically adds the matched tool to `_loaded_tools`** so the model can invoke it immediately on the next step.

### Environment Variables

`MCPAgent` defines no dedicated environment variables beyond standard provider/tool env vars.

## Configuration Parameters

### Auto-Deferral Rules & Modes

`MCPAgent` evaluates deferral across two checkpoints:

| Condition | Mode Activated | Tools Sent to Model Initially |
| :--- | :--- | :--- |
| `deferred_tools=True` (explicit) | **Full Deferred** | `[tool_search_regex]` + preloaded/loaded tools |
| `init_mcp_servers()`: `total_mcp_tools > 20` | **MCP-Only Deferred** (`_defer_mcp_only=True`) | All built-in `internal_tools` + `tool_search_regex` + loaded MCP tools *(search skips built-in tools)* |
| `init_mcp_servers()`: `total_tools > 45` | **Full Deferred** (`_defer_mcp_only=False`) | `[tool_search_regex]` + loaded tools |
| `get_all_tools()`: `len(all_tools) >= tool_threshold` (default `15`) | **Full Deferred** (`_auto_deferred=True`) | `[tool_search_regex]` + loaded tools |
| Below all thresholds | **Normal Mode** | All built-in + MCP tool schemas |

> **Complementary budget gate for non-`MCPAgent` instances**: Any standard `Agent` can also cap schema tokens via `ToolBudgetConfig` (`logicore/tools/tool_budget.py`), which preserves `CORE_TOOL_NAMES` and defers external tools when total schema tokens exceed `max_schema_tokens` or `threshold_pct` (`25%`).

### Registry, Export & Session Lifecycle Methods (`MCPAgent`)

| Method | Sync / Async | Description |
| :--- | :--- | :--- |
| `init_mcp_servers()` | `async` | Connects configured MCP servers, registers MCP tools in `_tool_registry`, and evaluates `>20` / `>45` deferral rules. Safe to call explicitly; otherwise runs lazily on first `chat()`. |
| `register_tool_deferred(schema, preload=False)` | `sync` | Adds a tool schema to `_tool_registry`, optionally preloading it into `_loaded_tools`. |
| `preload_tools(tool_names)` | `sync` | Preloads frequently used tool names from `_tool_registry` into `_loaded_tools` so they are available without a search turn. |
| `get_registry_stats() -> dict` | `sync` | Returns `total_registered`, `loaded`, `deferred`, `deferred_mode`, `auto_deferred`, `threshold`, and `tool_names`. |
| `list_mcp_tools_schema() -> list[dict]` | `async` | Exports active tools in MCP format (`name`, `description`, `input_schema`, `dangerous`, `requires_approval`). |
| `export_mcp_config(filepath="mcp_tools.json")` | `async` | Writes a JSON manifest (`version`, `tools`, `metadata`) to disk. |
| `set_session_callbacks(on_session_created, on_session_destroyed)` | `sync` | Registers lifecycle hooks invoked by `create_session()` and `destroy_session()`. |
| `create_session(session_id=None, system_prompt=None, metadata=None, tags=None) -> str` | `sync` | Creates an isolated session and returns its `session_id`. |
| `destroy_session(session_id) -> bool` | `sync` | Removes a session and triggers `on_session_destroyed`. |
| `list_sessions() -> list[dict]` | `sync` | Returns summaries (`session_id`, `message_count`, `created_at`, `last_activity`, `metadata`). |
| `cleanup_stale_sessions() -> int` | `sync` | Destroys sessions inactive longer than `session_timeout` seconds and returns the removed count. |
| `get_session_history(session_id)` / `clear_session_history(session_id, keep_system=True)` | `sync` | Inspects or resets a session's message list. |

## Streaming / Sync vs. Async

- **`init_mcp_servers()`, `get_all_tools()`, `list_mcp_tools_schema()`, `export_mcp_config()`, and `chat()` are `async`**.
- **Lazy initialization**: Calling `await agent.chat(...)` automatically calls `_lazy_init_mcp()` on the first turn if `init_mcp_servers()` has not been awaited yet.
- **Registry and session inspection helpers** (`preload_tools`, `get_registry_stats`, `list_sessions`, `cleanup_stale_sessions`) are synchronous.
- **Custom functions registered via `agent.register_tool_from_function(func)`** are automatically added to `_tool_registry` and preloaded into `_loaded_tools` when deferred mode is active.

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **Automatic Context-Safe Deferral** | Supported | Triggers automatically at `>20` MCP tools (MCP-only), `>45` total tools, or `>= tool_threshold`. |
| **On-Demand Regex Discovery (`tool_search_regex`)** | Supported | Case-insensitive regex over names & descriptions; auto-loads matches into `_loaded_tools`. |
| **Selective Preloading (`preload_tools`)** | Supported | Keep high-frequency tools hot while deferring the long tail. |
| **Session TTL Cleanup & Callbacks** | Supported | `cleanup_stale_sessions()` + `on_session_created` / `on_session_destroyed`. |
| **MCP Tool Manifest Export** | Supported | `export_mcp_config()` writes `mcp_tools.json` with danger/approval flags. |
| **Automatic Background Timer for `cleanup_stale_sessions()`** | Unsupported | `cleanup_stale_sessions()` is called explicitly by your application or scheduler (zero hidden background threads). |
| **Semantic / Embedding-Based Tool Search** | Unsupported | `tool_search_regex` uses fast deterministic Python regex matching (`re.IGNORECASE`) with zero embedding latency. |

## Usage Recipes

### Explicit Deferred Mode with Preloaded High-Frequency Tools

```python
import asyncio
from logicore import MCPAgent

async def main():
    agent = MCPAgent(
        provider="openai",
        model="gpt-4o-mini",
        mcp_config_path="mcp.json",
        deferred_tools=True,
        session_timeout=1800,
    )

    try:
        await agent.init_mcp_servers()
        # Keep key tools hot; discover all other MCP tools on demand via tool_search_regex
        agent.preload_tools(["read_file", "search_text"])
        print("Stats:", agent.get_registry_stats())

        reply = await agent.chat("Find any GitHub issue tools and list open bugs.", session_id="triage-1")
        print(reply)
    finally:
        agent.cleanup_stale_sessions()
        await agent.cleanup()

asyncio.run(main())
```

### Exporting Active Tool Schemas & Metadata

```python
await agent.export_mcp_config("artifacts/mcp_tools.json")
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`preload_tools(["my_tool"])` logs "Tool not found in registry"** | `preload_tools()` was called before `await agent.init_mcp_servers()` populated `_tool_registry`. | Always `await agent.init_mcp_servers()` before calling `preload_tools()`. |
| **`tool_search_regex` returns `Invalid regex pattern`** | The model passed unescaped regex metacharacters (e.g., `[` or `(`). | `_search_tools()` returns the error cleanly to the model so it can retry with a simpler pattern like `"file"` or `"read\|write"`. |
| **Model never calls an MCP tool when `deferred_tools=True`** | Custom `system_prompt` omitted tool-discovery instructions or `limit` truncated matches. | Keep the default `"mcp"` role prompt (or remind the agent to call `tool_search_regex` first) and preload core tools via `preload_tools()`. |
| **Stale sessions accumulate in long-running servers** | `cleanup_stale_sessions()` is opt-in and does not spawn a background thread. | Invoke `agent.cleanup_stale_sessions()` periodically from your server loop or cron task. |
