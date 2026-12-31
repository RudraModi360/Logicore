# Telemetry, Pricing, Tasks, Planning & Cron

This guide covers Logicore V3's runtime observability (`logicore.telemetry`) and structured workflow subsystems: file-per-task DAG tracking (`logicore.tasks`), plan-before-execute mode (`logicore.tools.plan`), and agent-managed cron scheduling (`logicore.tools.cron`).

---

## Installation

All telemetry, pricing, task, planning, and cron modules ship inside core `logicore`.

```bash
pip install logicore
```

Optional: `requests` is used only when `logicore.telemetry.pricing` queries live OpenRouter or OpenAI-compatible `/models` pricing endpoints (if unavailable or offline, pricing gracefully falls back to the built-in official-docs snapshot or `"unknown"`).

```bash
pip install requests
```

---

## Configuration Reference

### 1. Telemetry & Canonical Usage (`logicore.telemetry`)

| Symbol | Module | Signature & Defaults | Purpose |
|---|---|---|---|
| `TelemetryTracker` | `logicore.telemetry.tracker` | `TelemetryTracker(enabled: bool = True)` | Per-session & aggregate token, latency, error, and cache analytics |
| `TokenBreakdown` | `logicore.telemetry.tracker` | `TokenBreakdown(system_instructions=0, tool_definitions=0, file_content=0, messages=0, tool_results=0, other=0)` | Prompt composition breakdown; `.total` and `.to_dict(context_window=None)` (adds percentages) |
| `SessionMetrics` | `logicore.telemetry.tracker` | Dataclass per `session_id` | Tracks tokens, requests, tool calls, errors (`error_rate`), latency (`avg`, `median`, `p95` ms), `context_used_percent`, and cache hit/savings metrics |
| `CanonicalUsage` | `logicore.telemetry.canonical` | Frozen dataclass: `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `request_count=1` | Normalized 5-bucket usage contract with derived `prompt_tokens` and `total_tokens` properties |
| `normalize_usage` | `logicore.telemetry.canonical` | `normalize_usage(response_usage, *, provider=None, api_mode=None) -> CanonicalUsage` | Normalizes Anthropic Messages, OpenAI/Codex Responses, and OpenAI Chat Completions shapes |

### 2. Multi-Tier `Decimal` Pricing (`logicore.telemetry.pricing`)

| Symbol | Signature | Behavior |
|---|---|---|
| `resolve_billing_route` | `(model_name, provider=None, base_url=None) -> BillingRoute` | Infers `provider`, `model`, and `billing_mode` (`subscription_included`, `official_models_api`, `official_docs_snapshot`, `unknown`). |
| `get_pricing_entry` | `(model_name, provider=None, base_url=None, api_key=None) -> Optional[PricingEntry]` | Resolves pricing in strict tier order (see below). |
| `estimate_usage_cost` | `(model_name, usage, *, provider=None, base_url=None, api_key=None) -> CostResult` | Computes `Decimal` USD cost across input, output, cache-read, cache-write, and per-request buckets. Returns `status` in `{"actual", "estimated", "included", "unknown"}`. |
| `has_known_pricing` | `(model_name, provider=None, base_url=None) -> bool` | Returns `True` if a pricing route or snapshot exists for the model. |

### 3. File-Per-Task DAG System (`logicore.tasks`)

| Symbol | Module | Signature & Defaults | Purpose |
|---|---|---|---|
| `Task` / `TaskStatus` | `logicore.tasks.models` | `TaskStatus`: `PENDING`, `IN_PROGRESS`, `COMPLETED`, `FAILED` | Sequential string-ID task model with `blocks`, `blocked_by`, `owner`, `active_form`, `metadata`, `is_available`, `is_blocked` |
| `TaskStore` | `logicore.tasks.store` | `TaskStore(base_dir, task_list_id="default", use_file_locks=False)` | File-per-task JSON storage (`{base_dir}/{task_list_id}/{id}.json`) with monotonic `.highwatermark` |
| `NoOpLock` / `ThreadLock` / `FileLock` | `logicore.tasks.store` | Subclasses of `TaskLock` | Concurrency locks: `ThreadLock` by default; `FileLock` (atomic `.lock` with 60s stale cleanup & exponential backoff) when `use_file_locks=True` |
| `TaskManager` | `logicore.tasks.manager` | `TaskManager(store: TaskStore)` | High-level DAG orchestration: subject dedup, blocker validation, `claim_task()`, `complete_task()` cascade unblocking, `fail_task()`, `get_next_task()` |
| `ActivityTracker` | `logicore.tasks.activity` | `ActivityTracker(max_activities: int = 20)` | Rolling window of tool activities with collapsed search/read `ActivitySummary` |
| `SessionProgressWriter` | `logicore.tasks.session_progress` | `SessionProgressWriter(workspace_root, session_id="default", auto_write=True, session_name=None, session_tags=None)` | Generates human-readable `plan.md` (ASCII progress bar + dependency graph) and `progress.md` (live activity feed + tool usage bars) |

### 4. Built-in Task, Plan & Cron Tools

Each tool has a dedicated parameter-by-parameter specification under `docs/tools/builtin/`:

| Subsystem | Tools | Permission Tier | Tool Specs |
|---|---|---|---|
| **Tasks** (5) | `task_create`, `task_get`, `task_update`, `task_list`, `task_next` | `SAFE_TOOLS` + `ALWAYS_ON_TOOLS` | [task_create](../tools/builtin/task_create.md), [task_get](../tools/builtin/task_get.md), [task_update](../tools/builtin/task_update.md), [task_list](../tools/builtin/task_list.md), [task_next](../tools/builtin/task_next.md) |
| **Plan Mode** (5) | `enter_plan_mode`, `submit_plan`, `exit_plan_mode`, `update_plan_progress`, `view_plan` | `ALWAYS_ON_TOOLS` (backed by `PermissionMode.PLAN`) | [enter_plan_mode](../tools/builtin/enter_plan_mode.md), [submit_plan](../tools/builtin/submit_plan.md), [exit_plan_mode](../tools/builtin/exit_plan_mode.md), [update_plan_progress](../tools/builtin/update_plan_progress.md), [view_plan](../tools/builtin/view_plan.md) |
| **Cron** (4) | `add_cron_job`, `remove_cron_job`, `list_cron_jobs`, `get_crons` | `add`/`remove`: `APPROVAL_REQUIRED_TOOLS`; `list`/`get`: `SAFE_TOOLS` | [add_cron_job](../tools/builtin/add_cron_job.md), [remove_cron_job](../tools/builtin/remove_cron_job.md), [list_cron_jobs](../tools/builtin/list_cron_jobs.md), [get_crons](../tools/builtin/get_crons.md) |

### Environment Variables

These modules do not require dedicated environment variables. Task and session progress directories inherit from `logicore.config` (`settings.paths.tasks_dir` and `settings.paths.sessions_dir`).

---

## Configuration Parameters

### Multi-Tier Pricing Resolution Order

`get_pricing_entry()` resolves model costs in five strict tiers using `Decimal` arithmetic:

1. **Subscription-included routes** (e.g., `openai-codex`) → `status="included"`, `$0`, `label="included"`.
2. **OpenRouter live models API** → cached for 1 hour (negative cache 5 minutes; 5 MiB response size cap).
3. **Custom OpenAI-compatible endpoint `/models` API** → queried when `base_url` is HTTP(S) and exposes per-token `pricing` fields (1-hour cache, 5 MiB cap).
4. **Official docs snapshot** (`_OFFICIAL_DOCS_PRICING`) → built-in per-million rates for Anthropic (`claude-opus-4-8`, `claude-sonnet-4-8`, `claude-4-5`, `claude-3-5`, `claude-3`), OpenAI (`gpt-4o`, `gpt-4.1`, `o3`, `o4-mini`), Google (`gemini-2.5-pro`, `gemini-2.5-flash`, `gemini-2.0-flash`), and DeepSeek (`deepseek-chat`, `deepseek-reasoner`).
5. **Unknown / local models** (e.g., Ollama / `localhost`) → `amount_usd=None`, `status="unknown"`, `label="n/a"` (all token counts and latency metrics are still tracked).

### `CanonicalUsage` Token Separation Invariant

- `input_tokens` = **pure prompt tokens excluding cache** (for OpenAI Chat Completions and Codex Responses where the API includes cache in `prompt_tokens`/`input_tokens`, `normalize_usage()` subtracts `cache_read_tokens + cache_write_tokens` clamped at `0`).
- `prompt_tokens` (property) = `input_tokens + cache_read_tokens + cache_write_tokens`.
- `total_tokens` (property) = `prompt_tokens + output_tokens`.

### `TaskManager` Lifecycle Rules

- **Subject deduplication**: `create_task()` checks existing active (`PENDING`/`IN_PROGRESS`) tasks for a matching subject to avoid duplicate entries.
- **Auto-start on owner**: Passing `owner="agent-1"` to `create_task()` immediately sets `status=TaskStatus.IN_PROGRESS`.
- **Cascade unblocking**: `complete_task(task_id)` removes `task_id` from every dependent task's `blocked_by` list so newly unblocked tasks become `is_available == True`.
- **Fresh disk reads**: `get_next_task(agent_id=None)` re-reads from disk so multi-agent setups see newly unblocked tasks immediately.
- **ID monotonicity**: `TaskStore` persists `.highwatermark` so deleted task IDs are never reused, even after `store.reset()`.

---

## Sync vs. Async Execution

| Subsystem | Native Mode | Notes |
|---|---|---|
| `TelemetryTracker` & `estimate_usage_cost` | **Synchronous** | Thread-safe in-memory aggregation; network pricing fetches run via `asyncio.to_thread` when invoked from async agent paths. |
| `TaskManager`, `TaskStore`, `ActivityTracker`, `SessionProgressWriter` | **Synchronous** | Fast local JSON/Markdown I/O protected by `ThreadLock` (in-process) or `FileLock` (multi-process). |
| Built-in Task, Plan & Cron tools | **Async tool wrappers** | Invoked by `ToolExecutor` inside async agent turns (and transparently via `chat_sync()` / `stream_sync()`). |

---

## Capabilities

| Capability | Status | Details |
|---|---|---|
| 5-bucket `CanonicalUsage` normalization across providers | **Supported** | Separates pure input, output, cache read, cache write, and reasoning tokens. |
| Exact `Decimal` cost estimation + 5-tier fallback | **Supported** | Handles differential cache-read/write pricing and marks local models `"unknown"` cleanly. |
| Per-session latency percentiles (`avg`, `median`, `p95`) | **Supported** | Exposed via `TelemetryTracker.get_session_summary()` and `agent.telemetry`. |
| File-per-task DAG with cascade unblocking & high-water-mark IDs | **Supported** | Zero disk writes until first task is created; atomic `.lock` optional for multi-agent setups. |
| Auto-generated `plan.md` & `progress.md` session reports | **Supported** | Via `SessionProgressWriter` with progress bars and collapsed tool statistics. |
| Plan-before-execute mode (`configure_planning`) | **Supported** | Mounts 5 plan tools and coordinates with `PermissionMode.PLAN`. |
| Agent-managed cron jobs (`add_cron_job`, etc.) | **Supported** | Mutating cron tools are gated under `APPROVAL_REQUIRED_TOOLS`. |
| OpenTelemetry (OTLP) / Prometheus push exporter | **Unsupported** | `TelemetryTracker` is an in-process collector; export `get_session_summary()` / `get_total_summary()` dicts to your own OTLP/Prometheus sink. |
| Distributed / SQL-backed `TaskStore` | **Unsupported** | `TaskStore` writes JSON files to a local filesystem directory; use `FileLock` for multi-process coordination on the same host. |
| Live billing API reconciliation (actual invoice sync) | **Unsupported** | Cost results report `"estimated"`, `"included"`, or `"unknown"` based on token counts and pricing snapshots/APIs. |

---

## Usage Recipes

### 1. Enabling Full Telemetry & Reading Canonical Usage

```python
from logicore import Agent

