# `kill_process` (`KillProcessTool`)

Kill a background process by its ID. Use list_processes to get the process IDs first.

- **Source Module**: `logicore/tools/execution.py`
- **Schema Class**: `KillProcessParams`
- **Category**: `process`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`, `webdev`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `Heuristic / BaseTool hooks` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `process_id` | `str` | Yes | — | The background process ID to kill (e.g., "bg_1_1234567890") |

## How It Works

- Interacts with `BackgroundProcessManager` to inspect, stream, tail, watch, or terminate background processes started via `bash(background=True)`.
- Read-only inspection tools (`list_processes`, `get_process_info`, `get_process_output`, `tail_process_output`) are concurrency-safe.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("kill_process", {"process_id": "<process_id>"})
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
