# Streaming, Hooks, Telemetry & Tasks (`docs/runtime/`)

Logicore V3 separates **model reasoning** from **runtime observability and execution control** across four cohesive subsystems:

1. **Event-Driven Streaming & SSE (`logicore.stream`)** — Typed `StreamEvent` bus (14 event types), bounded backpressure `StreamEmitter`, cancellable `AgentRunResult`, console formatter, and Server-Sent Events (`as_sse`).
2. **Execution Lifecycle Hooks (`logicore.runtime.hooks`)** — `HookSystem` interceptors at 8 deterministic lifecycle points with 6 control actions (`CONTINUE`, `MODIFY`, `SKIP`, `SYNTHESIZE`, `RETRY`, `ABORT`).
3. **Telemetry & Cost Estimation (`logicore.telemetry`)** — Provider-agnostic `CanonicalUsage` normalization (5 token buckets), `TelemetryTracker` latency percentiles and cache analytics, and multi-tier `Decimal` cost estimation.
4. **Tasks, Plan Mode & Cron (`logicore.tasks`, `logicore.tools.plan`, `logicore.tools.cron`)** — File-per-task DAG `TaskManager` / `TaskStore`, `ActivityTracker`, `SessionProgressWriter`, plan-before-execute tools, and agent-managed cron jobs.

---

## Runtime Architecture Overview

![Logicore V3 Runtime Request Lifecycle](../assets/runtime-request-lifecycle.gif)

---

## Supported Subsystems Matrix

| Subsystem | Package | Primary Entry Points | Streaming / Async | Specification |
|---|---|---|---|---|
| **Streaming & SSE** | `logicore.stream` | `StreamEvent`, `StreamEmitter`, `AgentRunResult`, `as_sse`, `make_console_stream_handler` | ✓ Native async + `stream_sync` | [streaming-and-sse.md](streaming-and-sse.md) |
| **Execution Hooks** | `logicore.runtime.hooks` | `HookSystem`, `HookPoint` (8), `HookAction` (6), `HookContext`, `HookResult` | ✓ Native async + sync via `to_thread` | [hooks.md](hooks.md) |
| **Telemetry & Pricing** | `logicore.telemetry` | `TelemetryTracker`, `TokenBreakdown`, `SessionMetrics`, `CanonicalUsage`, `estimate_usage_cost` | ✓ Thread-safe sync API | [telemetry-tasks-cron.md](telemetry-tasks-cron.md) |
| **Tasks, Planning & Cron** | `logicore.tasks`, `logicore.tools` | `TaskManager`, `TaskStore`, `ActivityTracker`, `SessionProgressWriter`, Plan & Cron tools | ✓ Sync store + async tool wrappers | [telemetry-tasks-cron.md](telemetry-tasks-cron.md) |

---

## Specification Guides

- **[Streaming & SSE (`streaming-and-sse.md`)](streaming-and-sse.md)** — All 14 `StreamEventType` values, `StreamEmitter` backpressure & cross-thread marshalling, `ContextVar` tool emitter propagation, `AgentRunResult` cancellation, `as_sse` / `events_to_sse`, and `make_console_stream_handler`.
- **[Execution Lifecycle Hooks (`hooks.md`)](hooks.md)** — `HookSystem` registration & priority ordering, all 8 `HookPoint` stages, all 6 `HookAction` precedence rules, `fail_fast` vs. error isolation, sync-to-thread bridging, and execution stats.
- **[Telemetry, Tasks, Planning & Cron (`telemetry-tasks-cron.md`)](telemetry-tasks-cron.md)** — `TelemetryTracker`, `CanonicalUsage`, multi-tier `Decimal` pricing, `TaskManager` DAG dependencies & cascade unblocking, `TaskStore` locking (`NoOpLock`, `ThreadLock`, `FileLock`), `SessionProgressWriter`, and links to all 14 built-in task/plan/cron tool specs.

---

## Quickstart: Streaming + Hook + Telemetry Together

```python
import asyncio
from logicore import Agent, StreamEventType
from logicore.runtime.hooks.types import HookPoint, HookAction, HookContext, HookResult


def block_env_reads(ctx: HookContext) -> HookResult:
    if ctx.tool_name == "read_file" and ".env" in str(ctx.tool_args):
        return HookResult(
            action=HookAction.SKIP,
            skip_reason="Reading .env files is blocked by policy.",
        )
    return HookResult(action=HookAction.CONTINUE)


async def main():
    agent = (
        Agent(provider="ollama", model="qwen3:8b")
        .configure_tools(tool_preset="lightweight")
        .configure_telemetry(telemetry=True, debug=False)
    )

    # Register a BEFORE_TOOL_EXECUTION guardrail hook
    agent._chat_orchestrator._hook_system.add_hook(
        name="block_env_reads",
        hook_point=HookPoint.BEFORE_TOOL_EXECUTION,
        hook_fn=block_env_reads,
        priority=10,
    )

    run = await agent.stream_run("Inspect README.md and summarize the project.", session_id="demo")
    async for ev in run.stream_events():
        if ev.type == StreamEventType.TOKEN:
            print(ev.data.get("delta", ""), end="", flush=True)
        elif ev.type == StreamEventType.TOOL_CALL_START:
            print(f"\n[tool] {ev.data.get('name')}({ev.data.get('args')})")

    final_text = await run
    print("\n\nUsage:", agent.usage)
    print("Telemetry:", agent.telemetry)


asyncio.run(main())
```

---

## Configuration Summary

| Fluent Agent Method | Controls | Default |
|---|---|---|
| `agent.stream_run(...)` / `agent.astream(...)` | Returns cancellable `AgentRunResult` backed by `StreamEmitter(maxsize=1024)` | Bounded queue `maxsize=1024` |
| `agent.stream(...)` / `agent.stream_sync(...)` | Async event generator or zero-boilerplate synchronous callback runner | `on_token` / `on_event` callbacks |
| `agent.configure_telemetry(telemetry=..., debug=...)` | Enables full `TelemetryTracker` session analytics & debug logging | `telemetry=False`, canonical counters always active |
| `agent.configure_planning(plan_mode=..., load_plan_tools=...)` | Activates plan-before-execute mode and mounts the 5 plan tools | `plan_mode=False`, `load_plan_tools=False` |
| `agent.get_task_manager(session_id=...)` | Lazily initializes an isolated per-session `TaskManager` + `TaskStore` | Lazy on first access (zero disk writes until used) |

---

## Related Documentation

- **[Agents & Core Runtime](../agents/README.md)** — `Agent` fluent API, `ChatOrchestrator`, and 5-layer [Retry & Recovery](../agents/retry-and-recovery.md)
- **[Tools, Approvals & Parallelism](../tools/README.md)** — `ToolExecutor`, `PermissionSystem`, and individual [Built-in Tool Specs](../tools/builtin/README.md)
- **[Storage: SQLite, Logs & Snapshots](../storage/README.md)** — Persisting `session_telemetry` and execution logs across restarts
- **[Context Engine & Persistent Memory v2](../context-and-memory/README.md)** — `BEFORE_CONTEXT_COMPRESSION` hooks and token budget calibration
