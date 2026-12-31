# `write_file_chunked` (`WriteFileChunkedTool`)

Generate a large file across multiple section requests (parallel by default), auto-continue truncated sections, stitch boundaries, syntax-check .py/.json, and write atomically.

- **Source Module**: `logicore/tools/filesystem.py`
- **Schema Class**: `WriteFileChunkedParams`
- **Category**: `filesystem`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`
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
| `file_path` | `str` | Yes | — | Path to target file to create or overwrite |
| `contract` | `str` | No | `''` | Shared contract (imports, names, styles, schemas) every section follows |
| `sections` | `List[WriteChunkSectionParams]` | Yes | — | Ordered list of sections to generate and stitch |
| `overwrite` | `bool` | No | `False` | Overwrite an existing file |
| `parallel` | `bool` | No | `True` | Generate sections concurrently (default True) |
| `max_workers` | `int` | No | `4` | Maximum parallel section workers (1-6) *(constraints: `ge=1, le=6`)* |

## How It Works

- Splits large file creation into up to `_MAX_CHUNK_SECTIONS` sections generated concurrently (bounded by `_MAX_CHUNK_WORKERS`) with continuation support (`_MAX_SECTION_CONTINUATIONS`).
- Validates the destination path against `workspace_root` and stitches sections cleanly without extra code fences for `_NON_FENCED_EXTS`.
- Classified in `APPROVAL_REQUIRED_TOOLS` and `_SESSION_SCOPED_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("write_file_chunked", {"file_path": "./example.txt", "sections": ["item"]})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Section generation fails without LLM factory** | `ToolContext.llm_factory` is not bound in standalone calls. | Invoke through an active `Agent` turn so `ToolContext.llm_factory` is populated. |
| **Approval required** | `write_file_chunked` is in `APPROVAL_REQUIRED_TOOLS`. | Pre-approve in `allow_tools` or approve via `on_tool_approval`. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
