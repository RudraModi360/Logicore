"""Real-world intermediate user scenarios for Logicore Phase P2 (End-to-End Vision Pipeline).

Covers:
  - view_image native-resolution cropping in 'pixels' and 'rel1000' coordinates
  - Unicode/mojibake whitespace filename fallback matching
  - view_image disabled cleanly when vision_available() returns False
  - GeminiGateway deferred tool-image flush (no list passed to function_response)
  - OllamaProvider VISION auto-detection from model capabilities
  - AzureProvider Responses API endpoint detection & routing
"""

from __future__ import annotations

import asyncio
import base64
import io
from pathlib import Path
from types import SimpleNamespace as NS

from PIL import Image

from logicore.gateway.gemini_gateway import GeminiGateway
from logicore.providers.azure_provider import AzureProvider
from logicore.providers.base import ProviderCapability
from logicore.providers.ollama_provider import OllamaProvider
from logicore.tools.base import ToolContext, reset_tool_context, set_tool_context
from logicore.tools.vision import ViewImageTool


def _make_quadrant_png(path: Path, size=(2000, 1000)) -> None:
    im = Image.new("RGB", size, (255, 0, 0))
    # Right half green
    for x in range(size[0] // 2, size[0]):
        for y in range(size[1]):
            im.putpixel((x, y), (0, 255, 0))
    im.save(path, format="PNG")


def test_p2_intermediate_view_image_crop_pixels_and_rel1000(tmp_path):
    img = tmp_path / "quad.png"
    _make_quadrant_png(img, size=(2000, 1000))
    tool = ViewImageTool()

    tok = set_tool_context(ToolContext(workspace_root=str(tmp_path), extras={"vision_available": lambda: True}))
    try:
        # Native-res pixel crop of right half (green)
        res_px = tool.run(path=str(img), x=1000, y=0, w=500, h=400, coord_space="pixels")
        assert res_px.ok is True
        assert res_px.images[0]["width"] == 500
        assert res_px.images[0]["height"] == 400
        assert "crop 1000,0 500x400px" in res_px.text

        # rel1000 crop of right half (x=500..750 -> 1000..1500 px)
        res_rel = tool.run(path=str(img), x=500, y=0, w=250, h=500, coord_space="rel1000")
        assert res_rel.ok is True
        assert res_rel.images[0]["width"] == 500
        assert res_rel.images[0]["height"] == 500
    finally:
        reset_tool_context(tok)


def test_p2_intermediate_view_image_unicode_whitespace_fallback(tmp_path):
    # Narrow no-break space \u202f on disk, plain space or mojibake requested
    actual = tmp_path / "Screen Shot\u202f12.00.png"
    Image.new("RGB", (64, 64), (10, 20, 30)).save(actual, format="PNG")
    tool = ViewImageTool()

    tok = set_tool_context(ToolContext(workspace_root=str(tmp_path), extras={"vision_available": lambda: True}))
    try:
        res_plain = tool.run(path=str(tmp_path / "Screen Shot 12.00.png"))
        assert res_plain.ok is True
        res_moji = tool.run(path=str(tmp_path / "Screen Shot\u00e2\u0080\u00af12.00.png"))
        assert res_moji.ok is True
    finally:
        reset_tool_context(tok)


def test_p2_intermediate_view_image_refuses_when_vision_unavailable(tmp_path):
    img = tmp_path / "a.png"
    Image.new("RGB", (32, 32), (1, 2, 3)).save(img, format="PNG")
    tok = set_tool_context(ToolContext(workspace_root=str(tmp_path), extras={"vision_available": lambda: False}))
    try:
        res = ViewImageTool().run(path=str(img))
        assert res.ok is False
        assert "unavailable" in res.text.lower()
    finally:
        reset_tool_context(tok)


def test_p2_intermediate_gemini_gateway_flushes_tool_images_out_of_function_response():
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (255, 0, 0)).save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    data_url = f"data:image/png;base64,{b64}"

    gw = GeminiGateway(NS(model_name="gemini-3.1-flash-lite", client=None))
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "Inspect frame.png"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": '{"path":"frame.png"}'}}],
        },
        {
            "role": "tool",
            "name": "view_image",
            "tool_call_id": "c1",
            "content": [
                {"type": "text", "text": "[view_image frame.png]"},
                {"type": "image_url", "image_url": {"url": data_url}, "_image_name": "frame.png"},
            ],
        },
    ]
    contents, sys_inst = gw._build_contents(messages)
    assert sys_inst == "SYS"
    roles = [c.role for c in contents]
    assert roles == ["user", "model", "tool", "user"]
    # Tool response must be text-only dict, never raw image parts.
    fr = contents[2].parts[0].function_response
    assert fr.name == "view_image"
    assert isinstance(fr.response, dict)
    assert "[view_image frame.png]" in fr.response["result"]
    # Deferred user content must carry the inline image bytes.
    inline_parts = [p for p in contents[3].parts if getattr(p, "inline_data", None) is not None]
    assert len(inline_parts) == 1
    assert inline_parts[0].inline_data.mime_type == "image/png"


def test_p2_intermediate_ollama_vision_capability_autodiscovery(monkeypatch):
    class _FakeOllamaClient:
        def __init__(self, **_kw):
            pass

        def ps(self):
            return {"models": []}

        def show(self, name):
            if "vision" in name or "bolt" in name:
                return {"capabilities": ["completion", "vision", "tools", "thinking"]}
            return {"capabilities": ["completion", "tools"]}

    import ollama

    monkeypatch.setattr(ollama, "Client", _FakeOllamaClient)
    p_vis = OllamaProvider(model_name="nemotron-3.5-bolt:e4b")
    assert p_vis.supports(ProviderCapability.VISION) is True

    p_txt = OllamaProvider(model_name="text-only:7b")
    assert p_txt.supports(ProviderCapability.VISION) is False

    p_override = OllamaProvider(model_name="text-only:7b", supports_vision=True)
    assert p_override.supports(ProviderCapability.VISION) is True


def test_p2_intermediate_azure_responses_endpoint_detection():
    p = AzureProvider(
        model_name="DeepSeek-V4.1-Flash-1017",
        api_key="dummy-key",
        endpoint="https://example.services.ai.azure.com/api/projects/proj-default/openai/v1/responses",
    )
    assert p.model_type == AzureProvider.MODEL_TYPE_RESPONSES
    assert p.supports_responses_api is True
    assert str(p.client.base_url).rstrip("/").endswith("/openai/v1")
    assert p._responses_client is p.client
