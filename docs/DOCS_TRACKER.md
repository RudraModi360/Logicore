# Logicore V3 Documentation Tracker

Component-by-component tracker for the specification-grade developer documentation suite.
Each component is structured as a dedicated folder with `README.md` (overview & matrix), `architecture.md` (deep internals & PNG diagram), and dedicated per-implementation / per-subfeature specification files.

## Component Checklist

- [x] **Component 1 — Providers & Gateways (`docs/providers/`)** *(Completed & Restructured)*
  - [x] `docs/providers/README.md` — Landing page: short intro, supported-providers table (streaming ✓/✗), architecture link, per-provider links, `ProviderCapability` + `model_config` summary, custom-provider link
  - [x] `docs/providers/architecture.md` — Full-system pipeline (`Agent → LLMProvider → ResilientGateway → ProviderGateway → SDK → NormalizedMessage / failover`), formal Supported Providers & Aliases list (`nvidia`, `nim`, `llama-cpp`, `vllm`, `lm-studio`, `openai-compatible`), cross-referenced to per-provider docs
  - [x] `docs/providers/ollama.md` — Unified template: Installation → Config Reference → `model_config`/`ModelProfile` Parameters → Streaming vs. Non-Streaming → Capabilities (with unsupported rows) → Usage Recipes → Troubleshooting
  - [x] `docs/providers/openai.md` — Unified template with `model_config`/`ModelProfile` parameters, Responses vs. Chat Completions, reasoning models, explicit unsupported rows
  - [x] `docs/providers/gemini.md` — Unified template with `model_config`/`ModelProfile` parameters, implicit & explicit caching API, `thought_signature`, explicit unsupported rows
  - [x] `docs/providers/groq.md` — Unified template with `model_config`/`ModelProfile` parameters, dual-client architecture, TPM tuning, explicit unsupported rows
  - [x] `docs/providers/azure.md` — Unified template with `model_config`/`ModelProfile` parameters, all 4 `model_type` backends (`openai`, `anthropic`, `responses`, `inference`), `api_version` gating, explicit unsupported rows
  - [x] `docs/providers/custom-endpoints.md` — Unified template with `model_config`/`ModelProfile` parameters, all built-in aliases (`vllm`, `llama-cpp`, `lm-studio`, `nvidia`/`nim`, `openai-compatible`), explicit unsupported rows
  - [x] `docs/providers/custom-provider-guide.md` — Dev-only extension guide: subclassing `LLMProvider` & `ProviderGateway`, `_queue_stream`, `register_provider()`, `ResilientGateway` integration
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/getting-started.md`, `docs/api-reference.md`, and turned `docs/components/providers.md` into a routing hub to `docs/providers/`

- [x] **Component 2 — Agents, Variants & Plugins (`docs/agents/`)** *(Completed & Audited)*
  - [x] `docs/agents/README.md` — Landing page: intro, agent variants matrix (pre-loaded tools + streaming ✓/✗), architecture & recovery links, per-agent links, fluent `configure_*()` & `.use()` summary, custom plugin link
  - [x] `docs/agents/architecture.md` — Full turn pipeline (`InputEnricher → Session Scope → ChatOrchestrator → ContextEngine → ResilientGateway → ToolExecutor → StorageBridge`), supported agent classes table, `Agent.from_components()` DI, session locking/isolation, vision routing, 5-layer retry/recovery summary, shutdown lifecycle
  - [x] `docs/agents/core-agent.md` — Unified template: Installation → Config Reference (7-arg constructor, `from_components`, 9 `configure_*()` methods, full public methods & properties table, complete `LOGICORE_*` env vars) → `model_config`/`context_policy`/`runtime_config`/`InputEnricher`/`ToolExecutor` Parameters → Streaming vs. Non-Streaming → Capabilities → Usage Recipes → Troubleshooting
  - [x] `docs/agents/basic-agent.md` — Unified template for `BasicAgent`, `create_agent()`, `@tool`, `chat_sync()`, and `"chatbot"` fallback
  - [x] `docs/agents/smart-agent.md` — Unified template for `SmartAgent`, `"smart"` preset, solo reasoning prompt, `reason()`, and `status()`
  - [x] `docs/agents/copilot-agent.md` — Unified template for `CopilotAgent`, `"copilot"` preset, coding helpers, and isolated `discuss()`
  - [x] `docs/agents/mcp-agent.md` — Unified template for `MCPAgent`, 5 keyword-only MCP args, `tool_search_regex` auto-deferral rules (`>20` MCP / `>45` total), `preload_tools()`, and session TTL cleanup
  - [x] `docs/agents/retry-and-recovery.md` — Dedicated 5-layer recovery specification: `ResilientGateway` + `RetryPolicy` presets, `RuntimeConfig` (`RetryConfig`, `LoopDetectionConfig`, `ToolConfig`), `TurnRetryState` 11 one-shot guards & `TransitionReason`, `TurnRecoveryController` (truncation, server caps, pivots, parrot detection, premature finish, free bookkeeping), idempotent `ToolExecutor` auto-retry + `edit_file` auto-heal, `FeedbackHandler`, and `register_builtin_hooks()`
  - [x] `docs/agents/sessions-and-plugins.md` — Dev guide: `AgentSession`, `RecoveryState`, `@runtime_checkable AgentPlugin`, building & attaching custom plugins via `.use()` / `.unuse()`
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/getting-started.md`, `docs/api-reference.md`, and turned `docs/components/agents.md` into a routing hub to `docs/agents/`

