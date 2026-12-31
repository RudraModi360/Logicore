# Permissions, Approvals & Parallelism

Logicore V3 enforces tool safety, human-in-the-loop approvals, bounded timeouts, deduplication, structured error recovery, and parallel read-only execution through four tightly coordinated components: `PermissionSystem`, `ToolExecutor`, `ParallelBatcher`, and `classify_tool_error()`.

## Installation

Permissions, approvals, parallelism, and error classification are built into the core Logicore package:

```bash
pip install logicore
```

## Configuration Reference

### `ToolExecutor` Constructor (`logicore/agent/tool_executor.py`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `debug` | `bool` | `False` | Enables verbose tool call/result/cache debug logs. |
| `approval_timeout` | `float \| None` | `None` *(or `LOGICORE_APPROVAL_TIMEOUT`)* | Max seconds to wait for an approval callback before returning a structured `needs_approval=True, timed_out=True` result. `None` waits indefinitely. |
| `allow_tools` | `set[str] \| None` | `set()` *(or `LOGICORE_ALLOW_TOOLS`)* | Pre-approved tool names that skip approval prompts completely. |
| `default_tool_timeout` | `float \| None` | `30.0` *(or `LOGICORE_TOOL_TIMEOUT`)* | Default per-call execution timeout in seconds (clamped to `max_tool_timeout`). |
| `max_tool_timeout` | `float \| None` | `300.0` *(or `LOGICORE_TOOL_TIMEOUT_MAX`)* | Hard per-call timeout ceiling in seconds (`bash` gets a `+5s` grace buffer so its internal process-tree killer finishes cleanly). |
| `workspace_root` | `str \| None` | `None` | Realpath-resolved workspace root scoped into `ToolContext` and cache keys. |

### `PermissionSystem` Constructor (`logicore/agent/permissions.py`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `mode` | `PermissionMode` | `PermissionMode.DEFAULT` | Initial permission mode: `DEFAULT` (`"default"`), `AUTO` (`"auto"`), `PLAN` (`"plan"`), or `BYPASS` (`"bypassPermissions"`). |

### Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `LOGICORE_TOOL_TIMEOUT` | `30` | Default tool execution timeout in seconds. |
| `LOGICORE_TOOL_TIMEOUT_MAX` | `300` | Maximum allowed tool execution timeout in seconds. |
| `LOGICORE_APPROVAL_TIMEOUT` | *(unset / infinite)* | Fallback timeout (seconds) for waiting on user approval. Propagated to child subprocesses via `child_process_env()`. |
| `LOGICORE_ALLOW_TOOLS` | *(unset)* | JSON array of pre-approved tool names (e.g., `'["read_file","web_search"]'`). Propagated to child subprocesses via `child_process_env()`. |

## Configuration Parameters

### `PermissionMode` & `PermissionDecision` Matrix (`logicore/agent/permissions.py`)

Evaluation order inside `PermissionSystem.check_permission(tool, args, context)`:

1. **`tool.is_read_only(args) == True`** -> `PermissionDecision.ALLOW` (always allowed).
2. **`mode == PermissionMode.PLAN`** -> `PermissionDecision.ALLOW` **only** if `os.path.realpath(target_file) == os.path.realpath(context["plan_file_path"])`; otherwise `PermissionDecision.DENY` (checked *before* destructive/auto rules so writes stay blocked).
3. **`tool.is_destructive(args) == True`** -> `PermissionDecision.ASK` (always asks outside `PLAN`).
4. **`mode == PermissionMode.DEFAULT`** -> `PermissionDecision.ASK`.
5. **`mode == PermissionMode.AUTO`** -> `PermissionDecision.ALLOW`.
6. **`mode == PermissionMode.BYPASS`** -> `PermissionDecision.ALLOW`.

`enter_plan_mode()` stashes the prior mode in `pre_plan_mode`; `exit_plan_mode()` restores it (failing safe to `PermissionMode.DEFAULT` if none was stashed). `ToolPermissionChecker.check_and_execute()` fails closed on `ASK` by returning `{"success": False, "needs_approval": True, ...}`.

### 3-Tier Risk Classification (`classify_tool_risk`)

`ToolExecutor.get_tool_risk(name, args)` resolves risk in strict order:
1. Explicit caller metadata (`explicit_is_destructive` -> `"critical"`, `explicit_requires_approval=False` -> `"safe"`, `explicit_requires_approval=True` -> `"approval"`, `explicit_is_read_only=True` -> `"safe"`).
2. `BaseTool.is_destructive(args)` -> `"critical"`.
3. Built-in `DANGEROUS_TOOLS` (`delete_file`, `bash`, `git_command`) -> `"critical"`; `APPROVAL_REQUIRED_TOOLS` -> `"approval"` *(takes precedence over `is_read_only()` so `bash` and network egress tools cannot bypass approval gates)*.
4. `BaseTool.is_read_only(args)` or `SAFE_TOOLS` -> `"safe"`.
5. Heuristic verb matching over name + description (`_CRITICAL_RISK_RE`, `_APPROVAL_RISK_RE`, `_READ_ONLY_RISK_RE`).
6. **Fail-closed fallback**: `"approval"`.

