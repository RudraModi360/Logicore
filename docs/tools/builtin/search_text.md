# `search_text` (`SearchTextTool`)

Search for a keyword or regex pattern inside file contents in a directory.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `SearchTextParams`
- **Category**: `filesystem`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`, `webdev`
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
| `keyword` | `str` | Yes | — | The keyword or regex pattern to search for. |
| `directory` | `str` | No | `'.'` | The directory to search in. |
| `file_pattern` | `Optional[str]` | No | `None` | Glob pattern to filter files to be searched (e.g., "*.py", "**/*.js"). |

## How It Works

- Searches text or regex patterns across files inside `workspace_root`, returning matching file paths, line numbers, and snippets.
- Read-only, concurrency-safe, listed in `SAFE_TOOLS`, and `_SESSION_SCOPED_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("search_text", {"keyword": "<keyword>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **No matches returned** | Regex metacharacters or case sensitivity filtered out results. | Escape regex characters or broaden the target path. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