agent = (
    Agent(provider="gemini", model="gemini-2.5-flash")
    .configure_telemetry(telemetry=True, debug=False)
)

await agent.chat("Explain Raft leader election in 3 bullets.", session_id="raft")

print("Canonical usage:", agent.usage)
print("Session analytics:", agent.telemetry)
```

### 2. Standalone `CanonicalUsage` Normalization & Cost Estimation

```python
from logicore.telemetry.canonical import normalize_usage
from logicore.telemetry.pricing import estimate_usage_cost

raw_usage = {
    "prompt_tokens": 12000,
    "completion_tokens": 800,
    "prompt_tokens_details": {"cached_tokens": 9000},
}
usage = normalize_usage(raw_usage, provider="openai")
cost = estimate_usage_cost("gpt-4o", usage, provider="openai")

print(usage.to_dict())        # input_tokens=3000, cache_read_tokens=9000, output_tokens=800
print(cost.label, cost.status, cost.amount_usd)  # ~$0.0268 estimated ...
```

### 3. Multi-Step DAG Workflow with `TaskStore` & `TaskManager`

```python
from logicore.tasks.store import TaskStore
from logicore.tasks.manager import TaskManager

store = TaskStore(base_dir="./.logicore_tasks", task_list_id="release-v3", use_file_locks=True)
tm = TaskManager(store)

