# `media_search` (`MediaSearchTool`)

Search for images and YouTube videos to embed INLINE in your response. Use this to enrich explanations with visual content. Returns markdown-formatted media ready to paste into your response. Best for: educational topics, how-to guides, explanations of concepts, product information, and any topic that benefits from visual aids.

- **Source Module**: `logicore/tools/media.py`
- **Schema Class**: `MediaSearchParams`
- **Category**: `media`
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
| `query` | `str` | Yes | — | Search query for finding relevant media (images/videos). |
| `media_type` | `Literal['image', 'video', 'both']` | No | `'both'` | Type of media to search for: "image" for images, "video" for YouTube videos, "both" for both. |
| `num_results` | `int` | No | `3` | Number of results to return (1-5). Keep low for inline use. |

## How It Works

- Searches for images or YouTube media (`_search_images`, `_search_youtube`) and formats results as inline Markdown (`_format_as_inline_markdown`).
- Read-only, concurrency-safe, and listed in `SAFE_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("media_search", {"query": "example"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **No media results returned** | Network unavailable or upstream search rate-limited. | Retry with simpler keywords or check outbound network connectivity. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
