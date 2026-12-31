# `task_get` (`TaskGetTool`)

Get details of a task by ID. Use claim=true to take ownership. Note: task_next already auto-claims tasks, so you usually don't need to call task_get with claim=true after task_next. Use task_get with claim=true only when you want to claim a specific task by ID.

- **Source Module**: `logicore/tasks/tools.py`
- **Schema Class**: `TaskGetArgs`
- **Category**: `task`
- **Included in Presets**: `smart`, `copilot`, `chatbot`, `full`
- **Always-On Structural Tool**: `Yes`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `Dynamic (evaluated per call from args)` |
| **`is_destructive()`** | `Dynamic (evaluated per call from args)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `task_id` | `str` | No | — | ID of the task to get |
| `claim` | `bool` | No | `False` | Set to True to claim this task (assign ownership to yourself) |

## How It Works

- Operates on the agent's session-scoped `TaskManager` to create, inspect, update, list, or pick the next actionable task.
- Listed in `SAFE_TOOLS` and `ALWAYS_ON_TOOLS` (internal bookkeeping; requires no user approval).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("task_get", {"task_id": "<task_id>", "claim": False})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Task ID not found** | Invalid or previously deleted task ID. | Call `task_list` first to inspect active task IDs. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
