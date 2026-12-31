# `list_files` (`ListFilesTool`)

Browse directory contents and file structure. Supports tree view.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `ListFilesParams`
- **Category**: `filesystem`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`, `minimal`, `webdev`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `True` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `True` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Bypasses global `ResultCache` (`_SESSION_SCOPED_TOOLS`) |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `directory` | `str` | No | `'.'` | Directory path to list. |
| `pattern` | `str` | No | `'*'` | File pattern filter. |
| `recursive` | `bool` | No | `False` | List subdirectories recursively. |
| `show_hidden` | `bool` | No | `False` | Include hidden files (starting with .). |
| `tree` | `bool` | No | `False` | Return output as a visual tree structure (like unix tree command). |
| `ignore_patterns` | `List[str]` | No | `['__pycache__', '.git', 'node_modules', '*.pyc', 'venv', '.env']` | List of patterns to ignore. |

## How It Works

- Lists files and directories within `workspace_root` with optional recursion, depth, and pattern filtering.
- Read-only, concurrency-safe (`ParallelBatcher`), listed in `SAFE_TOOLS`, and `_SESSION_SCOPED_TOOLS` (always reflects live disk state).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("list_files", {"directory": '.', "pattern": '*'})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Directory not found or outside sandbox** | Path escapes `workspace_root` or does not exist. | Pass a relative path inside `workspace_root` (e.g., `'.'`). |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
