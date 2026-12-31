# `get_process_output` (`GetProcessOutputTool`)

View output (stdout/stderr) from a background process. Use this to see what a background server or command has printed. By default shows the last 50 lines of combined output.

- **Source Module**: `logicore/tools/execution.py`
- **Schema Class**: `GetProcessOutputParams`
- **Category**: `process`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`, `webdev`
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
| `process_id` | `str` | Yes | — | The background process ID to get output from |
| `stream` | `str` | No | `'both'` | Which output stream to view: "stdout", "stderr", or "both" (default: "both") |
| `last_n_lines` | `int` | No | `50` | Number of recent lines to return (0 = all lines). Default: 50 |

## How It Works

- Interacts with `BackgroundProcessManager` to inspect, stream, tail, watch, or terminate background processes started via `bash(background=True)`.
- Read-only inspection tools (`list_processes`, `get_process_info`, `get_process_output`, `tail_process_output`) are concurrency-safe.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("get_process_output", {"process_id": "<process_id>"})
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
