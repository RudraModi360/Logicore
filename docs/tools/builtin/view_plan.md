# `view_plan` (`ViewPlanTool`)

View the current plan's status, steps, and progress. Use to check execution progress and remaining steps.

- **Source Module**: `logicore/tools/plan.py`
- **Schema Class**: `ViewPlanParams`
- **Category**: `plan`
- **Included in Presets**: `smart`, `copilot`, `chatbot`, `full`
- **Always-On Structural Tool**: `Yes`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `Heuristic / BaseTool hooks` |
| **`is_read_only()`** | `Dynamic (evaluated per call from args)` |
| **`is_destructive()`** | `Dynamic (evaluated per call from args)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `plan_id` | `Optional[str]` | No | `None` | Plan ID to view (current plan if not specified) |

## How It Works

- Coordinates with the active planner (`get_planner()`) and `PermissionSystem` (`PermissionMode.PLAN`) to enter, submit, track, view, or exit structured plan mode.
- Listed in `ALWAYS_ON_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("view_plan", {"plan_id": None})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Writes blocked while in plan mode** | `PermissionMode.PLAN` denies non-plan file writes. | Call `exit_plan_mode` after the plan is approved. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