- [x] **Component 3 — Storage: SQLite, Logs, Media & Cloud (`docs/storage/`)** *(Completed & Audited)*
  - [x] `docs/storage/README.md` — Landing page: opt-in intro, storage tiers matrix, architecture link, per-subsystem links, `StorageManager.from_backends` / `.use()` / `create_storage` quickstart, custom cloud backends link
  - [x] `docs/storage/architecture.md` — Full persistence pipeline (`Agent → StorageBridge → StorageManager → DatabaseBackend / MediaBackend / SnapshotWorker`), PNG diagram, registries, `isinstance` validation, `on_commit` hooks, security utilities (`logicore/storage/utils.py`), `LOGICORE_STORAGE_*` env vars
  - [x] `docs/storage/sqlite-backend.md` — Unified template: WAL-mode SQLite, `:memory:`, schema v2 (`schema_version`, `sessions`, `session_telemetry`, `pending_syncs`), v1→v2 auto-migration, `RLock` thread safety, `DatabaseConfig`
  - [x] `docs/storage/media-and-snapshots.md` — Unified template: `LocalMediaBackend`, `MediaInfo`, `FilesystemSnapshotBackend` (`max_versions=10`), `SessionManifest`/`AttachmentRef`, lazy `SnapshotWorker`, `pending_syncs` crash recovery, `atexit` drain
  - [x] `docs/storage/execution-logs-and-telemetry.md` — Unified template: bounded execution logs (`max_entries=200`), additive `save_telemetry()` vs. authoritative `upsert_telemetry()`, `get_telemetry_summary()`, `on_commit` hooks, VFS SHA-256 dedup, `StorageBridge` auto-restore
  - [x] `docs/storage/custom-cloud-backends.md` — Dev guide: 9-method `DatabaseBackend` (+ 14 optional defaults), 4-method `MediaBackend`, 6-method `SnapshotBackend`, backend registries (`register_database_backend` / `register_media_backend`), PostgreSQL + S3 blueprints
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/getting-started.md`, `docs/api-reference.md`, and turned `docs/components/storage.md` into a routing hub to `docs/storage/`

- [x] **Component 4 — Context Engine & Persistent Memory v2 (`docs/context-and-memory/`)** *(Completed & Audited)*
  - [x] `docs/context-and-memory/README.md` — Landing page: intro, subsystem matrix, architecture & deep-dive links, per-subsystem links, quickstart composing `.configure_context()` + `.use(PersistentMemory(...))`
  - [x] `docs/context-and-memory/architecture.md` — Full 3-plane Context Engine + Persistent Memory v2 pull-first architecture, embedded architecture diagram, compaction piggyback callback, KV-cache prefix stability invariant
  - [x] `docs/context-and-memory/context-engine.md` — Unified template: `ContextEngineAdapter`, `ContextManager`, 3 planes (`FileTracker`, `WorkingState`, `SessionStore`), 6 maintenance strategies, `TokenCounter` calibration, `ContextTelemetry`, troubleshooting
  - [x] `docs/context-and-memory/policy-and-compaction.md` — Unified template: `ModelProfile` 4-tier resolution, `KNOWN_REGISTRY`, tier ratios, derived token formulas, all 17 frozen `ContextV2Policy` sub-dataclasses, `configure_context()`, `update_context_policy()`, `context_diagnostics()`
  - [x] `docs/context-and-memory/persistent-memory-v2.md` — Unified template: `PersistentMemory`, `PersistentMemoryConfig`, 4 scopes & hybrid domain routing, `SalienceGate`, `MemoryDaemonWorker` (outbox, retries, circuit breaker, dead-letter), `DualConditionRollup`, taxonomy enums, troubleshooting
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/api-reference.md`, and turned `docs/components/context-and-memory.md` into a routing hub to `docs/context-and-memory/`

