# `read_document` (`ReadDocumentTool`)

Read and extract content from various document formats (PDF, DOCX, PPTX, XLSX, etc.)

- **Source Module**: `logicore/tools/document.py`
- **Schema Class**: `ReadDocumentParams`
- **Category**: `document`
- **Included in Presets**: `smart`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `True` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `True` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `file_path` | `str` | Yes | — | Absolute path to the document file. |
| `output_format` | `str` | No | `'markdown'` | Output format: 'text', 'markdown', or 'metadata'. Default is 'markdown'. |

## How It Works

- Extracts text and structure from Office/PDF/CSV/text documents using Logicore's `DocumentHandler` parsers (`pypdf`, `python-docx`, `python-pptx`, `openpyxl`).
- Read-only, concurrency-safe, and listed in `SAFE_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("read_document", {"file_path": "./example.txt"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Missing parser dependency** | `logicore[tools]` extra is not installed. | Run `pip install "logicore[tools]"`. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
