# `read_file` (`ReadFileTool`)

Read file contents with optional line range. REQUIRED before edit_file.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `ReadFileParams`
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
| `file_path` | `str` | Yes | — | Path to file. |
| `start_line` | `Optional[int]` | No | `None` | Starting line number (1-indexed, optional) *(constraints: `ge=1`)* |
| `end_line` | `Optional[int]` | No | `None` | Ending line number (1-indexed, optional) *(constraints: `ge=1`)* |
| `offset` | `Optional[int]` | No | `None` | Alias for start_line (1-indexed, optional) *(constraints: `ge=1`)* |
| `limit` | `Optional[int]` | No | `None` | Optional maximum number of lines to return *(constraints: `ge=1, le=5000`)* |
| `start_char` | `int` | No | `0` | Optional character offset within long lines *(constraints: `ge=0`)* |

## How It Works

- Validates the path against the active `workspace_root` sandbox via `validate_path()`.
- Records the file's read state in the read-before-edit tracker and `FileTracker` (`size_mtime` version) so `edit_file` can safely patch it and `FreshnessStrategy` can detect later disk edits.
- Supports optional line-range slicing and character capping via `ToolContext.cap`; bypasses the cross-session global `ResultCache` (`_SESSION_SCOPED_TOOLS`) so stale disk contents are never served.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("read_file", {"file_path": "./example.txt"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Path rejected / outside workspace** | Requested path escapes `workspace_root`. | Pass a path inside the configured `workspace_root` or update `agent.configure_permissions(workspace_root=...)`. |
| **Output truncated** | File exceeded per-call character cap. | Re-read with explicit start/end line parameters to inspect specific sections. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
