# `bash` (`BashTool`)

Execute shell commands. Auto-detects OS and translates commands between Unix/PowerShell syntax. Python code is auto-detected and handled via temp files. Default timeout is 30s (hard cap 300s). Dangerous commands are blocked for safety.

- **Source Module**: `logicore/tools/bash.py`
- **Schema Class**: `BashParams`
- **Category**: `execution`, `smart`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`, `minimal`, `webdev`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `DANGEROUS_TOOLS (critical)` |
| **`is_read_only()`** | `Dynamic (evaluated per call from args)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `self.is_read_only(args)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Never cached (`_NON_CACHABLE_TOOLS`) |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `command` | `str` | Yes | — | The command to execute. Python code is auto-detected. |
| `cwd` | `Optional[str]` | No | `None` | Working directory for command execution. |
| `timeout` | `Optional[int]` | No | `None` | Timeout in seconds (default 30, hard cap 300). |

## How It Works

- Executes shell commands via `_BashEngine` with command validation (`validate_command()`), auto-detecting inline Python code (`_run_python_code`) when appropriate.
- Propagates subprocess-scoped `LOGICORE_ALLOW_TOOLS` and `LOGICORE_APPROVAL_TIMEOUT` via `child_process_env()` without mutating process-global `os.environ`.
- Supports `background=True` via `BackgroundProcessManager` for long-running servers/watchers.
- Enforces `LOGICORE_BASH_TIMEOUT` (default `30s`), `LOGICORE_BASH_TIMEOUT_MAX` (`300s`), and `LOGICORE_BASH_MAX_OUTPUT_BYTES` (`1 MiB`). `ToolExecutor` adds a `+5s` grace buffer so internal process-tree cleanup finishes cleanly.
- Listed in `DANGEROUS_TOOLS` (`critical` risk) and `_NON_CACHABLE_TOOLS`. Read-only shell commands may still be classified for parallel batching by `is_read_only_bash()` when pre-approved.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("bash", {"command": "echo hello"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Command times out after 30s** | Foreground command exceeded `LOGICORE_BASH_TIMEOUT`. | Pass `background=True` for servers/watchers, or raise `LOGICORE_BASH_TIMEOUT` / pass a higher `timeout` (up to `300s`). |
| **Output truncated** | Stdout/stderr exceeded `LOGICORE_BASH_MAX_OUTPUT_BYTES`. | Pipe output through `head`/`tail`/`grep` or raise `LOGICORE_BASH_MAX_OUTPUT_BYTES`. |
| **Approval denied in headless mode** | `bash` is in `DANGEROUS_TOOLS`. | Pass `'bash'` in `allow_tools` only for trusted sandboxes or register an `on_tool_approval` callback. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
