# `task_update` (`TaskUpdateTool`)

ALWAYS USE when finishing work. Update task status to 'completed' when done, 'in_progress' when starting, or 'failed' if blocked. Setting status to 'completed' will cascade-unblock dependent tasks.

- **Source Module**: `logicore/tasks/tools.py`
- **Schema Class**: `TaskUpdateArgs`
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
| `task_id` | `str` | No | — | ID of the task to update |
| `status` | `Optional[str]` | No | `None` | New status: 'pending', 'in_progress', 'completed', 'failed' |
| `active_form` | `Optional[str]` | No | `None` | Update the active form display text |
| `subject` | `Optional[str]` | No | `None` | Update the task subject/title |
| `description` | `Optional[str]` | No | `None` | Update the task description |

## How It Works

- Operates on the agent's session-scoped `TaskManager` to create, inspect, update, list, or pick the next actionable task.
- Listed in `SAFE_TOOLS` and `ALWAYS_ON_TOOLS` (internal bookkeeping; requires no user approval).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("task_update", {"task_id": "<task_id>", "status": None})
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
