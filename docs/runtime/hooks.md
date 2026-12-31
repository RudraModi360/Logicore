# Execution Lifecycle Hooks (`logicore.runtime.hooks`)

`HookSystem` provides deterministic, priority-ordered middleware across **8 lifecycle points** in every agent turn. Hooks can inspect context, rewrite messages or tool arguments, short-circuit tool execution, synthesize model responses without hitting the LLM, request retries, or abort a turn cleanly.

---

## Installation

`HookSystem` is included in core `logicore` with zero extra dependencies.

```bash
pip install logicore
```

---

## Configuration Reference

### Core Classes & Global Registry

| Symbol | Module | Signature & Defaults | Purpose |
|---|---|---|---|
| `HookSystem` | `logicore.runtime.hooks.system` | `HookSystem(fail_fast: bool = False)` | Registers, orders, executes, and tracks telemetry for lifecycle hooks |
| `HookPoint` | `logicore.runtime.hooks.types` | `class HookPoint(Enum)` | 8 deterministic lifecycle interception points |
| `HookAction` | `logicore.runtime.hooks.types` | `class HookAction(Enum)` | 6 control-flow decisions returned by hooks |
| `HookContext` | `logicore.runtime.hooks.types` | Dataclass passed into every hook | Snapshot of messages, tools, model response, tool call/result, session, turn |
| `HookResult` | `logicore.runtime.hooks.types` | Dataclass returned by every hook (default `HookAction.CONTINUE`) | Carries action, modified payloads, `synthesized_response`, `skip_reason`, and `metadata` |
| `HookError` | `logicore.runtime.hooks.system` | `HookError(hook_name, hook_point, original_error)` | Raised only when `HookSystem(fail_fast=True)` encounters a hook exception |
| `get_default_hook_system()` | `logicore.runtime.hooks.system` | `() -> HookSystem` | Lazily creates and returns the process-wide default `HookSystem` |
| `set_default_hook_system(hs)` | `logicore.runtime.hooks.system` | `(HookSystem) -> None` | Replaces the process-wide default `HookSystem` |

### `HookSystem` Management & Execution Methods

| Method | Signature | Behavior |
|---|---|---|
| `register(...)` | `@hooks.register(hook_point, priority=100, name=None, description="")` | Decorator registration. Defaults `name` to `fn.__name__`. |
| `add_hook(...)` | `add_hook(name, hook_point, hook_fn, priority=100, enabled=True, description="")` | Programmatic registration. Replaces any existing hook with the same `name` at the same `hook_point`; sorts ascending by `priority`. |
| `remove_hook(...)` | `remove_hook(name, hook_point=None) -> bool` | Removes matching hook from one `hook_point` or across all 8 points if `hook_point=None`. |
| `enable_hook(...)` | `enable_hook(name, enabled=True) -> bool` | Toggles a registered hook on or off without removing it. |
| `get_hooks(hook_point)` | `(HookPoint) -> List[RegisteredHook]` | Returns all registered hooks at a point in execution order. |
| `get_all_hooks()` | `() -> Dict[HookPoint, List[RegisteredHook]]` | Returns a copy of all registrations across all 8 points. |
| `execute(...)` | `await execute(hook_point, context) -> HookResult` | Runs all enabled hooks at `hook_point` in ascending `priority` order and merges results. |
| `execute_before_model(...)` | `await execute_before_model(messages, tools=None, session_id="", turn_number=0, metadata=None)` | Convenience wrapper for `HookPoint.BEFORE_MODEL`. |
| `execute_after_model(...)` | `await execute_after_model(model_response, messages, session_id="", turn_number=0, metadata=None)` | Convenience wrapper for `HookPoint.AFTER_MODEL`. |
| `execute_before_tool(...)` | `await execute_before_tool(tool_name, tool_args, session_id="", turn_number=0, metadata=None)` | Convenience wrapper for `HookPoint.BEFORE_TOOL_EXECUTION`. |
| `execute_after_tool(...)` | `await execute_after_tool(tool_name, tool_args, tool_result, session_id="", turn_number=0, metadata=None)` | Convenience wrapper for `HookPoint.AFTER_TOOL_EXECUTION`. |
| `get_stats()` / `reset_stats()` | `() -> Dict[str, Any]` / `() -> None` | Reports `total_executions`, `total_errors`, `by_point`, and `by_hook` (`executions`, `errors`, `total_time_ms`). |

### Environment Variables

`logicore.runtime.hooks` does not read any dedicated environment variables.

---

## Configuration Parameters

### All 8 `HookPoint` Stages (In Execution Order)