- [x] **Component 5 — Tools, Approvals & Parallelism (`docs/tools/`)** *(Completed & Audited)*
  - [x] `docs/tools/README.md` — Landing page: intro, subsystem matrix, architecture link, per-spec links, quickstart composing presets + `@tool` + `on_tool_approval`
  - [x] `docs/tools/architecture.md` — End-to-end tool dispatch pipeline, embedded `tools-and-mcp-architecture.gif`, 4-tier dispatch, `ToolContext` & `child_process_env()`, `ToolBudgetConfig` narrow-waist invariant, `ParallelBatcher`
  - [x] `docs/tools/builtin-tools-and-presets.md` — Unified template: `ToolRegistry`, all 7 `TOOL_PRESETS`, 14 `TOOL_CATEGORIES`, `SAFE_TOOLS`/`APPROVAL_REQUIRED_TOOLS`/`DANGEROUS_TOOLS`/`ALWAYS_ON_TOOLS`, `LOGICORE_BASH_*`, `ToolBudgetConfig`
  - [x] `docs/tools/builtin/` — 46 individual per-tool specification sheets (`<tool_name>.md`) + categorized `README.md` index generated from live AST/Pydantic schemas
  - [x] `docs/tools/custom-tools.md` — Unified template: `BaseTool` fail-closed hooks, `ToolResult`, `ToolContext`, `child_process_env()`, `@tool`, `add_custom_tool()`, `register_tool_from_function()`, `verify_prompt_tools()`
  - [x] `docs/tools/permissions-and-parallelism.md` — Unified template: `PermissionSystem` (4 modes, 3 decisions), `ToolExecutor` approvals & `ApprovalDecision`, `classify_tool_risk()`, headless guard, `ParallelBatcher`, `ToolFailoverReason` & `RecoveryAction`, `edit_file` auto-heal
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/getting-started.md`, and `docs/api-reference.md` to link cleanly into `docs/tools/`

- [x] **Component 6 — Model Context Protocol (`docs/mcp/`)** *(Completed & Audited)*
  - [x] `docs/mcp/README.md` — Landing page: intro, subsystem matrix, architecture link, per-spec links, quickstart connecting an MCP server, configuration summary
  - [x] `docs/mcp/architecture.md` — End-to-end stdio lifecycle, embedded `tools-and-mcp-architecture.gif` & `mcp-deferred-loading.gif`, `_SAFE_ENV_KEYS` isolation, recursion guard, `ToolExecutor` approval integration
  - [x] `docs/mcp/client-and-config.md` — Unified template: `MCPClientManager`, `mcp.json` schema, `_SAFE_ENV_KEYS`, 10s connect / 5s cleanup bounds, `CallToolResult` normalization, disabled-server/tool filtering, explicit unsupported rows
  - [x] `docs/mcp/deferred-tool-loading.md` — Unified template: `MCPAgent` 5 keyword-only MCP args, auto-deferral rules (`>20` MCP / `>45` total / `tool_threshold=15`), `tool_search_regex`, `preload_tools()`, `get_registry_stats()`, `export_mcp_config()`, session TTL cleanup
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/getting-started.md`, `docs/api-reference.md`, `docs/tools/README.md`, and turned `docs/components/tools-and-mcp.md` into a routing hub

