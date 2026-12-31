# Tools, Approvals & Parallelism Architecture

Logicore V3 routes every tool invocation—whether built-in, user-defined, skill-provided, or MCP-backed—through a single execution pipeline managed by `ToolExecutor`, `PermissionSystem`, and `ParallelBatcher`.

![Tools and MCP Architecture](../assets/tools-and-mcp-architecture.gif)

## End-to-End Tool Execution Pipeline

```text
Model emits tool_calls[]
  │
  ▼
1. Tool Budget & Schema Assembly (pre-turn)
   └─ ToolExecutor.get_all_tools(budget_config=ToolBudgetConfig(...))
      └─ Core "narrow waist" (CORE_TOOL_NAMES) ALWAYS kept;
         deferrable MCP/plugin tools deferred when > ceiling
  │
  ▼
2. Parallel Batch Partitioning (ParallelBatcher.partition_call_batches)
   ├─ Contiguous distinct parallel-safe read-only calls -> (True, [batch])
   ├─ Splits batch on: approval-required call, non-read-only call, or duplicate loop_key
   └─ Computes per-call character budgets via compute_tool_caps()
  │
  ▼
3. Request-Scoped ToolContext Binding (contextvars.ContextVar)
   └─ Binds session_id, workspace_root, cwd, file_tracker, session_store,
      and extras (approval_timeout, allow_tools) for child_process_env()
  │
  ▼
4. Risk Classification & Approval Gate (ToolExecutor + PermissionSystem)
   ├─ classify_tool_risk() -> ('safe' | 'approval' | 'critical', reason)
   ├─ Session cache for network_egress group; NEVER caches _NON_CACHABLE_TOOLS
   ├─ on_tool_approval callback (or TTY prompt; auto-DENY when headless/no TTY)
   └─ Enforces approval_timeout -> structured needs_approval result on timeout
  │
  ▼
5. Deduplication & Cache Check (logicore/tools/dedup/)
   ├─ Bypasses cache for _NON_CACHABLE_TOOLS & _SESSION_SCOPED_TOOLS
   ├─ Checks session+workspace-scoped ResultCache (SHA-256 hash_tool_call)
   └─ Checks per-turn SemanticAnalyzer equivalence fallback
  │
  ▼
6. 4-Tier Unified Dispatch with Dual-Layer Timeout (_run_with_timeout -> _dispatch)
   ├─ Tier 1: custom_tool_executors  (async awaited; sync run on daemon thread)
   ├─ Tier 2: skill_tool_executors   (async awaited; sync run on daemon thread)
   ├─ Tier 3: mcp_managers           (await manager.execute_tool)
   └─ Tier 4: built-in ToolRegistry  (Pydantic args_schema validation + run())
  │
  ▼
7. Normalization, Structured Error Recovery & Auto-Heal
   ├─ normalize_tool_result() preserves content, error, meta, capped, images
   ├─ classify_tool_error() -> ToolFailoverReason + RecoveryAction
   │   └─ For idempotent/safe tools only: ROTATE_CREDENTIAL, RETRY_SAME, BACKOFF_AND_RETRY
   └─ Auto-heals edit_file read-before-edit errors by running read_file then retrying
```

## Key Architectural Invariants

### 1. Fail-Closed Safety by Default
Every `BaseTool` defaults to:
- `is_read_only() -> False`
- `is_concurrency_safe() -> False`
- `is_destructive() -> False`
- `interrupt_behavior() -> "block"`

Unannotated custom, skill, or MCP tools pass through `classify_tool_risk()`, which checks explicit metadata, built-in sets (`DANGEROUS_TOOLS` and `APPROVAL_REQUIRED_TOOLS` take precedence over heuristic `is_read_only()`), and verb regexes, failing closed to `"approval"` whenever intent is ambiguous.

### 2. Non-Blocking Sync Tool Isolation
Synchronous tools never execute directly on the event loop thread or starve the default thread-pool executor. `ToolExecutor._dispatch()` launches each sync tool on a dedicated daemon thread (`logicore-tool-<name>`) using `contextvars.copy_context()` so request-scoped `ToolContext` propagates cleanly while `asyncio.wait_for()` timeouts can cancel hung calls without blocking process exit.

### 3. Subprocess-Scoped Permission Propagation (`child_process_env`)
`ToolExecutor` never mutates process-global `os.environ` when setting `allow_tools` or `approval_timeout`. Instead, it stores them in `ToolContext.extras`, and `child_process_env()` builds a fresh environment dict for spawned subprocesses containing `LOGICORE_ALLOW_TOOLS` and `LOGICORE_APPROVAL_TIMEOUT`—preventing cross-agent leakage in multi-agent processes.

### 4. Narrow-Waist Progressive Tool Disclosure (`ToolBudgetConfig`)
When an agent connects to many MCP servers or plugins, `assemble_tool_defs()` protects the model's context window:
- Tools in `CORE_TOOL_NAMES` are **never** deferred.
- Tools with a namespace prefix (`:`) or outside `CORE_TOOL_NAMES` are deferrable when total schema tokens exceed `max_schema_tokens`, `threshold_pct` (default `25%` of `context_length`), or the `20,000`-token fallback ceiling.
- Deferred tool names are recorded on `ToolExecutor.last_deferred_tools` for on-demand discovery.

### 5. Deterministic Parallel Read-Only Batching
`ParallelBatcher` executes contiguous distinct parallel-safe calls concurrently via `asyncio.Semaphore(max_workers)` while guaranteeing:
- Interactive approval prompts are always serialized so `ALLOW_SESSION` propagates immediately.
- Duplicate `loop_key` calls in the same assistant message split into separate batches so they cannot race past the semantic loop guard.
- Exceptions in one worker never abort sibling calls, and results are finalized in the original tool-call order.

## Supported Subsystems

| Subsystem | Module Path | Specification |
| :--- | :--- | :--- |
| **Built-In Registry, Presets & Budget** | `logicore/tools/registry.py`, `logicore/tools/tool_budget.py` | [Built-In Tools & Presets](./builtin-tools-and-presets.md) |
| **Base Contracts & Custom Registration** | `logicore/tools/base.py`, `logicore/agent/tool_registrar.py` | [Custom Tools](./custom-tools.md) |
| **Permissions, Executor, Parallelism & Error Classifier** | `logicore/agent/permissions.py`, `logicore/agent/tool_executor.py`, `logicore/agent/parallel_batcher.py`, `logicore/tools/error_classifier.py` | [Permissions & Parallelism](./permissions-and-parallelism.md) |
| **Tool Deduplication & Caches** | `logicore/tools/dedup/` (`ResultCache`, `FileStateCache`, `SemanticAnalyzer`, `hash_engine`) | [Permissions & Parallelism](./permissions-and-parallelism.md) |
