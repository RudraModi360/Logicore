# Built-In Tools, Presets & Schema Budget (`ToolRegistry`)

Logicore V3 ships with a modular catalog of **46 built-in tools** organized into **7 `TOOL_PRESETS`**, **14 `TOOL_CATEGORIES`**, **3 security risk tiers**, and a **progressive schema budget gate (`ToolBudgetConfig`)**. Global registries initialize lazily via PEP 562 so `import logicore` triggers zero tool-constructor side effects.

> **Per-Tool Reference**: Looking for exact arguments, safety flags, internal mechanics, or troubleshooting for a specific tool? Browse all 46 individual tool specs in **[Built-In Tools Reference (`docs/tools/builtin/`)](./builtin/README.md)**.

## Installation

Core built-in tools ship with the base package. Optional document/web/MCP extras install additional tool dependencies:

```bash
pip install logicore
pip install "logicore[all]"
```

## Configuration Reference

### `ToolRegistry` Constructor (`logicore/tools/registry.py`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `preset` | `str \| None` | `None` | Named preset from `TOOL_PRESETS` (`lightweight`, `smart`, `copilot`, `chatbot`, `full`, `minimal`, `webdev`). |
| `enabled_tools` | `list[str] \| None` | `None` | Explicit list of built-in tool names to register (overrides `preset`). |
| `disabled_tools` | `list[str] \| None` | `None` | Tool names to exclude after resolving `preset` or `enabled_tools`. |

### `ToolBudgetConfig` Constructor (`logicore/tools/tool_budget.py`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `mode` | `str` | `"auto"` | `"off"` (passthrough), `"on"` (always defer deferrable tools), or `"auto"` (defer only when over budget). |
| `max_schema_tokens` | `int \| None` | `None` | Hard token ceiling for total tool schemas. When `None`/`0` in `"auto"` mode, falls back to `threshold_pct` of `context_length` (or `20,000` tokens if `context_length` is unknown). |
| `threshold_pct` | `float` | `25.0` | Percentage of `context_length` allowed for tool schemas before deferring external/MCP/plugin tools (`0.0`–`100.0`). |

### Environment Variables

| Variable | Default | Scope | Description |
| :--- | :--- | :--- | :--- |
| `LOGICORE_BASH_TIMEOUT` | `DEFAULT_BASH_TIMEOUT` | `logicore/tools/execution.py` | Default timeout (seconds) for foreground `bash` commands. |
| `LOGICORE_BASH_TIMEOUT_MAX` | `MAX_BASH_TIMEOUT` | `logicore/tools/execution.py` | Hard ceiling (seconds) for `bash` command timeouts. |
| `LOGICORE_BASH_MAX_OUTPUT_BYTES` | `MAX_BASH_OUTPUT_BYTES` | `logicore/tools/execution.py` | Maximum captured stdout/stderr bytes before truncation in `bash`. |

## Configuration Parameters

### All 7 Built-In `TOOL_PRESETS`

| Preset | Included Tools | Intended Use |
| :--- | :--- | :--- |
| **`minimal`** | `read_file`, `write_file`, `edit_file`, `list_files`, `bash` | Bare-bones local file and shell workflows. |
| **`chatbot`** | `web_search`, `datetime`, task tools (`task_*`), plan tools (`enter_plan_mode`, `submit_plan`, `view_plan`), `load_skill` | General QA without local filesystem writes or shell execution. |
| **`webdev`** | `read_file`, `write_file`, `edit_file`, `list_files`, `search_files`, `search_text`, `bash`, `list_processes`, `kill_process`, `get_process_output`, `web_search`, `url_fetch` | Web development with background dev-server process management. |
| **`lightweight`** | Filesystem (`read_file`, `write_file`, `write_file_chunked`, `edit_file`, `list_files`, `search_files`, `search_text`), `view_image`, `bash`, all 6 process tools, `web_search`, `git_command` | Fast coding/ops loop without cron, media, or document tools. |
| **`copilot`** | `CopilotAgent` default: full filesystem (incl. `delete_file`), `view_image`, `bash`, 3 process tools, `git_command`, `web_search`, `url_fetch`, 5 task tools, 5 working-memory tools, 3 plan tools, `load_skill` | Software engineering, code review, and repository edits. |
| **`smart`** | `SmartAgent` default: `bash`, `datetime`, `notes`, `think`, full filesystem, `view_image`, 3 process tools, `web_search`, `image_search`, 4 cron tools, `read_document`, `convert_document`, `git_command`, `media_search`, 5 task tools, 5 working-memory tools, 3 plan tools, `load_skill` | General-purpose autonomous assistant toolkit. |
| **`full`** | `"__all__"` — every registered built-in tool | Full capability suite. |

### All 14 `TOOL_CATEGORIES`

Pass category names directly to `agent.configure_tools(tools=["filesystem", "git"])` — `resolve_tools()` expands each category automatically:

| Category | Expanded Tool Names |
| :--- | :--- |
| `filesystem` | `read_file`, `write_file`, `write_file_chunked`, `edit_file`, `delete_file`, `list_files`, `search_files`, `search_text` |
| `memory` | `update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history` |
| `execution` | `bash` *(auto-detects inline Python code; no separate python tool)* |
| `process` | `list_processes`, `kill_process`, `get_process_info`, `get_process_output`, `tail_process_output`, `watch_process` |
| `web` | `web_search`, `image_search`, `url_fetch` |
| `git` | `git_command` |
| `document` | `read_document`, `convert_document` |
| `vision` | `view_image` |
| `media` | `media_search` |
| `cron` | `add_cron_job`, `list_cron_jobs`, `remove_cron_job`, `get_crons` |
| `smart` | `bash`, `datetime`, `notes`, `think` |
| `plan` | `enter_plan_mode`, `submit_plan`, `exit_plan_mode`, `update_plan_progress`, `view_plan` |
| `task` | `task_create`, `task_get`, `task_update`, `task_list`, `task_next` |
| `skill` | `load_skill` |