t1 = tm.create_task("Run unit test suite", active_form="Running unit tests")
t2 = tm.create_task("Build release wheel", blocked_by=[t1.id])

# t2 is blocked until t1 completes
next_task = tm.get_next_task()  # returns t1
tm.claim_task(next_task.id, agent_id="worker-1")
tm.complete_task(next_task.id)  # cascades unblock to t2

print("Now unblocked:", tm.get_next_task())  # returns t2
print("Summary:", tm.get_task_summary())
```

### 4. Plan Mode & Cron Tools on an Agent

```python
from logicore import Agent

agent = (
    Agent(provider="openai", model="gpt-4o")
    .configure_tools(tool_preset="smart")
    .configure_planning(plan_mode=True, load_plan_tools=True)
)

print("In plan mode:", agent.is_in_plan_mode)
tm = agent.get_task_manager(session_id="default")
```

---

## Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| `agent.telemetry` returns minimal data | `telemetry=False` (default) disables `TelemetryTracker` percentile collection while keeping canonical `agent.usage` counters active. | Call `.configure_telemetry(telemetry=True)` before running turns. |
| `cost.status == "unknown"` and `cost.amount_usd is None` | Local/Ollama model or custom model ID not in `_OFFICIAL_DOCS_PRICING` and endpoint `/models` returned no `pricing` object. | Expected for local models (zero-cost / unbilled). All token counts and latency metrics remain fully tracked. |
| `FileLock.acquire()` returns `False` in multi-process runs | Another process holds `.lock` longer than 30 retries, or a crashed process left a lock under 60s old. | Wait for the active writer to finish or remove stale `.lock` files older than 60s (cleaned automatically by `FileLock`). |
| `create_task()` returns an existing task instead of creating a new one | `TaskManager.create_task()` deduplicates matching subjects among active (`PENDING`/`IN_PROGRESS`) tasks. | Use distinct subjects for separate work items, or complete/delete the existing task first. |
| `add_cron_job` / `remove_cron_job` blocked in headless mode | Both mutating cron tools are in `APPROVAL_REQUIRED_TOOLS`. | Provide an `on_tool_approval` callback or run with an explicit permission mode that authorizes cron mutations (see [Permissions & Parallelism](../tools/permissions-and-parallelism.md)). |
