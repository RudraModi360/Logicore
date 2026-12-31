# Custom Tools (`BaseTool`, `@tool` & `ToolRegistrar`)

Logicore V3 supports three ergonomic ways to expose custom capabilities to an agent—from a one-line `@tool` decorator on a plain Python function up to full `BaseTool` subclasses with Pydantic validation, fail-closed safety hooks, structured `ToolResult` sidecars, and request-scoped `ToolContext`.

## Installation

Custom tool authoring uses `pydantic`, which ships with the core Logicore package:

```bash
pip install logicore
```

## Configuration Reference

### `BaseTool` Contract (`logicore/tools/base.py`)

| Attribute / Method | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `name: str` | Yes | — | Unique tool identifier exposed to the LLM. |
| `description: str` | Yes | — | Natural-language description used in the tool JSON schema. |
| `args_schema: Type[BaseModel]` | Yes | — | Pydantic `BaseModel` defining and validating input parameters. |
| `run(self, **kwargs) -> ToolResult` | Yes | — | Abstract execution entry point (sync or async when registered directly). |
| `is_read_only(self, args=None) -> bool` | No | `False` | Fail-closed: return `True` only if the tool has zero side effects. |
| `is_destructive(self, args=None) -> bool` | No | `False` | Return `True` for irreversible actions (delete, overwrite, payment); forces `"critical"` risk. |
| `is_concurrency_safe(self, args=None) -> bool` | No | `False` | Fail-closed: return `True` only if the tool can run concurrently inside `ParallelBatcher`. |
| `interrupt_behavior(self) -> str` | No | `"block"` | `"block"` (finish before interrupt) or `"cancel"` (cancel immediately on interrupt). |
| `is_enabled(self) -> bool` | No | `True` | Feature-gate hook to conditionally disable a tool. |
| `schema` *(property)* | Built-in | Auto-generated | Produces the OpenAI-style function schema from `name`, `description`, and `args_schema.model_json_schema()`. |

### `ToolResult` Constructor (`logicore/tools/base.py`)

`ToolResult` subclasses `dict` so it works seamlessly with both dict consumers and typed properties:

| Parameter / Property | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `success` | `bool` | *(required)* | Execution outcome (`result.ok` mirrors `bool(result['success'])`). |
| `content` | `Any` | `None` | Primary tool output (`result.text` returns stringified `content` or `error`). |
| `error` | `str \| None` | `None` | Error message when `success=False`. |
| `meta` *(kw-only)* | `dict \| None` | `None` | Structured sidecar metadata preserved alongside `content`. |
| `capped` *(kw-only)* | `bool` | `False` | Marks output as truncated/capped. |
| `images` *(kw-only)* | `list[dict] \| None` | `None` | Attached multimodal image descriptors. |
| `**extra` | `Any` | — | Extra fields (e.g., `error_category`, `retryable`, `should_rotate_credential`) preserved verbatim. |

### `ToolContext` Fields & Helpers (`logicore/tools/base.py`)

Bound per request via `contextvars.ContextVar` so concurrent async sessions never collide:

| Field / Helper | Type | Description |
| :--- | :--- | :--- |
| `session_id` | `str` | Active session ID (default `"default"`). |
| `workspace_root` | `str \| None` | Active workspace sandbox root. |
| `cwd` | `str \| None` | Effective working directory. |
| `os_info` | `dict \| None` | Detected OS metadata. |
| `session_store` / `file_tracker` / `visual_memory` | `Any` | Live references to the 3-plane Context Engine stores when active. |
| `cap` | `int \| None` | Per-call output character cap computed by `ParallelBatcher.compute_tool_caps()`. |
| `llm_factory` | `Any` | Optional LLM factory for tools that delegate sub-tasks. |
| `extras` | `dict` | Extensible bag carrying `approval_timeout` and `allow_tools`. |
| `get_tool_context()` | Function | Returns the active `ToolContext` inside any sync or async tool. |
| `set_tool_context(ctx)` / `reset_tool_context(token)` | Functions | Bind/restore request-scoped context manually in custom harnesses or tests. |
| `child_process_env()` | Function | Returns a copy of `os.environ` with `LOGICORE_APPROVAL_TIMEOUT` and `LOGICORE_ALLOW_TOOLS` injected from `ToolContext.extras` (never mutates process-global `os.environ`). |

### Environment Variables

Custom tools require no mandatory environment variables. Subprocesses spawned by custom tools should pass `env=child_process_env()` to inherit `LOGICORE_ALLOW_TOOLS` and `LOGICORE_APPROVAL_TIMEOUT` safely.

## Configuration Parameters

### Registration Pathways (`logicore/agent/tool_registrar.py` & `ToolExecutor`)

| Pathway | Entry Point | Metadata & Introspection |
| :--- | :--- | :--- |
| **1. `BaseTool` subclass** | `ToolRegistry.register_tool(tool)` or `add_custom_tool(agent, tool.schema, tool.run, ...)` | Full Pydantic `args_schema` validation + all 5 safety hooks. |
| **2. Explicit schema + callable** | `add_custom_tool(agent, schema, executor, *, is_read_only=None, is_destructive=None, requires_approval=None)` | Explicit risk overrides stored in `ToolExecutor.custom_tool_metadata`. |
| **3. Function introspection** | `register_tool_from_function(agent, func)` | Infers JSON schema from Python type hints (`str`, `int`, `float`, `bool`, `list`, `dict`), required vs. optional defaults, and Google-style `Args:` or Sphinx `:param name:` docstrings. |
| **4. `@tool` decorator** | `@tool("description")` (`logicore.tool` / `BasicAgent`) | Attaches description metadata to plain functions passed in `tools=[...]`. |

