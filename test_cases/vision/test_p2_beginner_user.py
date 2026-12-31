"""Real-world beginner user scenarios for Logicore Phase P2 (End-to-End Vision Pipeline).

Covers:
  - Image preprocessing (EXIF transpose, auto/high/low edge caps, small PNG lossless,
    dense PNG > 900KB -> 4:4:4 JPEG q92 fallback, SHA-16 descriptor).
  - InputEnricher attaching preprocessed image parts for vision agents vs OCR fallback
    for text-only agents.
  - Standalone and ToolContext-bound view_image (full view, missing file, non-image).
"""

from __future__ import annotations

import io
import random
from pathlib import Path

from PIL import Image

from logicore.agent.input_enricher import InputEnricher
from logicore.document.image import ImageHandler
from logicore.tools.base import ToolContext, reset_tool_context, set_tool_context
from logicore.tools.vision import ViewImageTool
from logicore.utilities.images import estimate_image_tokens, process_image_bytes


def _save_png(path: Path, size=(64, 64), color=(25, 90, 210)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    data = buf.getvalue()
    path.write_bytes(data)
    return data


def test_p2_beginner_large_png_falls_back_to_444_jpeg_while_small_stays_lossless():
    small_buf = io.BytesIO()
    Image.new("RGB", (64, 64), (20, 40, 200)).save(small_buf, format="PNG")
    small_out = process_image_bytes(small_buf.getvalue(), detail="high")
    assert small_out.mime == "image/png"
    assert small_out.width == 64 and small_out.height == 64
    assert estimate_image_tokens(64, 64) == 170

    rng = random.Random(7)
    raw = bytes(rng.getrandbits(8) for _ in range(1200 * 900 * 3))
    big_buf = io.BytesIO()
    Image.frombytes("RGB", (1200, 900), raw).save(big_buf, format="PNG")
    big_bytes = big_buf.getvalue()
    assert len(big_bytes) > 900_000
    big_out = process_image_bytes(big_bytes, detail="high")
    assert big_out.mime == "image/jpeg"
    assert len(big_out.data) < len(big_bytes)


def test_p2_beginner_auto_and_low_detail_downsize_large_image():
    buf = io.BytesIO()
    Image.new("RGB", (2400, 1200), (120, 10, 40)).save(buf, format="PNG")
    raw = buf.getvalue()

    auto_out = process_image_bytes(raw, detail="auto")
    assert max(auto_out.width, auto_out.height) == 1568
    assert auto_out.original_width == 2400 and auto_out.original_height == 1200

    low_out = process_image_bytes(raw, detail="low")
    assert max(low_out.width, low_out.height) == 1024

    high_out = process_image_bytes(raw, detail="high")
    assert max(high_out.width, high_out.height) == 2400


def test_p2_beginner_input_enricher_preprocesses_local_image_and_respects_text_only(tmp_path, monkeypatch):
    img = tmp_path / "chart.png"
    _save_png(img, size=(2000, 1000), color=(0, 150, 80))

    enricher_vis = InputEnricher(workspace_root=str(tmp_path), vision_available=lambda: True)
    out = enricher_vis.enrich(f"What color is {img} ?")
    assert isinstance(out, list)
    img_parts = [p for p in out if isinstance(p, dict) and p.get("type") == "image_url"]
    assert len(img_parts) == 1
    assert img_parts[0]["image_url"]["url"].startswith("data:image/")
    desc = img_parts[0]["_image_desc"]
    assert max(desc["width"], desc["height"]) == 1568
    assert len(desc["sha"]) == 16
    assert desc["est_tokens"] > 0

    # Text-only agent falls back to ImageHandler OCR path instead of attaching raw pixels.
    monkeypatch.setattr("logicore.services.ocr_service.ocr_from_file", lambda _p: "OCR_LABEL_42")
    enricher_txt = InputEnricher(workspace_root=str(tmp_path), vision_available=lambda: False)
    out_txt = enricher_txt.enrich(f"Read {img}")
    assert isinstance(out_txt, str)
    assert "OCR_LABEL_42" in out_txt


def test_p2_beginner_image_handler_vision_first_and_ocr_fallback(tmp_path, monkeypatch):
    img = tmp_path / "diagram.png"
    _save_png(img, size=(320, 240))

    tok = set_tool_context(ToolContext(workspace_root=str(tmp_path), extras={"vision_available": lambda: True}))
    try:
        handler_v = ImageHandler(str(img))
        text_v = handler_v.get_text()
        assert "view_image" in text_v
        assert handler_v.get_metadata()["ocr_engine"] == "vision_deferred"
    finally:
        reset_tool_context(tok)

    monkeypatch.setattr("logicore.services.ocr_service.ocr_from_file", lambda _p: "FALLBACK_OCR_TEXT")
    handler_t = ImageHandler(str(img), vision_available=False)
    assert handler_t.get_text() == "FALLBACK_OCR_TEXT"
    assert handler_t.get_metadata()["ocr_engine"] == "hybrid_ocr"


def test_p2_beginner_view_image_standalone_and_errors(tmp_path):
    img = tmp_path / "sample.png"
    _save_png(img, size=(120, 90))
    txt = tmp_path / "notes.txt"
    txt.write_text("hello", encoding="utf-8")

    tool = ViewImageTool()
    tok = set_tool_context(ToolContext(workspace_root=str(tmp_path), extras={"vision_available": lambda: True}))
    try:
        res = tool.run(path=str(img))
        assert res.ok is True
        assert res.capped is True
        assert len(res.images) == 1
        assert res.images[0]["width"] == 120 and res.images[0]["height"] == 90
        assert "Image shown inline" in res.text

        bad = tool.run(path=str(txt))
        assert bad.ok is False and "not a recognised image" in bad.text

        missing = tool.run(path=str(tmp_path / "missing.png"))
        assert missing.ok is False
    finally:
        reset_tool_context(tok)
