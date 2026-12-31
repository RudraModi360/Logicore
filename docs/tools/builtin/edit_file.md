# `edit_file` (`EditFileTool`)

Modify EXISTING files with intelligent reasoning and logical explanations. Supports exact text match or line-based replacement with enhanced context awareness.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `EditFileParams`
- **Category**: `filesystem`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`, `minimal`, `webdev`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `APPROVAL_REQUIRED_TOOLS (approval)` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Bypasses global `ResultCache` (`_SESSION_SCOPED_TOOLS`) |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `file_path` | `str` | Yes | — | Path to file to edit. |
| `old_text` | `Optional[str]` | No | `None` | Exact text to replace. Required if start_line/end_line not provided. |
| `new_text` | `str` | Yes | — | Replacement text. |
| `replace_all` | `bool` | No | `False` | Replace all occurrences (only for text matching). |
| `start_line` | `Optional[int]` | No | `None` | Start line for replacement (1-indexed). |
| `end_line` | `Optional[int]` | No | `None` | End line for replacement (1-indexed). |

## How It Works

- Enforces `validate_read_before_edit()` so a file must be read before patching (inside `ToolExecutor`, missing reads auto-heal by calling `read_file` and retrying once).
- Applies exact match replacement with a relaxed whitespace/indentation fallback (`_find_relaxed`) and validates change logic (`_validate_change_logic`).
- Classified in `APPROVAL_REQUIRED_TOOLS` and `_SESSION_SCOPED_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("edit_file", {"file_path": "./example.txt", "new_text": "<new_text>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Error: file must be read before editing** | `read_file` was not called first (direct `ToolRegistry` call). | Call `read_file` on the target path before calling `edit_file`. |
| **Target text not found** | Exact snippet does not match current file contents. | Re-read the file with `read_file` and include a few surrounding context lines. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
