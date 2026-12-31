# `read_history` (`ReadHistoryTool`)

Read verbatim transcript turns from session history with pagination and optional query focusing.

- **Source Module**: `logicore/tools/memory.py`
- **Schema Class**: `ReadHistoryParams`
- **Category**: `memory`
- **Included in Presets**: `smart`, `copilot`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `True` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `True` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `start_turn` | `Any` | No | `1` | Starting transcript turn sequence number (e.g. 1 or 'T1'). |
| `limit` | `int` | No | `6` | Maximum turns to read (1-20). *(constraints: `ge=1, le=20`)* |
| `offset_chars` | `int` | No | `0` | Character offset for paging oversized single turns. *(constraints: `ge=0`)* |
| `query` | `str` | No | `''` | Optional query to extract focused passages from an oversized turn. |

## How It Works

- Reads or updates the Context Engine's compaction-proof `WorkingState` (plan, milestones, notes) or `SessionStore` history.
- Listed in `SAFE_TOOLS` (session-internal, zero disk-destructive side effects).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("read_history", {"start_turn": 1, "limit": 6})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Validation error on arguments** | Passed arguments did not satisfy `ReadHistoryParams`. | Check required parameter names and types in the Arguments table above. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
