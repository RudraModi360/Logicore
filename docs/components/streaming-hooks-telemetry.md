# Streaming, Hooks, Telemetry & Tasks (Moved)

The **Streaming, Hooks, Telemetry & Tasks** documentation has moved into a dedicated specification suite under [`docs/runtime/`](../runtime/README.md):

- **[Runtime Overview & Quickstart](../runtime/README.md)** — Subsystem matrix, lifecycle diagram, and combined quickstart
- **[Streaming & SSE](../runtime/streaming-and-sse.md)** — All 14 `StreamEventType` values, `StreamEmitter`, `AgentRunResult`, `as_sse`, and `make_console_stream_handler`
- **[Execution Lifecycle Hooks](../runtime/hooks.md)** — `HookSystem`, 8 `HookPoint`s, 6 `HookAction`s, priority ordering, and `fail_fast` vs. error isolation
- **[Telemetry, Pricing, Tasks, Planning & Cron](../runtime/telemetry-tasks-cron.md)** — `TelemetryTracker`, `CanonicalUsage`, 5-tier `Decimal` pricing, `TaskManager`/`TaskStore`, Plan Mode, and Cron tools
