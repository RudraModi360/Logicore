# `save_note` (`SaveNoteTool`)

Save a compact key/value fact in durable working memory that survives context compaction.

- **Source Module**: `logicore/tools/memory.py`
- **Schema Class**: `SaveNoteParams`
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
| `key` | `str` | Yes | — | Short note identifier (max 40 chars). |
| `content` | `str` | Yes | — | Durable fact/ID/number to preserve across compaction. Empty string deletes the note. |

## How It Works

- Reads or updates the Context Engine's compaction-proof `WorkingState` (plan, milestones, notes) or `SessionStore` history.
- Listed in `SAFE_TOOLS` (session-internal, zero disk-destructive side effects).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("save_note", {"key": "<key>", "content": "<content>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Validation error on arguments** | Passed arguments did not satisfy `SaveNoteParams`. | Check required parameter names and types in the Arguments table above. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