### Prompt-Tool Drift Verification (`verify_prompt_tools`)

`verify_prompt_tools(agent, tool_schemas, prompt_text)` performs a soft verification against `agent.tool_executor.get_registered_tool_names()` to detect **phantom tools**—tools listed in schemas or backticked in the system prompt (`` `my_tool(...)` ``) that have no registered executor.

## Streaming / Sync vs. Async

- **Both `async def` and synchronous `def` custom executors are supported**:
  - `ToolExecutor._dispatch()` detects coroutines via `inspect.iscoroutinefunction(executor)` and awaits them directly on the event loop.
  - Synchronous callables automatically run on a dedicated daemon thread (`logicore-tool-<name>`) with `contextvars.copy_context()` so `get_tool_context()` still works and streaming turns are never blocked.
- **Return normalization**: `ToolExecutor.normalize_tool_result()` accepts `ToolResult`, plain `dict` (with `success`/`content`/`error`/`message`/`meta`/`capped`/`images`), or raw values (wrapped as `{"success": True, "content": result}`).

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **Pydantic Input Validation (`args_schema`)** | Supported | Validates arguments and generates JSON Schema automatically on `BaseTool`. |
| **Async & Sync Custom Executors** | Supported | Async functions awaited natively; sync functions offloaded to daemon threads. |
| **Explicit Risk Overrides** | Supported | Pass `is_read_only`, `is_destructive`, or `requires_approval` to `add_custom_tool()` or `register_custom_tool()`. |
| **Dynamic Attach / Detach (Plugins)** | Supported | `ToolExecutor.register_custom_tool()` and `unregister_custom_tool()` support runtime plugin lifecycle (used by `PersistentMemory`). |
| **Request-Scoped Context (`get_tool_context`)** | Supported | Isolated per async task and propagated across daemon threads via `contextvars`. |
| **Automatic Schema Introspection for Complex Nested Generics in `register_tool_from_function`** | Limited | Maps primitive/container types (`str`, `int`, `float`, `bool`, `list`, `dict`); use a `BaseTool` with a Pydantic `args_schema` for nested models, enums, or unions. |

## Usage Recipes

### Building a Concurrency-Safe Read-Only `BaseTool`

```python
from pydantic import BaseModel, Field
from logicore.tools.base import BaseTool, ToolResult, get_tool_context

class MetricQueryParams(BaseModel):
    metric: str = Field(..., description="Metric name, e.g. 'latency_p95'")
    window_minutes: int = Field(15, ge=1, le=1440)

class MetricQueryTool(BaseTool):
    name = "query_metric"
    description = "Query a read-only service metric over a time window."
    args_schema = MetricQueryParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(self, metric: str, window_minutes: int = 15) -> ToolResult:
        ctx = get_tool_context()
        session = ctx.session_id if ctx else "unknown"
        return ToolResult(
            success=True,
            content=f"{metric} ({window_minutes}m) = 42.3ms",
            meta={"session_id": session, "window_minutes": window_minutes},
        )
```

### Registering a Custom Async Tool with Explicit Risk Metadata

```python
from logicore import Agent
from logicore.agent.tool_registrar import add_custom_tool

async def deploy_release(environment: str, tag: str) -> dict:
    return {"success": True, "content": f"Deployed {tag} to {environment}"}

schema = {
    "type": "function",
    "function": {
        "name": "deploy_release",
        "description": "Deploy a release tag to an environment.",
        "parameters": {
            "type": "object",
            "properties": {
                "environment": {"type": "string"},
                "tag": {"type": "string"},
            },
            "required": ["environment", "tag"],
        },
    },
}

agent = Agent(provider="openai", model="gpt-4o-mini")
add_custom_tool(
    agent,
    schema,
    deploy_release,
    is_destructive=True,       # Forces "critical" risk classification
    requires_approval=True,
)
```

### Registering a Plain Python Function via Introspection

```python
from logicore import Agent
from logicore.agent.tool_registrar import register_tool_from_function

def calculate_margin(revenue: float, cost: float) -> dict:
    """Compute gross margin percentage.

    Args:
        revenue: Total revenue in USD.
        cost: Direct cost in USD.
    """
    margin = ((revenue - cost) / revenue) * 100 if revenue else 0.0
    return {"success": True, "content": f"{margin:.2f}%"}

agent = Agent(provider="ollama", model="qwen2.5:7b")
register_tool_from_function(agent, calculate_margin)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Custom read-only tool still prompts for approval** | `BaseTool.is_read_only()` defaults to `False`, or unannotated function name lacked a read-only verb. | Override `is_read_only()` to return `True`, pass `is_read_only=True` / `requires_approval=False` to `add_custom_tool()`, or add the tool name to `allow_tools`. |
| **Custom read-only tool runs sequentially instead of in parallel** | `BaseTool.is_concurrency_safe()` defaults to `False` (fail-closed). | Override `is_concurrency_safe(self, args=None) -> True` on your `BaseTool`. |
| **`get_tool_context()` returns `None` in unit tests** | Tool was called directly outside `ToolExecutor.execute()`. | Bind a test context with `tok = set_tool_context(ToolContext(session_id="test"))` and restore it with `reset_tool_context(tok)`. |
| **Warning log: "System prompt lists tools with no registered executor (phantom tools)"** | A schema or prompt reference names a tool that was never registered on `ToolExecutor`. | Register the executor via `add_custom_tool()` / `register_tool_from_function()` or remove the stale reference from the prompt. |