| Order | `HookPoint` | Fires When | Key `HookContext` Fields |
|---|---|---|---|
| 1 | `BEFORE_MODEL` | Right before sending messages & tools to the LLM | `messages`, `tools`, `session_id`, `turn_number` |
| 2 | `AFTER_MODEL` | Right after receiving the LLM response, before tool dispatch | `model_response`, `messages`, `session_id`, `turn_number` |
| 3 | `BEFORE_TOOL_SELECTION` | Before filtering/selecting tools for the turn | `tools`, `messages`, `session_id`, `turn_number` |
| 4 | `AFTER_TOOL_SELECTION` | After tool subset selection completes | `tools`, `tool_calls`, `session_id`, `turn_number` |
| 5 | `BEFORE_TOOL_EXECUTION` | Before each individual tool invocation | `tool_name`, `tool_args`, `session_id`, `turn_number` |
| 6 | `AFTER_TOOL_EXECUTION` | After each individual tool finishes | `tool_name`, `tool_args`, `tool_result`, `session_id`, `turn_number` |
| 7 | `BEFORE_CONTEXT_COMPRESSION` | Before the Context Engine runs compaction/pruning | `messages`, `session_id`, `turn_number`, `metadata` |
| 8 | `AFTER_TURN` | After the full turn (model + tools) completes | `messages`, `model_response`, `session_id`, `turn_number` |

### All 6 `HookAction` Values & Precedence Rules

When multiple hooks are registered at the same `HookPoint`, they execute in **ascending `priority` order** (lower integer runs first; default `100`):

| `HookAction` | Terminal? | Merge / Precedence Behavior |
|---|---|---|
| `CONTINUE` | No | Default no-op; passes control to the next hook (still merges any `metadata` dict keys). |
| `MODIFY` | No | Chains mutations forward: updates `context` (`messages`, `tools`, `tool_calls`, `tool_args`, `tool_result`) so downstream hooks see the modified payload. |
| `RETRY` | No | Signals the orchestrator to retry the stage; remaining hooks still run unless a terminal action fires. |
| `SKIP` | **Yes (first wins)** | Immediately stops executing remaining hooks at this point and returns `skip_reason` (e.g., skips a blocked tool call). |
| `SYNTHESIZE` | **Yes (first wins)** | `BEFORE_MODEL` only: immediately stops remaining hooks and returns `synthesized_response` without calling the LLM. |
| `ABORT` | **Yes (first wins)** | Immediately stops remaining hooks and signals the orchestrator to abort the turn. |

### `HookSystem(fail_fast=...)` Error Handling

- **`fail_fast=False` (default)**: Exceptions raised inside a hook are caught, logged with `exc_info=True`, counted in `get_stats()["total_errors"]` and `by_hook[name]["errors"]`, and execution continues to the next hook.
- **`fail_fast=True`**: The first hook exception immediately raises `HookError(hook_name, hook_point, original_error)`.

---

## Sync vs. Async Execution

`HookSystem.execute(...)` is `async`, but individual hook callbacks can be written as either `async def` or synchronous `def`:

| Hook Signature | Execution Mechanism | ContextVar & Event-Loop Safety |
|---|---|---|
| `async def my_hook(ctx: HookContext) -> HookResult` | Awaited directly on the active event loop. | Full native async concurrency and `ContextVar` inheritance. |
| `def my_hook(ctx: HookContext) -> HookResult` | Offloaded via `await asyncio.to_thread(hook_fn, context)`. | Never blocks the event loop; `asyncio.to_thread` preserves Python `ContextVars` (including the active `StreamEmitter`). |

If a hook returns `None` instead of a `HookResult`, `HookSystem` treats it as `HookResult(action=HookAction.CONTINUE)`.

---

## Capabilities

| Capability | Status | Details |
|---|---|---|
| 8 deterministic turn lifecycle points (`HookPoint`) | **Supported** | Covers model calls, tool selection, tool execution, context compression, and turn completion. |
| 6 control actions (`CONTINUE`, `MODIFY`, `SKIP`, `SYNTHESIZE`, `RETRY`, `ABORT`) | **Supported** | Chained `MODIFY` mutations and first-wins terminal actions. |
| Priority ordering & runtime enable/disable | **Supported** | Lower integer `priority` runs first; `enable_hook(name, False)` toggles without unregistering. |
| Both `async def` and sync `def` hooks | **Supported** | Sync hooks run via `asyncio.to_thread` with `ContextVar` propagation. |
| Built-in execution & latency stats (`get_stats()`) | **Supported** | Tracks execution counts, error counts, and cumulative `total_time_ms` per hook and per point. |
| Error isolation vs. `fail_fast=True` | **Supported** | Isolates failing hooks by default; raises `HookError` when `fail_fast=True`. |
| Declarative YAML/JSON hook loading | **Unsupported** | Hooks are Python callables registered via `@hooks.register(...)` or `hooks.add_hook(...)`. |
| Distributed / cross-process hook execution | **Unsupported** | `HookSystem` runs in-process inside the agent's `ChatOrchestrator`. |
| `SYNTHESIZE` on non-`BEFORE_MODEL` hook points | **Unsupported** | `HookAction.SYNTHESIZE` is only meaningful at `HookPoint.BEFORE_MODEL` to bypass the LLM call. |

