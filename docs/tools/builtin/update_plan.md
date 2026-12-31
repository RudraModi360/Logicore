# `update_plan` (`UpdatePlanTool`)

Store or update a compaction-proof working plan checklist and optionally update a milestone status.

- **Source Module**: `logicore/tools/memory.py`
- **Schema Class**: `UpdatePlanParams`
- **Category**: `memory`
- **Included in Presets**: `smart`, `copilot`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `plan` | `Optional[str]` | No | `None` | Concise markdown checklist representing the working plan. |
| `mark_id` | `Optional[str]` | No | `None` | Optional milestone ID to update alongside or instead of plan. |
| `mark_status` | `Optional[str]` | No | `None` | New milestone status: pending, in_progress, completed, failed, blocked. |
| `evidence` | `Optional[str]` | No | `None` | Short verified evidence for the milestone update. |

## How It Works

- Reads or updates the Context Engine's compaction-proof `WorkingState` (plan, milestones, notes) or `SessionStore` history.
- Listed in `SAFE_TOOLS` (session-internal, zero disk-destructive side effects).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("update_plan", {"plan": None, "mark_id": None})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Validation error on arguments** | Passed arguments did not satisfy `UpdatePlanParams`. | Check required parameter names and types in the Arguments table above. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
