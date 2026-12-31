# `search_files` (`SearchFilesTool`)

Find text patterns in files across the codebase.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `SearchFilesParams`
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
| `pattern` | `str` | Yes | — | Text to search for. |
| `file_pattern` | `str` | No | `'*'` | File pattern filter (e.g., "*.py"). |
| `directory` | `str` | No | `'.'` | Directory to search in. |
| `case_sensitive` | `bool` | No | `False` | Case-sensitive search. |
| `pattern_type` | `Literal['substring', 'regex', 'exact', 'fuzzy']` | No | `'substring'` | Match type. |
| `file_types` | `Optional[Union[str, List[str]]]` | No | `None` | File extensions to include (list or comma-separated string). |
| `exclude_dirs` | `Optional[Union[str, List[str]]]` | No | `None` | Directories to skip (list or comma-separated string). |
| `exclude_files` | `Optional[Union[str, List[str]]]` | No | `None` | File patterns to skip (list or comma-separated string). |
| `max_results` | `int` | No | `100` | Maximum results to return (1-1000) *(constraints: `ge=1, le=1000`)* |
| `context_lines` | `int` | No | `0` | Lines of context around matches (0-10) *(constraints: `ge=0, le=10`)* |
| `group_by_file` | `bool` | No | `False` | Group results by filename. |

## How It Works

- Searches filenames and paths inside `workspace_root` using glob/regex, extension, size, or depth filters.
- Read-only, concurrency-safe, listed in `SAFE_TOOLS`, and `_SESSION_SCOPED_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("search_files", {"pattern": "example"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Too many matches truncated** | Broad pattern matched large build/dependency folders. | Narrow the directory path or pass specific extensions/patterns. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
