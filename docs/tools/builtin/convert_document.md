# `convert_document` (`ConvertDocumentTool`)

Convert a document from one format to another (e.g., PDF to DOCX, DOCX to HTML). Uses Pandoc where applicable.

- **Source Module**: `logicore/tools/convert.py`
- **Schema Class**: `ConvertDocumentParams`
- **Category**: `document`
- **Included in Presets**: `smart`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `APPROVAL_REQUIRED_TOOLS (approval)` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `input_path` | `str` | Yes | — | Absolute path to the input document. |
| `output_path` | `str` | Yes | — | Absolute path to the output document. Extension determines the format. |

## How It Works

- Converts documents between supported formats (e.g., Markdown/DOCX/PDF/HTML) and writes the converted output file.
- Listed in `APPROVAL_REQUIRED_TOOLS` because it writes to disk.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("convert_document", {"input_path": "./example.txt", "output_path": "./example.txt"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Conversion fails for missing library** | Optional document extra not installed. | Install `pip install "logicore[tools]"`. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
