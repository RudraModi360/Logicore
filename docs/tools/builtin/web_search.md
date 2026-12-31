# `web_search` (`WebSearchTool`)

Search the internet using Exa and return the raw search results as-is. Returns the same result set that a direct Exa web search would produce (title, URL, full text/highlights, author, and publish date for each result).

- **Source Module**: `logicore/tools/web.py`
- **Schema Class**: `WebSearchParams`
- **Category**: `web`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `chatbot`, `full`, `webdev`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `APPROVAL_REQUIRED_TOOLS (approval)` (shares `network_egress` per-session approval group) |
| **`is_read_only()`** | `True` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `True` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `user_input` | `str` | Yes | — | Content to search for. |
| `num_results` | `int` | No | `5` | Number of search results to return (1-10). Default is 5. |

## How It Works

- Queries the configured web search backend (including Exa search when configured) and formats structured snippets and links via `_format_results()`.
- Marked `is_read_only=True` and `is_concurrency_safe=True`, but listed in `APPROVAL_REQUIRED_TOOLS` and `_NETWORK_EGRESS_TOOLS` (one per-session approval covers `web_search`, `image_search`, and `url_fetch`).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("web_search", {"user_input": "<user_input>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Prompts once per session for internet access** | Part of the `network_egress` approval group. | Approve once with `ALLOW_SESSION` or add `'web_search'` to `allow_tools`. |
| **Empty or failed search results** | Missing search API key or network timeout. | Verify search provider credentials and network access; idempotent failures auto-retry on transient errors. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
