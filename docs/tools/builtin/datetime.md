# `datetime` (`DateTimeTool`)

Get current date/time or perform date operations. Use for: checking current time, formatting dates, scheduling information. Operations: 'now' (default) returns current date/time in multiple formats.

- **Source Module**: `logicore/tools/datetime.py`
- **Schema Class**: `DateTimeParams`
- **Category**: `smart`
- **Included in Presets**: `smart`, `chatbot`, `full`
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
| `operation` | `Literal['now', 'format', 'parse', 'diff']` | No | `'now'` | Operation to perform: 'now' (get current time), 'format' (format a date), 'parse' (parse date string), 'diff' (time difference) |
| `format_string` | `Optional[str]` | No | `None` | Format string for 'format' operation (e.g., '%Y-%m-%d %H:%M:%S') |
| `timezone` | `Optional[str]` | No | `None` | Timezone name (e.g., 'UTC', 'America/New_York'). Defaults to local. |

## How It Works

- Returns current date/time, timezone conversions, or date arithmetic using Python's standard `datetime`/`zoneinfo` utilities.
- Read-only and concurrency-safe (`PARALLEL_SAFE_READ_ONLY_TOOLS`).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("datetime", {"operation": 'now', "format_string": None})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Validation error on arguments** | Passed arguments did not satisfy `DateTimeParams`. | Check required parameter names and types in the Arguments table above. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