### `ApprovalDecision` & Callback Contract

`on_tool_approval` may be sync or async and accepts either `(session_id, tool_name, args)` or `(session_id, tool_name, args, risk_info)` where `risk_info = {"risk": ..., "reason": ..., "group": ...}`:

| Return Value | Normalized Behavior |
| :--- | :--- |
| `ApprovalDecision.DENY` / `False` / `"no"` / `{"approved": False}` / `None` | Blocks the tool call (fails closed). |
| `ApprovalDecision.ALLOW_ONCE` / `True` / `"yes"` / `{"approved": True}` | Allows this single call only. |
| `ApprovalDecision.ALLOW_SESSION` / `"all"` / `"always"` / `{"approved": True, "approve_all": True}` | Grants session-wide approval (`network_egress` cache for web tools, or `_session_allow_all` for the session). |
| `dict` without `"approved"` key | Backward-compatible `ALLOW_ONCE` substituting the returned dict as mutated tool `args`. |

- **Trust-boundary grouping**: `_NETWORK_EGRESS_TOOLS` (`web_search`, `image_search`, `url_fetch`) share a single `"network_egress"` session cache key so approving internet access once covers all three for that session.
- **Never cached**: `_NON_CACHABLE_TOOLS` (`delete_file`, `bash`, `git_command`) are never session-cached as approved unless explicit `ALLOW_SESSION` ("All") or `allow_tools` / `auto_approve_all` is set.
- **Headless guard**: When no `on_tool_approval` callback is provided and `sys.stdin.isatty()` is `False`, the default callback immediately returns `ApprovalDecision.DENY` instead of hanging on `input()`.

### Parallel Read-Only Batching (`ParallelBatcher`)

| Symbol | Behavior |
| :--- | :--- |
| `PARALLEL_SAFE_READ_ONLY_TOOLS` | 18 stateless read-only tools (`read_file`, `search_text`, `search_files`, `list_files`, `view_image`, `web_search`, `url_fetch`, `fetch_url`, `image_search`, `read_document`, `media_search`, `list_processes`, `get_process_info`, `get_process_output`, `tail_process_output`, `datetime`, `search_history`, `read_history`). |
| `is_parallel_safe(name, args, ...)` | Returns `False` if `needs_approval=True`; honors explicit `tool.is_concurrency_safe(args)`; checks `PARALLEL_SAFE_READ_ONLY_TOOLS`; classifies read-only `bash` commands via `is_read_only_bash()`. |
| `partition_call_batches(calls, ...)` | Groups contiguous distinct parallel-safe calls into `(True, [calls])` and isolates mutating, approval-required, or duplicate-`loop_key` calls into sequential `(False, [call])` batches. |
| `execute_batch_parallel(items, run_one, max_workers=4)` | Runs batch concurrently under `asyncio.Semaphore(max_workers)` with per-item exception isolation and original-order results. |
| `compute_tool_caps(num_calls, prompt_limit=128000, max_tool_chars=24000, max_unit_ratio=0.18)` | Returns `(cap, read_cap)` character budgets scaled by batch size `num_calls`. |

### Caching, Deduplication & Structured Error Recovery

- **Result cache & semantic dedup (`logicore/tools/dedup/`)**: Caches successful non-stateful tool outputs scoped by `f"{session_id}::{workspace_root}::{sha256_signature}"` plus a per-turn `SemanticAnalyzer` fallback. `_NON_CACHABLE_TOOLS` and `_SESSION_SCOPED_TOOLS` (`view_image`, `read_file`, `write_file`, `write_file_chunked`, `edit_file`, `list_files`, `search_files`, `search_text`) always bypass the cross-session cache.
- **Structured error classification (`classify_tool_error`)**: Pure, side-effect-free classifier mapping tool exceptions to 16 `ToolFailoverReason` values (`timeout`, `overloaded`, `server_error`, `auth`, `auth_permanent`, `rate_limit`, `context_overflow`, `payload_too_large`, `image_too_large`, `content_policy_blocked`, `model_not_found`, `format_error`, `validation`, `not_found`, `permission`, `unknown`) and 7 `RecoveryAction` strategies (`RETRY_SAME`, `RETRY_DIFFERENT`, `ROTATE_CREDENTIAL`, `COMPRESS_CONTEXT`, `BACKOFF_AND_RETRY`, `INJECT_SIGNAL`, `ABORT_WITH_MESSAGE`).
- **Idempotent auto-retry**: For `"safe"` (read-only/idempotent) tools not in `_NON_CACHABLE_TOOLS`, `ToolExecutor` automatically executes `ROTATE_CREDENTIAL` (for MCP/OAuth backends), `RETRY_SAME` (0.5s backoff), or `BACKOFF_AND_RETRY` (capped to `0.1s`–`15.0s`), and attaches `_classification` metadata to failed results.
- **`edit_file` auto-heal**: Automatically runs `read_file` and retries `edit_file` when a patch fails due to the read-before-edit guard.

