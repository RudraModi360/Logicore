# `notes` (`NotesTool`)

Create, search, and manage personal notes. Use for: remembering information, quick storage, temporary data. Notes persist across sessions.

- **Source Module**: `logicore/tools/notes.py`
- **Schema Class**: `NotesParams`
- **Category**: `smart`
- **Included in Presets**: `smart`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `Heuristic / BaseTool hooks` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `action` | `Literal['add', 'list', 'search', 'delete', 'get']` | Yes | — | Action to perform: 'add' (create note), 'list' (show all), 'search' (find notes), 'delete' (remove note), 'get' (get specific note) |
| `title` | `Optional[str]` | No | `None` | Title for the note (required for 'add') |
| `content` | `Optional[str]` | No | `None` | Content of the note (required for 'add') |
| `query` | `Optional[str]` | No | `None` | Search query (required for 'search') |
| `note_id` | `Optional[int]` | No | `None` | Note ID (required for 'get' and 'delete') |
| `tags` | `Optional[List[str]]` | No | `None` | Tags to categorize the note |

## How It Works

- Reads, appends, or manages lightweight session/local scratchpad notes (`_load_notes`, `_save_notes`).
- Included in the `smart` preset and `smart` category.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("notes", {"action": ["item"]})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Validation error on arguments** | Passed arguments did not satisfy `NotesParams`. | Check required parameter names and types in the Arguments table above. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
