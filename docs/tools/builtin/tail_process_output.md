# `tail_process_output` (`TailProcessOutputTool`)

View the last N lines of a background process output (like Unix tail). Quick way to see recent activity of a background process.

- **Source Module**: `logicore/tools/execution.py`
- **Schema Class**: `TailProcessOutputParams`
- **Category**: `process`
- **Included in Presets**: `lightweight`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `Heuristic / BaseTool hooks` |
| **`is_read_only()`** | `True` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `True` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `process_id` | `str` | Yes | — | The background process ID to tail output from |
| `lines` | `int` | No | `20` | Number of recent lines to show (default: 20) |

## How It Works

- Interacts with `BackgroundProcessManager` to inspect, stream, tail, watch, or terminate background processes started via `bash(background=True)`.
- Read-only inspection tools (`list_processes`, `get_process_info`, `get_process_output`, `tail_process_output`) are concurrency-safe.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("tail_process_output", {"process_id": "<process_id>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Process ID not found** | Process already exited/cleaned up or was not started with `bash(background=True)`. | Call `list_processes` to see active background process IDs. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
