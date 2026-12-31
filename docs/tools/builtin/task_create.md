# `task_create` (`TaskCreateTool`)

MUST USE for any request with 3+ steps. Creates a task to track work. After creating tasks, call task_next to get AND auto-claim the next task. Use active_form for live UI status. Use blocked_by for dependencies.

- **Source Module**: `logicore/tasks/tools.py`
- **Schema Class**: `TaskCreateArgs`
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
| `subject` | `str` | No | — | Short title for the task (e.g., 'Implement login page') |
| `description` | `str` | No | `''` | Detailed description of what needs to be done |
| `active_form` | `Optional[str]` | No | `None` | Continuous verb form for UI display (e.g., 'Running tests', 'Building feature') |
| `blocked_by` | `Optional[List[str]]` | No | `None` | List of task IDs this task depends on (blocks until those complete) |

## How It Works

- Operates on the agent's session-scoped `TaskManager` to create, inspect, update, list, or pick the next actionable task.
- Listed in `SAFE_TOOLS` and `ALWAYS_ON_TOOLS` (internal bookkeeping; requires no user approval).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("task_create", {"subject": "<subject>", "description": ''})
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
