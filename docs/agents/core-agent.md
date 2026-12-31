# Core `Agent` (`logicore.agent.base.Agent`)

`Agent` is Logicore's foundational runtime class. Its 7-argument constructor is intentionally zero-side-effect—no hidden tools, no disk writes, and no background threads—until you opt in via fluent `configure_*()` methods or `.use(plugin)`.

---

## Installation

```bash
pip install logicore
# Plus any provider extra you need, e.g.:
pip install "logicore[ollama]"
```

---

## Configuration Reference

### Constructor Parameters (`Agent.__init__`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `provider` | `LLMProvider \| str` | `"ollama"` | Provider factory name (`"ollama"`, `"openai"`, `"gemini"`, `"groq"`, `"azure"`, `"vllm"`, `"custom"`, etc.) or pre-built `LLMProvider` instance. |
| `model` | `str \| None` | `None` | Model or deployment ID (falls back to provider default when `provider` is a string). |
| `api_key` | `str \| None` | `None` | Explicit API key (overrides provider env var). |
| `endpoint` | `str \| None` | `None` | Explicit base URL / host override. |
| `system_prompt` | `str \| None` | `None` | Explicit system prompt (overrides role-generated prompt). |
| `max_iterations` | `int` | `40` | Maximum LLM ↔ tool loop iterations per turn. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & provider capability overrides (see [Configuration Parameters](#configuration-parameters)). |

### Factory Alternative: `Agent.from_components(...)`

Accepts the same 7 core parameters plus keyword-only dependency overrides:
- `tool_executor: Optional[ToolExecutor] = None`
- `chat_orchestrator: Optional[ChatOrchestrator] = None`
- `input_enricher: Optional[InputEnricher] = None`

### Fluent `configure_*()` & Plugin Methods (All Return `self`)

| Method | Signature | Description |
|---|---|---|
| `configure_prompt` | `(*, role=None, custom_instructions=None, system_prompt=None)` | Sets role, appends custom instructions, or replaces the system prompt. |
| `configure_tools` | `(tools=None, *, tool_preset=None, load_plan_tools=False, workspace_root=None, skills=None, include_always_on=False, replace=True)` | Loads a preset (`TOOL_PRESETS`), explicit functions/`BaseTool`s/tool names, or `tools=[]` for zero tools. |
| `configure_permissions` | `(*, approval_timeout=120.0, allow_tools=None, workspace_root=None)` | Confines filesystem tools to `workspace_root`, sets approval timeout, and pre-authorizes `allow_tools`. |
| `configure_context` | `(*, context_policy=None, context_profile=None, context_mode=None, save_transcripts=None, agent_id=None)` | Configures `ContextV2Policy`, profile, engine mode (`"experiment"` default), transcript saving, and agent ID. |
| `configure_vision` | `(*, vision="auto", vision_model=None)` | Sets `"auto"` / `"on"` / `"off"` and optional dedicated vision model or `LLMProvider`. |
| `configure_reasoning` | `(reasoning_level="medium")` | Sets `"off"`, `"none"`, `"disabled"`, `"minimal"`, `"low"`, `"medium"`, `"high"`, or `"deep"` (syncs `think` on Ollama). |
| `configure_planning` | `(*, plan_mode=False, load_plan_tools=False)` | Enables `PlanService` and optionally loads planning tools. |
| `configure_skills` | `(skills=None, *, skill_roots=None)` | Adds extra `SKILL.md` search roots and loads specified skills. |
| `configure_telemetry` | `(*, telemetry=False, debug=False)` | Enables `TelemetryTracker` and/or verbose debug logging across components. |
| `use` / `unuse` | `(plugin)` | Attaches or detaches `StorageManager`, `DatabaseBackend`, `MediaBackend`, `PersistentMemory`, or any `AgentPlugin`. |

### Environment Variables

| Variable | Default | Effect |
|---|---|---|
| `LOGICORE_APPROVAL_TIMEOUT` | `120.0` | Used when `configure_permissions(approval_timeout=None)` is called. |
| `LOGICORE_ALLOW_TOOLS` | *(empty)* | JSON array of pre-authorized tool names inherited by `ToolExecutor` (including child subprocesses via scoped `ToolContext`). |
| `LOGICORE_TOOL_TIMEOUT` | `30.0` | Default per-tool execution timeout in seconds (`ToolExecutor.default_tool_timeout`). |
| `LOGICORE_TOOL_TIMEOUT_MAX` | `300.0` | Hard per-tool execution timeout ceiling in seconds (`ToolExecutor.max_tool_timeout`). |
| `LOGICORE_RETRY_MAX_ATTEMPTS` | `3` | Orchestrator retry attempt limit (`agent.runtime_config.retry.max_attempts`). |
| `LOGICORE_RETRY_BASE_DELAY` | `500` *(ms)* | Initial retry backoff delay in milliseconds (`agent.runtime_config.retry.base_delay_ms`). |
| `LOGICORE_RETRY_EXPONENTIAL` | `true` | Exponential vs. linear backoff (`agent.runtime_config.retry.use_exponential_backoff`). |
| `LOGICORE_LOOP_DETECTION_ENABLED` | `true` | Enables loop detection (`agent.runtime_config.loop_detection.enabled`). |
| `LOGICORE_LOOP_TOOL_THRESHOLD` | `5` | Consecutive identical tool calls before flagging a loop. |
| `LOGICORE_LOOP_CONTENT_THRESHOLD` | `10` | Repeated content chunk threshold for loop detection. |
| `LOGICORE_LOOP_LLM_CHECK_AFTER` | `20` | Turn threshold before LLM-based semantic loop checking activates. |
| `LOGICORE_LOOP_LLM_FALLBACK` | `true` | Enables LLM-based semantic loop fallback. |
| `LOGICORE_MAX_TURNS` | `40` | Default `RuntimeConfig.max_turns`. |
| `LOGICORE_HTTP_TIMEOUT` | `30.0` | Default `RuntimeConfig.http_timeout_seconds`. |
| `LOGICORE_PROTECTION_TOKENS` | *(profile)* | Overrides `runtime_config.context.protection_threshold_tokens`. |
| `LOGICORE_MIN_PRUNABLE_TOKENS` | *(profile)* | Overrides `runtime_config.context.min_prunable_tokens`. |
| `LOGICORE_HARD_LIMIT_MARGIN` | *(profile)* | Overrides `runtime_config.context.hard_limit_margin`. |
| `LOGICORE_PRESERVE_RECENT_COUNT` | *(profile)* | Overrides `runtime_config.context.preserve_recent_count`. |
| `LOGICORE_DISTILLATION_THRESHOLD` | *(profile)* | Overrides `runtime_config.context.distillation_threshold_tokens`. |
| `LOGICORE_RESERVED_RESPONSE_CAP` | *(profile)* | Overrides `runtime_config.context.reserved_response_cap`. |

### Public Methods & Properties Reference

| Category | Members | Notes |
|---|---|---|
| **Reasoning & Vision** | `reasoning_level` *(get/set)*, `set_reasoning_level(level)`, `get_reasoning_state()`, `get_vision_gateway()` | Valid levels: `"off"`, `"none"`, `"disabled"`, `"minimal"`, `"low"`, `"medium"`, `"high"`, `"deep"`. Automatically syncs `think` on Ollama gateways. |
| **Planning** | `planner`, `is_in_plan_mode` | Populated after `configure_planning(plan_mode=True)`. |
| **Prompt & Tools** | `set_system_prompt(prompt)`, `disable_tools(reason=None)`, `load_default_tools()`, `load_tools_preset(preset)`, `add_custom_tool(schema, executor, *, is_read_only=None, is_destructive=None, requires_approval=None)`, `register_tool_from_function(func)`, `await get_all_tools()` | Risk flags on `add_custom_tool()` integrate directly with `ToolExecutor.get_tool_risk()` (`"safe"`, `"approval"`, `"critical"`). |
| **Skills** | `load_skills(skills)`, `load_skill(skill)`, `unload_skill(name)`, `enable_skill(name)`, `disable_skill(name)`, `load_skill_from_index(name)`, `list_available_skills()` | Rebuilds the system prompt cleanly while preserving any attached Persistent Memory index. |
| **Callbacks & Approvals** | `set_callbacks(on_tool_start=..., on_tool_end=..., on_tool_approval=..., on_final_message=...)`, `set_auto_approve_all(enabled=True)`, `set_approval_timeout(timeout)`, `set_allow_tools(tools)` | `on_tool_approval` may return `ApprovalDecision` (`DENY`, `ALLOW_ONCE`, `ALLOW_SESSION`), `bool`, or an updated args `dict`. |
| **Context & Tasks** | `update_context_policy(partial)`, `context_diagnostics()`, `get_task_manager(session_id="default")` | Live-reloads `ContextV2Policy` into `ContextEngineAdapter` and returns per-session `TaskManager`. |
| **MCP** | `await add_mcp_server(config_path="mcp.json", config=None)`, `await clear_mcp_servers()` | Connects/cleans up `MCPClientManager` instances. |
| **Execution Summaries** | `get_execution_summary(session_id=None)`, `print_execution_summary(session_id=None)`, `get_execution_summary_dict(session_id=None)`, `get_execution_summary_json(session_id=None)` | Inspects per-session turn logs. |

---

## Configuration Parameters

`Agent` accepts configuration parameters in four places:

1. **`model_config` (constructor)** — resolved via `ModelProfile.resolve()` and synced onto both `agent.model_profile` and `agent.provider`:
   - Core sizing: `context_length` (alias `context_window`), `model_tier` (`"small"` / `"standard"` / `"large"`), `masking_ratio`, `compression_ratio`.
   - Window ratios & caps: `min_prunable_ratio` / `min_prunable_tokens`, `distillation_threshold_ratio` / `distillation_threshold_tokens`, `distillation_excerpt_divisor`, `preserve_recent_ratio` / `preserve_recent_count`, `reserved_response_ratio` / `reserved_response_cap`, `hard_limit_margin`, `system_prompt_ratio` / `system_prompt_cap`.
   - Provider wire flags (`supports_stream_options`, `supports_tool_choice`, `supports_responses_api`, `supports_keep_alive`, `supports_vision`, `max_tokens_param`).
2. **`context_policy` (`configure_context` / `update_context_policy`)** — partial mapping merged into `ContextV2Policy` and inspectable live via `agent.context_diagnostics()`.
3. **Retry, Loop Detection & Failover (`agent.gateway` & `agent.runtime_config`)** — `Agent.__init__` automatically wraps `self.provider` in `ResilientGateway` (`DEFAULT_RETRY_POLICY`) and populates `agent.runtime_config` (`retry`, `loop_detection`, `tool`, `context`). See **[Retry, Failover & Self-Healing Recovery](./retry-and-recovery.md)** for full details on all 5 recovery layers.
4. **Composable Component Tuning (`InputEnricher` & `ToolExecutor` via `Agent.from_components`)**:
   - `InputEnricher`: `image_detail="auto"`, `max_image_bytes=10 MiB`, `max_image_edge_auto=1568`, `max_image_edge_high=3072`, `image_jpeg_quality=82`.
   - `ToolExecutor`: `default_tool_timeout=30.0`, `max_tool_timeout=300.0`, `approval_timeout=120.0`, `allow_tools`, `workspace_root`.

---

## Streaming vs. Non-Streaming

`Agent` provides one non-streaming entry point (`chat`) and four streaming entry points (`stream_run`, `astream`, `stream`, `stream_sync`).

> **If streaming is unsupported by your provider/proxy or you only need the final text:** call `await agent.chat(user_input, session_id=...)` directly.

### Non-Streaming (`await agent.chat(...)`)

```python
import asyncio
from logicore import Agent

async def main():
    agent = Agent(provider="ollama", model="qwen3:8b")
    reply = await agent.chat("Summarize Python dataclasses in 2 sentences.", session_id="s1")
    print(reply)
    print("Usage:", agent.usage)
    await agent.cleanup()

asyncio.run(main())
```

### Streaming — Async Generator (`agent.stream(...)`)

```python
async for ev in agent.stream("Explain SQLite WAL mode.", session_id="s1"):
    if ev.type == "token":
        print(ev.data.get("delta", ""), end="", flush=True)
    elif ev.type == "tool_call_start":
        print(f"\n[tool] {ev.data['name']}")
```

### Streaming — Cancellable Run Handle (`agent.stream_run` / `agent.astream`)

Recommended for web/UI backends (SSE / WebSockets):

```python
run = await agent.stream_run("Analyze repository logs.", session_id="s1")
async for ev in run.stream_events():
    sse_chunk = ev.to_sse()   # Ready for FastAPI StreamingResponse
final_text = await run
```

### Streaming — Synchronous Script (`agent.stream_sync`)

No `asyncio` boilerplate required (raises `RuntimeError` if called inside an already-running event loop):

```python
final = agent.stream_sync(
    "Give 3 git rebase tips.",
    on_token=lambda delta: print(delta, end="", flush=True),
)
```

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| Multi-turn sessions | Supported | `create_session`, `get_session`, `list_sessions`, `clear_session`, `delete_session`, `get_session_by_tags`. |
| Streaming & SSE | Supported | `stream_run`, `astream`, `stream`, `stream_sync`, `cancel_run`. |
| Built-in & custom tools | Opt-in | Bare `Agent()` loads zero tools; enable via `configure_tools()`, `add_custom_tool()`, `register_tool_from_function()`. |
| MCP servers | Opt-in | Attach via `await agent.add_mcp_server(...)`, detach via `await agent.clear_mcp_servers()`. |
| Skills (`SKILL.md`) | Opt-in | `configure_skills()`, `load_skill()`, `enable_skill()`, `disable_skill()`, `unload_skill()`. |
| Storage & Persistent Memory | Opt-in | Attach via `.use(storage)` and `.use(memory)`. |
| Automatic `chat_sync()` | **Unsupported on core `Agent`** | Use `asyncio.run(agent.chat(...))`, `agent.stream_sync(...)`, or [`BasicAgent.chat_sync()`](./basic-agent.md). |

---

## Usage Recipes

### 1. Production Service Agent (Workspace-Confined + Storage + Telemetry)

```python
from logicore import Agent
from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager

storage = StorageManager.from_backends(
    db=SqliteBackend("./data/sessions.db"),
    media=LocalMediaBackend("./data/media"),
)

agent = (
    Agent(
        provider="openai",
        model="gpt-4o-mini",
        max_iterations=25,
        model_config={"context_length": 128000, "model_tier": "small"},
    )
    .configure_tools(tool_preset="smart")
    .configure_permissions(
        workspace_root="./workspace",
        allow_tools={"read_file", "search_text", "list_files"},
        approval_timeout=60.0,
    )
    .configure_telemetry(telemetry=True, debug=False)
    .use(storage)
)
```

### 2. Configuring Retry Policies & Loop Detection

```python
from logicore import Agent
from logicore.gateway.resilient import get_resilient_gateway
from logicore.gateway.policies import AGGRESSIVE_RETRY_POLICY

agent = Agent(provider="openai", model="gpt-4o-mini")
agent.gateway = get_resilient_gateway(
    agent.provider,
    retry_policy=AGGRESSIVE_RETRY_POLICY,
    enable_stream_retry=True,
    max_stream_retries=3,
)
agent.runtime_config.retry.max_attempts = 5
agent.runtime_config.loop_detection.tool_call_threshold = 3
```

See **[Retry, Failover & Self-Healing Recovery](./retry-and-recovery.md)** for multi-provider failover, one-shot `TurnRetryState` guards, `TurnRecoveryController`, and built-in verification hooks.

### 3. Inspecting Execution Summaries & Telemetry

```python
print(agent.usage)                          # Token counts, cache hits, api_calls, estimated_cost_usd
print(agent.telemetry)                      # Session + tracker summary
print(agent.print_execution_summary("s1"))  # Human-readable turn trace
print(agent.get_execution_summary_json("s1"))
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Agent does not call any tools | Bare `Agent()` intentionally loads zero tools. | Call `.configure_tools(tool_preset="smart")` or pass custom tools via `.configure_tools(tools=[...])`. |
| `RuntimeError: Cannot clear/delete a session while a run is active` | Session lock is held by an in-flight `chat()` or `stream_run()`. | Await or `agent.cancel_run(run)` before clearing or deleting that session. |
| `RuntimeError: stream_sync() cannot be called from within a running event loop` | Called `stream_sync()` inside an `async def` (e.g., FastAPI/Jupyter). | Use `async for ev in agent.stream(...)` or `run = await agent.stream_run(...)`. |
| Tool call returns `needs_approval` after 120s | Mutating/dangerous tool wasn't approved in time. | Pre-authorize safe tools via `configure_permissions(allow_tools={...})` or register `set_callbacks(on_tool_approval=...)`. |
| Background threads hang on exit | Storage snapshot worker or memory daemon wasn't drained. | Always call `await agent.cleanup()` at shutdown. |
