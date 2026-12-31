# `delete_file` (`DeleteFileTool`)

Remove files or directories. Use with caution.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `DeleteFileParams`
- **Category**: `filesystem`
- **Included in Presets**: `smart`, `copilot`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `DANGEROUS_TOOLS (critical)` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `True` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Never cached (`_NON_CACHABLE_TOOLS`) |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `file_path` | `str` | Yes | — | Path to file/directory to delete. |
| `recursive` | `bool` | No | `False` | Delete directories and their contents. |

## How It Works

- Validates the target path against `workspace_root` before removing the file.
- Marked `is_destructive() -> True`, listed in `DANGEROUS_TOOLS` (`critical` risk) and `_NON_CACHABLE_TOOLS` (never session-cached as approved unless explicit `ALLOW_SESSION` / `allow_tools` / `auto_approve_all`).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("delete_file", {"file_path": "./example.txt"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Always prompts for approval** | `delete_file` is in `DANGEROUS_TOOLS` and `_NON_CACHABLE_TOOLS`. | Approve per call or explicitly add `'delete_file'` to `allow_tools` in trusted environments. |
| **Blocked in Plan mode** | `PermissionMode.PLAN` denies all writes/deletes. | Exit plan mode before deleting files. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
