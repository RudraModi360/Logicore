# `url_fetch` (`UrlFetchTool`)

Fetch and extract text content from a URL with pagination and spill-to-disk for long pages.

- **Source Module**: `logicore/tools/web.py`
- **Schema Class**: `UrlFetchParams`
- **Category**: `web`
- **Included in Presets**: `copilot`, `full`, `webdev`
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
| `url` | `str` | Yes | — | URL to fetch content from. *(constraints: `max_length=2048`)* |
| `offset_chars` | `int` | No | `0` | Starting character offset for paginating long pages. *(constraints: `ge=0`)* |
| `limit_chars` | `Optional[int]` | No | `None` | Maximum characters to return per page. *(constraints: `ge=200, le=50000`)* |

## How It Works

- Fetches a public HTTP(S) page via `fetch_page_content()` and extracts readable text via `extract_text_from_html()`.
- Enforces SSRF protection (`_ALLOWED_SCHEMES`, `_BLOCKED_IP_NETWORKS`, `_BLOCKED_URL_PATTERNS`) and caps download size at `_MAX_FETCH_BYTES`.
- Listed in `APPROVAL_REQUIRED_TOOLS` and `_NETWORK_EGRESS_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("url_fetch", {"url": "example.com"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **URL blocked by SSRF guard** | Target resolves to a loopback/private IP or uses a non-HTTP(S) scheme. | Fetch only public `http`/`https` URLs; use a dedicated custom tool for internal services. |
| **Response truncated** | Page exceeded `_MAX_FETCH_BYTES`. | Fetch a more specific endpoint or raw text/JSON URL. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
