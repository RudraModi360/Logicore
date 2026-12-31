# `view_image` (`ViewImageTool`)

Show an image file (png/jpg/webp/gif/bmp) inline to the model. Supports optional native-resolution cropping (x, y, w, h in 'pixels' or 'rel1000') before downsizing and detail levels ('auto', 'high', 'low').

- **Source Module**: `logicore/tools/vision.py`
- **Schema Class**: `ViewImageParams`
- **Category**: `vision`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `True` |
| **`is_destructive()`** | `False` |
| **`is_concurrency_safe()`** | `True` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Bypasses global `ResultCache` (`_SESSION_SCOPED_TOOLS`) |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `path` | `str` | Yes | — | Image file path (workspace path or attachments/<name>). |
| `detail` | `str` | No | `'auto'` | Resolution cap: 'auto' (<=1568px), 'high' (<=3072px), or 'low' (<=1024px). |
| `x` | `int` | No | `0` | Crop left coordinate (optional, requires w and h). |
| `y` | `int` | No | `0` | Crop top coordinate (optional, requires w and h). |
| `w` | `int` | No | `0` | Crop width (optional, >0 to crop at native resolution before resizing). |
| `h` | `int` | No | `0` | Crop height (optional, >0 to crop at native resolution before resizing). |
| `coord_space` | `str` | No | `'pixels'` | Coordinate space for crop box: 'pixels' or 'rel1000' (0..1000 normalized). |

## How It Works

- Resolves an image path inside `workspace_root` (or session attachment store), optionally crops/zooms or attaches it as a multimodal image descriptor in `ToolResult(images=[...])`.
- Read-only, concurrency-safe, listed in `SAFE_TOOLS` and `_SESSION_SCOPED_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("view_image", {"path": "./example.txt"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Image not found** | Path is outside `workspace_root` or file does not exist. | Verify the image path relative to `workspace_root`. |
| **Model cannot see image** | Active provider/model lacks vision support. | Configure a vision-capable model or enable `agent.configure_vision(vision='auto')`. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
