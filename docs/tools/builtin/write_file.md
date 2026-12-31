# `write_file` (`WriteFileTool`)

Create NEW files or directories. Check if file exists first.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `WriteFileParams`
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
| `file_path` | `str` | Yes | — | Path for new file/directory. |
| `content` | `str` | Yes | — | File content (use empty string "" for directories) |
| `file_type` | `Literal['file', 'directory']` | No | `'file'` | Create file or directory |
| `overwrite` | `bool` | No | `False` | Overwrite existing file |
| `append` | `bool` | No | `False` | Append content to existing file (creates if missing) |

## How It Works

- Validates the target path against `workspace_root` via `validate_path()` and creates missing parent directories as needed.
- Sanitizes content via `_sanitize_content()` and writes the file atomically/safely, then updates `FileTracker`.
- Classified in `APPROVAL_REQUIRED_TOOLS` (`approval` risk) and `_SESSION_SCOPED_TOOLS` (never served from cache).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("write_file", {"file_path": "./example.txt", "content": "<content>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Approval denied in headless/CI mode** | `write_file` requires approval and no TTY is attached. | Add `'write_file'` to `allow_tools` or register an `on_tool_approval` callback. |
| **Large file generation hits model output token limit** | Single `write_file` call exceeded model max output tokens. | Use `write_file_chunked` for multi-section files. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