## Streaming / Sync vs. Async

- **`ToolExecutor.execute()` and `execute_batch_parallel()` are `async`**, enabling concurrent read-only tool batches without stalling the event loop.
- **`PermissionSystem.check_permission()` and `classify_tool_error()` are pure/synchronous** and safe to call anywhere.
- **`on_tool_approval` callbacks** may be either `async def` or synchronous `def` (`ToolExecutor` inspects `inspect.isawaitable(...)` automatically).

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **4 Permission Modes (`DEFAULT`, `AUTO`, `PLAN`, `BYPASS`)** | Supported | `PLAN` mode blocks all writes except the realpath-matched `plan_file_path`. |
| **Session-Scoped Network-Egress Approval Group** | Supported | One approval covers `web_search`, `image_search`, and `url_fetch` for the session. |
| **Headless No-TTY Auto-Deny Guard** | Supported | Prevents CI/server runs from hanging on `input()`. |
| **Bounded Parallel Read-Only Batching** | Supported | `asyncio.Semaphore(max_workers)` with duplicate `loop_key` splitting and exception isolation. |
| **Idempotent Tool Auto-Retry & Credential Rotation** | Supported | Scoped strictly to `"safe"` non-mutating tools via `classify_tool_error()`. |
| **Automatic Retry of Mutating / Destructive Tools** | Unsupported (blocked by design) | Non-idempotent tools (`bash`, `write_file`, `delete_file`, etc.) never auto-retry on transient errors to prevent duplicate side effects. |
| **Parallel Execution of Approval-Gated Tools** | Unsupported (serialized by design) | Any tool requiring uncached approval runs sequentially so prompts never overlap. |

## Usage Recipes

### Custom Approval Callback with Argument Sanitization

```python
from logicore import Agent
from logicore.agent.tool_executor import ApprovalDecision

async def policy_gate(session_id: str, tool_name: str, args: dict, risk_info: dict):
    # Block destructive operations outright
    if risk_info["risk"] == "critical":
        return ApprovalDecision.DENY
    # Approve network egress once per session
    if risk_info["group"] == "network_egress":
        return ApprovalDecision.ALLOW_SESSION
    # Allow write_file once while injecting a safe default encoding
    if tool_name == "write_file":
        return {"approved": True, "approve_all": False, "args": {**args}}
    return ApprovalDecision.ALLOW_ONCE

agent = (
    Agent(provider="openai", model="gpt-4o-mini")
    .configure_tools(tool_preset="copilot")
    .configure_permissions(
        workspace_root="./workspace",
        on_tool_approval=policy_gate,
        approval_timeout=20.0,
    )
)
```

### Resetting Cached Session Approvals

```python
# Clear all cached network_egress and ALLOW_SESSION grants for a session
agent.tool_executor.clear_session_approvals("session-123")
```

### Partitioning and Running a Custom Parallel Batch

```python
from logicore.agent.parallel_batcher import partition_call_batches, execute_batch_parallel

batches = partition_call_batches(tool_calls, tool_lookup=registry.get_tool)
for is_parallel, batch in batches:
    if is_parallel and len(batch) > 1:
        results = await execute_batch_parallel(batch, run_single_call, max_workers=4)
    else:
        for call in batch:
            await run_single_call(call)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Tool calls return `"Denied by user"` in CI, Docker, or background workers** | No `on_tool_approval` callback was set and `sys.stdin.isatty()` is `False` (headless guard). | Pass explicit `allow_tools={...}`, set `LOGICORE_ALLOW_TOOLS`, or register a programmatic `on_tool_approval` callback. |
| **Tool returns `needs_approval=True, timed_out=True`** | Human or UI did not respond within `approval_timeout` / `LOGICORE_APPROVAL_TIMEOUT`. | Increase `approval_timeout` or pre-approve safe automation tools via `allow_tools`. |
| **Read-only tool calls are still running one-by-one** | Either the tool needs uncached approval, has `is_concurrency_safe() == False`, or two calls have identical `loop_key`s. | Mark safe custom tools `is_concurrency_safe() -> True` and pre-approve if needed. |
| **Long-running `bash` server times out after 30s** | Foreground `bash` is capped by `default_tool_timeout` (`30s`). | Pass `background=True` to `bash` and monitor with `tail_process_output` / `get_process_output`, or raise `LOGICORE_TOOL_TIMEOUT`. |
