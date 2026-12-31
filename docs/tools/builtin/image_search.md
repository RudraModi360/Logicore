# `image_search` (`ImageSearchTool`)

Search for images related to the query. Use this when the user asks about visual topics, wants to see examples, diagrams, charts, photos, or when showing an image would enhance the response. Returns image URLs with thumbnails and titles for inline rendering.

- **Source Module**: `logicore/tools/web.py`
- **Schema Class**: `ImageSearchParams`
- **Category**: `web`
- **Included in Presets**: `smart`, `full`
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
| `query` | `str` | Yes | — | Search query for images. |
| `num_images` | `int` | No | `3` | Number of images to return (1-10). Default is 3. |

## How It Works

- Searches the web for images matching the query and returns structured image results.
- Listed in `APPROVAL_REQUIRED_TOOLS` and `_NETWORK_EGRESS_TOOLS` (shares session-scoped internet access approval with `web_search` and `url_fetch`).

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("image_search", {"query": "example"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Approval required** | Part of the `network_egress` approval group. | Approve internet access for the session or add `'image_search'` to `allow_tools`. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
