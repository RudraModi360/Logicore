# `BasicAgent` & `@tool` (`logicore.agent.variants.basic`)

`BasicAgent` is the fastest way to build a custom-tool agent in Logicore. Give it a `name`, `description`, provider/model, and a list of Python functions (decorated with `@tool` or plain typed functions with docstrings) or `BaseTool` instances—it automatically generates tool schemas, builds a lean OS-agnostic system prompt, and forwards the full `Agent` fluent API.

---

## Installation

```bash
pip install logicore
# Plus your provider extra, e.g.:
pip install "logicore[ollama]"
```

---

## Configuration Reference

### Constructor Parameters (`BasicAgent.__init__`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `name` | `str` | `"Assistant"` | Agent name injected into the auto-generated system prompt. |
| `description` | `str` | `"A helpful AI assistant"` | Role description injected into the system prompt. |
| `provider` | `LLMProvider \| str` | `"ollama"` | Provider factory name or pre-built `LLMProvider`. |
| `model` | `str \| None` | `None` | Model or deployment ID. |
| `api_key` | `str \| None` | `None` | Explicit API key override. |
| `endpoint` | `str \| None` | `None` | Explicit endpoint override. |
| `tools` | `list[Callable \| BaseTool \| str] \| None` | `None` | Custom functions, `BaseTool` instances, or built-in tool names. When `None`/empty, loads the `"chatbot"` preset. |
| `system_prompt` | `str \| None` | `None` | Overrides the auto-generated name/description/tools system prompt. |
| `max_iterations` | `int` | `20` | Maximum LLM ↔ tool iterations per turn (tighter than core `Agent`'s `40`). |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & provider capability overrides (see [Configuration Parameters](#configuration-parameters)). |

### Helper Functions & Decorators

- **`create_agent(name=..., description=..., tools=..., provider="ollama", model=None, api_key=None, **kwargs) -> BasicAgent`**: Convenience factory function.
- **`@tool(description=None)`**: Decorator that attaches `description` to `func.__doc__` and sets `func._is_tool = True` for automatic schema generation.

### Public Methods & Properties

| Member | Description |
|---|---|
| `await chat(message, session_id=None, **kwargs)` | Async non-streaming turn (reuses `"default"` session when `session_id=None`). |
| `chat_sync(message, session_id=None)` | Synchronous non-streaming wrapper (safe outside a running event loop). |
| `await stream_run(...)` / `await astream(...)` / `stream(...)` / `stream_sync(...)` | Full streaming surface forwarded to the underlying `Agent`. |
| `add_tool(tool)` / `add_tools(tools)` | Dynamically register additional functions or `BaseTool` instances after construction. |
| `configure_*()` & `.use()` / `.unuse()` | All 9 fluent `configure_*()` methods and `.use()`/`.unuse()` forwarded to `self._agent` (re-syncs prompt automatically). |
| `agent` *(property)* | Direct access to the underlying `Agent` instance. |
| `tools` *(property)* | List of registered tool names. |
| `telemetry`, `model_profile`, `model_config`, `runtime_config`, `memory`, `loaded_skills` | Live inspection properties. |
| `clear_history(session_id="default")` / `get_session(session_id="default")` / `await cleanup()` | Session and lifecycle management. |

---

## Configuration Parameters

`BasicAgent` forwards `model_config` directly to the underlying `Agent` and `ModelProfile.resolve()`:

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | Registry / `64000` | Context window budget. |
| `model_tier` | `str` | `"standard"` | `"small"`, `"standard"`, or `"large"` compaction tier. |
| `masking_ratio` / `compression_ratio` | `float` | Tier default | Tool-output masking & history summarization thresholds. |
| `preserve_recent_count` / `reserved_response_cap` | `int` | Auto / `4096` | Recent turn preservation & reply token reserve. |
| Wire flags | `bool` / `str` | Provider default | `supports_stream_options`, `supports_tool_choice`, `supports_responses_api`, `supports_vision`, `max_tokens_param`. |

---

## Streaming vs. Non-Streaming

`BasicAgent` supports async streaming (`stream`, `stream_run`, `astream`), synchronous streaming (`stream_sync`), async non-streaming (`chat`), and synchronous non-streaming (`chat_sync`).

> **If streaming is unsupported by your provider/proxy or you want a simple blocking call:** use `await bot.chat(...)` (async) or `bot.chat_sync(...)` (sync scripts).

### Streaming (`stream_sync()` in a plain script)

```python
from logicore import BasicAgent, tool

@tool("Look up a metric by name.")
def get_metric(name: str) -> dict:
    return {"success": True, "content": f"{name} = 42"}

bot = BasicAgent(
    name="MetricsBot",
    description="Answers metric queries using get_metric.",
    provider="ollama",
    model="qwen3:8b",
    tools=[get_metric],
).configure_permissions(allow_tools={"get_metric"})

final = bot.stream_sync(
    "What is our latency metric?",
    on_token=lambda d: print(d, end="", flush=True),
)
```

### Non-Streaming (`chat_sync()` & `await chat()`)

```python
# Synchronous script
reply = bot.chat_sync("What is our throughput metric?")
print(reply)
```

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| Custom Python functions & `@tool` | Supported | Auto-generates JSON Schema from type hints + docstrings; deduplicates by tool name. |
| `BaseTool` subclasses | Supported | Preserves `is_read_only()` and `is_destructive()` safety flags on registration. |
| Built-in tool names (`str`) | Supported | Pass built-in tool names inside `tools=["read_file", "search_text"]`. |
| Synchronous `chat_sync()` & `stream_sync()` | Supported | Built-in for plain Python scripts (not inside an active event loop). |
| Fluent `configure_*()` & `.use()` | Supported | Forwarded to `self._agent` with automatic system-prompt resync. |
| Deferred MCP `tool_search_regex` | **Unsupported** | Use [`MCPAgent`](./mcp-agent.md) for 20+ deferred MCP tools. |

---

## Usage Recipes

### 1. Mixing `@tool` Functions and Built-In Tools

```python
from logicore import BasicAgent, tool

@tool("Convert USD to INR using a fixed demo rate.")
def usd_to_inr(amount: float) -> dict:
    return {"success": True, "content": f"{amount * 84.0:.2f} INR"}

bot = (
    BasicAgent(
        name="FinanceHelper",
        description="Converts currencies and reads local CSV reports.",
        provider="groq",
        model="llama-3.3-70b-versatile",
        tools=[usd_to_inr, "read_file"],
    )
    .configure_permissions(workspace_root="./reports", allow_tools={"usd_to_inr", "read_file"})
)
```

### 2. Adding Persistent Storage & Memory

```python
from logicore.storage import SqliteBackend, StorageManager
from logicore.memory import PersistentMemory

bot.use(StorageManager.from_backends(db=SqliteBackend("./bot.db"))).use(PersistentMemory())
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `RuntimeError: chat_sync() cannot be called from within a running event loop` | Used `chat_sync()` inside `async def` / FastAPI / Jupyter. | Call `await bot.chat(...)` instead. |
| Custom tool waits for approval or returns `needs_approval` | Plain Python functions default to fail-closed safety until allow-listed. | Pass `.configure_permissions(allow_tools={"my_tool"})` or subclass `BaseTool` with `is_read_only() -> True`. |
| Tool description missing in schema | Function had no docstring and no `@tool("...")`. | Add `@tool("Clear description")` or a Python docstring plus type annotations. |
