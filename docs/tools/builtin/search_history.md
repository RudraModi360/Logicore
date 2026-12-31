# `search_history` (`SearchHistoryTool`)

Search episodic memory, archived notes, verbatim transcript, and spilled outputs from earlier turns.

- **Source Module**: `logicore/tools/memory.py`
- **Schema Class**: `SearchHistoryParams`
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
| `query` | `str` | Yes | — | Keyword or regex query to search episodic memory, transcript, and spills. |
| `role` | `str` | No | `'all'` | Optional role filter: all, user, assistant, tool, system. |
| `max_results` | `int` | No | `10` | Maximum matches per section (1-30). *(constraints: `ge=1, le=30`)* |
| `include_current_turn` | `bool` | No | `False` | Include messages from the active turn. |

## How It Works

- Reads or updates the Context Engine's compaction-proof `WorkingState` (plan, milestones, notes) or `SessionStore` history.
- Listed in `SAFE_TOOLS` (session-internal, zero disk-destructive side effects).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("search_history", {"query": "example"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Validation error on arguments** | Passed arguments did not satisfy `SearchHistoryParams`. | Check required parameter names and types in the Arguments table above. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