### Built-In Risk Classification Sets & `ALWAYS_ON_TOOLS`

| Set | Tools | Policy Effect |
| :--- | :--- | :--- |
| **`SAFE_TOOLS`** | `read_file`, `list_files`, `search_files`, `search_text`, `view_image`, `read_document`, `media_search`, `list_cron_jobs`, `get_crons`, all 5 `task_*` tools, all 5 working-memory tools (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`), `load_skill` | Classified `"safe"` — executes without approval prompts. |
| **`APPROVAL_REQUIRED_TOOLS`** | `write_file`, `write_file_chunked`, `edit_file`, `web_search`, `image_search`, `url_fetch`, `convert_document`, `add_cron_job`, `remove_cron_job` | Classified `"approval"` — prompts for approval unless pre-approved or session-cached (`web_*` / `url_fetch` share the `network_egress` group). |
| **`DANGEROUS_TOOLS`** | `delete_file`, `bash`, `git_command` | Classified `"critical"` — always requires approval unless in `allow_tools` / `auto_approve_all`; never session-cached. |
| **`ALWAYS_ON_TOOLS`** | `task_create`, `task_get`, `task_update`, `task_list`, `task_next`, `enter_plan_mode`, `submit_plan`, `exit_plan_mode`, `update_plan_progress`, `view_plan`, `load_skill` | Structural tools loaded when `include_always_on=True` in `load_structural_tools()`. |

## Streaming / Sync vs. Async

- **`ToolRegistry.execute_tool(tool_name, tool_args)` is synchronous**: it normalizes `None` or JSON-string arguments, validates them through `tool.args_schema(**tool_args)`, calls `tool.run(**validated_args)`, and wraps exceptions with `classify_tool_error()`.
- **Inside an async `Agent` turn**: `ToolExecutor` runs synchronous built-in tools on a dedicated daemon thread (`logicore-tool-<name>`) so streaming and concurrent `ParallelBatcher` tasks are never blocked.
- **Standalone helpers**: `execute_tool()`, `execute_tool_lightweight()`, and `execute_tool_smart()` use thread-safe lazy global registries (`registry`, `lightweight_registry`, `smart_registry`, `copilot_registry`).

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **Lazy Registry Initialization** | Supported | PEP-562 `__getattr__` delays tool instantiation until first access. |
| **Category Expansion (`resolve_tools`)** | Supported | Mix category names (`"filesystem"`) and individual tool names (`"git_command"`). |
| **Disabled Tool Filtering** | Supported | Filter by tool name, `builtin:<name>`, `mcp_server:<server>`, or `mcp:<server>:<name>`. |
| **Progressive Schema Budgeting (`ToolBudgetConfig`)** | Supported | Defers non-core tools (`is_deferrable_tool_name()`) while guaranteeing `CORE_TOOL_NAMES` are never deferred. |
| **Background Process Management** | Supported | `bash(background=True)` + `list_processes`, `get_process_output`, `tail_process_output`, `watch_process`, `kill_process`. |
| **Deferring Core Built-In Tools via `ToolBudgetConfig`** | Unsupported (by design) | Hard narrow-waist invariant: tools in `CORE_TOOL_NAMES` are never deferred. |
| **Separate Standalone Python Execution Tool** | Unsupported (consolidated) | Inline Python execution is handled automatically by `bash` (`_BashEngine._run_python_code`). |

## Usage Recipes

### Loading a Preset with Specific Exclusions

```python
from logicore import Agent

agent = (
    Agent(provider="openai", model="gpt-4o-mini")
    .configure_tools(
        tool_preset="copilot",
        disabled_tools={"delete_file", "web_search"},
    )
)
```

### Selecting Tools by Category Name

```python
from logicore import Agent

agent = (
    Agent(provider="ollama", model="qwen2.5:7b")
    .configure_tools(tools=["filesystem", "git", "vision"])
)
```

### Inspecting Schema Budgets Programmatically

```python
from logicore.tools.registry import ToolRegistry
from logicore.tools.tool_budget import ToolBudgetConfig, assemble_tool_defs

reg = ToolRegistry(preset="smart")
result = assemble_tool_defs(
    reg.schemas,
    context_length=32768,
    config=ToolBudgetConfig(mode="auto", threshold_pct=20.0),
)
print("Deferred activated:", result.activated, "Budget tokens:", result.budget_tokens)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Unknown tool returns `error_category="not_found"`, `retryable=False`** | Tool name is not in the active preset or was excluded by `disabled_tools`. | Inspect `agent.tool_executor.get_registered_tool_names()` or add the tool/category via `configure_tools(...)`. |
| **`edit_file` fails with "file must be read before editing"** | `validate_read_before_edit()` enforces reading a file before patching it. | Inside `ToolExecutor`, this auto-heals automatically; in direct `ToolRegistry.execute_tool()` calls, call `read_file` first. |
| **`git_command` rejects a command** | Command matched `BLOCKED_GIT_PATTERNS` or `_BLOCKED_GIT_FLAGS` (safety guard in `logicore/tools/git.py`). | Use safe non-destructive git subcommands or perform force/history rewrites manually outside the agent. |
| **`url_fetch` blocks a local URL** | SSRF guard (`_BLOCKED_IP_NETWORKS`, `_BLOCKED_URL_PATTERNS`, `_ALLOWED_SCHEMES`) blocks private/loopback IPs. | Only fetch public `http`/`https` endpoints or create an explicit local custom tool for internal services. |
