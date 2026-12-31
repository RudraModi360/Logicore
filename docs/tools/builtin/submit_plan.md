# `submit_plan` (`SubmitPlanTool`)

Create a multi-step plan and submit for user approval. Use after enter_plan_mode to define the execution steps. User must approve before execution proceeds.

- **Source Module**: `logicore/tools/plan.py`
- **Schema Class**: `SubmitPlanParams`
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
| `title` | `str` | Yes | — | Brief plan title describing the goal |
| `steps` | `List[str]` | Yes | — | List of step descriptions in execution order |
| `description` | `Optional[str]` | No | `None` | Detailed plan description |
| `reason` | `Optional[str]` | No | `None` | Why this plan was created |

## How It Works

- Coordinates with the active planner (`get_planner()`) and `PermissionSystem` (`PermissionMode.PLAN`) to enter, submit, track, view, or exit structured plan mode.
- Listed in `ALWAYS_ON_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("submit_plan", {"title": "<title>", "steps": ["item"]})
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