- [x] **Component 7 — Multi-Root Skills System (`docs/skills/`)** *(Completed & Audited)*
  - [x] `docs/skills/README.md` — Landing page: intro, subsystem matrix, architecture link, per-spec links, multi-root quickstart, configuration summary
  - [x] `docs/skills/architecture.md` — 3-layer capability package model, multi-root precedence, KV-cache-safe JSON-quoted prompt indexing, AST safety validator, and remote bundle security pipeline
  - [x] `docs/skills/builtin-skills.md` — Unified template: all 4 default Office skills (`word_operations`, `excel_operations`, `powerpoint_operations`, `pdf_operations`), helper scripts, `LoadSkillTool`, `SkillLoader` caching & graphs
  - [x] `docs/skills/authoring-and-installing.md` — Unified template: `SKILL.md` frontmatter (`SkillMetadata`), `build_skill_index()`, `install_from_url()` / `fetch_bundle()` safety caps & suffix rules, explicit unsupported rows
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/api-reference.md`, `docs/mcp/README.md`, `docs/context-and-memory/policy-and-compaction.md`, and turned `docs/components/skills.md` into a routing hub

- [x] **Component 8 — Streaming, Hooks, Telemetry & Tasks (`docs/runtime/`)** *(Completed & Audited)*
  - [x] `docs/runtime/README.md` — Landing page: intro, subsystem matrix, embedded `runtime-request-lifecycle.gif`, per-spec links, combined streaming + hook + telemetry quickstart, configuration summary
  - [x] `docs/runtime/streaming-and-sse.md` — Unified template: all 14 `StreamEventType` values, `StreamEvent`, `StreamEmitter` bounded backpressure & cross-thread marshalling, `get/set/reset_current_emitter`, `AgentRunResult`, `as_sse` / `events_to_sse` / `SSE_DONE`, `make_console_stream_handler`, explicit unsupported rows
  - [x] `docs/runtime/hooks.md` — Unified template: `HookSystem`, all 8 `HookPoint`s in execution order, all 6 `HookAction`s & terminal precedence rules, `HookContext`, `HookResult`, `fail_fast` vs. error isolation, sync `asyncio.to_thread` bridging, `get_stats()`, explicit unsupported rows
  - [x] `docs/runtime/telemetry-tasks-cron.md` — Unified template: `TelemetryTracker`, `TokenBreakdown`, `SessionMetrics`, `CanonicalUsage`, 5-tier `Decimal` pricing, `TaskManager` DAG & cascade unblocking, `TaskStore` locks (`NoOpLock`, `ThreadLock`, `FileLock`), `ActivityTracker`, `SessionProgressWriter`, links to all 14 built-in task/plan/cron tool specs, explicit unsupported rows
  - [x] Routing fixes: updated `README.md`, `docs/README.md`, `docs/getting-started.md`, `docs/api-reference.md`, and turned `docs/components/streaming-hooks-telemetry.md` into a routing hub

- [x] **Final Integration**
  - [x] Updated `README.md`, `docs/README.md`, `docs/getting-started.md`, and `docs/api-reference.md` to link cleanly into all 8 component folders (with backward-compatible routing hubs in `docs/components/`).
  - [x] Ran automated full-repository relative-link & image-embed verifier across `README.md` and every `.md` file under `docs/`.