---

## Usage Recipes

### 1. Security Guardrail: Block Sensitive Tool Arguments (`SKIP`)

```python
from logicore import Agent
from logicore.runtime.hooks.types import HookPoint, HookAction, HookContext, HookResult


def block_secret_reads(ctx: HookContext) -> HookResult:
    path = str((ctx.tool_args or {}).get("path", ""))
    if ctx.tool_name in ("read_file", "edit_file") and any(s in path for s in (".env", "id_rsa")):
        return HookResult(
            action=HookAction.SKIP,
            skip_reason=f"Access to sensitive path '{path}' is denied by policy.",
        )
    return HookResult(action=HookAction.CONTINUE)


agent = Agent(provider="ollama", model="qwen3:8b").configure_tools(tool_preset="lightweight")
agent._chat_orchestrator._hook_system.add_hook(
    name="block_secret_reads",
    hook_point=HookPoint.BEFORE_TOOL_EXECUTION,
    hook_fn=block_secret_reads,
    priority=10,
)
```

### 2. Response Cache / Short-Circuit Before the LLM (`SYNTHESIZE`)

```python
from logicore.runtime.hooks.system import HookSystem
from logicore.runtime.hooks.types import HookPoint, HookAction, HookContext, HookResult

hooks = HookSystem()
FAQ_CACHE = {"ping": "pong"}


@hooks.register(HookPoint.BEFORE_MODEL, priority=5, description="Instant FAQ cache")
async def faq_cache(ctx: HookContext) -> HookResult:
    last_msg = ctx.messages[-1]["content"] if ctx.messages else ""
    if isinstance(last_msg, str) and last_msg.strip().lower() in FAQ_CACHE:
        return HookResult(
            action=HookAction.SYNTHESIZE,
            synthesized_response=FAQ_CACHE[last_msg.strip().lower()],
        )
    return HookResult(action=HookAction.CONTINUE)
```

### 3. Redacting Tool Outputs Before They Enter Context (`MODIFY`)

```python
import re
from logicore.runtime.hooks.types import HookPoint, HookAction, HookContext, HookResult

SECRET_RE = re.compile(r"(sk-[A-Za-z0-9]{16,})")


def redact_api_keys(ctx: HookContext) -> HookResult:
    if isinstance(ctx.tool_result, str) and SECRET_RE.search(ctx.tool_result):
        cleaned = SECRET_RE.sub("[REDACTED_KEY]", ctx.tool_result)
        return HookResult(action=HookAction.MODIFY, tool_result=cleaned)
    return HookResult(action=HookAction.CONTINUE)
```

### 4. Inspecting Hook Latency & Error Telemetry

```python
stats = agent._chat_orchestrator._hook_system.get_stats()
print("Total hook calls:", stats["total_executions"])
print("Total hook errors:", stats["total_errors"])
for hook_name, info in stats["by_hook"].items():
    print(f"  {hook_name}: {info['executions']} calls, {info['total_time_ms']:.2f} ms")
```

---

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| Hook silently fails and is skipped | Default `HookSystem(fail_fast=False)` catches exceptions to protect the agent loop. | Check `hooks.get_stats()["by_hook"]` for `errors > 0`, inspect debug logs, or pass `fail_fast=True` in tests to surface `HookError` immediately. |
| Second `MODIFY` hook overwrites or misses the first hook's changes | Both hooks registered with the same `priority` or read an immutable external copy instead of `ctx`. | Assign explicit ascending `priority` values (e.g., `10`, `20`) and read from `ctx.messages` / `ctx.tool_args` / `ctx.tool_result`, which `HookSystem` updates after each `MODIFY`. |
| Re-registering a hook replaced an older one unexpectedly | `add_hook()` replaces any existing hook with the exact same `name` at the same `hook_point`. | Give distinct hooks unique `name` strings (or rely on distinct function names when using `@hooks.register`). |
| Hook runs on every turn even after you tried to disable it | `enable_hook(name, enabled=False)` returned `False` because of a name mismatch. | Verify the exact registered name via `hooks.get_all_hooks()`. |
