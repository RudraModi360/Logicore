"""Opt-in live end-to-end P2 verification across Azure, Google Gemini, Groq, and Ollama.

Tests all three memory modalities with REAL LLM calls (zero mocks):
  1. Text memory (codeword recall across turns)
  2. Vision (direct user image attachment + view_image tool call with deferred flush)
  3. Temporal vision memory (4 sequential frames with a red circle moving left -> right)
  4. Text-only fallback / cross-provider vision_model routing (Groq)

Run explicitly:
    LOGICORE_LIVE_TESTS=1 /Library/Frameworks/Python.framework/Versions/3.11/bin/pytest \
        test_cases/p2/test_p2_live_providers.py -v -s
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

LIVE = os.environ.get("LOGICORE_LIVE_TESTS") == "1"


def _load_env_keys() -> dict[str, str]:
    """Load credentials from env or Experiments/.env without printing values."""
    vals = dict(os.environ)
    env_file = Path("/Users/rudram/Desktop/Experiments/.env")
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k not in vals or not vals[k]:
                vals[k] = v.strip().strip('"').strip("'")
    return vals


def _load_font(size: int):
    for candidate in (
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        if os.path.isfile(candidate):
            try:
                return ImageFont.truetype(candidate, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _make_static_code_image(path: Path, code: str = "4291") -> Path:
    im = Image.new("RGB", (512, 256), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([20, 20, 492, 236], outline=(0, 80, 200), width=6)
    draw.rectangle([40, 60, 140, 196], fill=(0, 170, 60))
    draw.text((175, 95), f"CODE {code}", fill=(10, 10, 10), font=_load_font(48))
    im.save(path, format="PNG")
    return path


def _make_temporal_frames(out_dir: Path) -> list[Path]:
    """Create 4 video-like frames showing a red circle moving LEFT -> RIGHT."""
    positions = [64, 192, 320, 448]  # x-center inside 512x256 canvas
    labels = ["LEFT", "MID-LEFT", "MID-RIGHT", "RIGHT"]
    font = _load_font(24)
    paths: list[Path] = []
    for idx, (cx, pos_label) in enumerate(zip(positions, labels), 1):
        im = Image.new("RGB", (512, 256), (245, 248, 255))
        draw = ImageDraw.Draw(im)
        # Draw subtle vertical track lines & frame label
        for gx in (128, 256, 384):
            draw.line([(gx, 0), (gx, 256)], fill=(200, 205, 215), width=2)
        draw.text((14, 12), f"FRAME {idx}/4", fill=(20, 20, 40), font=font)
        # Moving red circle
        r = 38
        cy = 148
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(220, 30, 30), outline=(110, 0, 0), width=3)
        draw.text((max(10, cx - 32), 206), pos_label, fill=(80, 20, 20), font=_load_font(16))
        p = out_dir / f"frame_{idx:02d}.png"
        im.save(p, format="PNG")
        paths.append(p)
    return paths


async def _run_three_modality_suite(agent, tag: str, tmp_path: Path, session_id: str) -> None:
    code_img = _make_static_code_image(tmp_path / "code_card.png", code="4291")
    frames = _make_temporal_frames(tmp_path)

    # 1. Text memory + direct attachment vision
    r1 = await agent.chat(
        f"Remember the codeword COBALT-77. Also inspect this image {code_img} and tell me the 4-digit code shown inside it and the color of the left rectangle.",
        session_id=session_id,
    )
    print(f"\n[{tag}] Turn 1 (text+attach): {r1!r}")
    assert "4291" in str(r1), f"[{tag}] missed code 4291 in {r1!r}"
    assert "green" in str(r1).lower(), f"[{tag}] missed green rectangle in {r1!r}"

    # 2. Temporal vision memory: feed 4 iterative moving-object frames
    for idx, fpath in enumerate(frames, 1):
        rf = await agent.chat(
            f"Video frame {idx} of 4 attached: {fpath}. Note concisely where the red circle is located.",
            session_id=session_id,
        )
        print(f"[{tag}] Frame {idx}/4: {rf!r}")

    # 3. Tool-call vision (view_image) + temporal synthesis + text codeword recall
    r_final = await agent.chat(
        "Answer all three concisely:\n"
        "1. What was the text codeword I asked you to remember in turn 1?\n"
        "2. Across the 4 video frames, which direction did the red circle move (left-to-right or right-to-left)?\n"
        f"3. Call the view_image tool on '{code_img}' to double-check the 4-digit code and confirm it.",
        session_id=session_id,
    )
    print(f"[{tag}] Final synthesis + view_image: {r_final!r}")
    rf_low = str(r_final).lower()
    assert "cobalt" in rf_low and "77" in rf_low, f"[{tag}] lost text memory COBALT-77: {r_final!r}"
    assert ("left" in rf_low and "right" in rf_low), f"[{tag}] missed direction left->right: {r_final!r}"
    assert "4291" in str(r_final), f"[{tag}] missed code 4291 after view_image: {r_final!r}"

    snap = agent.context_engine.memory_snapshot(session_id)
    print(f"[{tag}] memory_snapshot={snap}")
    assert snap["visual"]["frames"] >= 5, f"[{tag}] expected >=5 tracked visual frames, got {snap}"
    assert snap["visual"]["vision_enabled"] is True


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p2_azure_deepseek_three_modalities(tmp_path):
    env = _load_env_keys()
    key, ep = env.get("AZURE_API_KEY"), env.get("AZURE_API_ENDPOINT")
    if not key or not ep:
        pytest.skip("AZURE_API_KEY / AZURE_API_ENDPOINT missing")
    from logicore import Agent

    model = env.get("LOGICORE_AZURE_MODEL", "DeepSeek-V4.1-Flash-1017")
    agent = (
        Agent(provider="azure", model=model, api_key=key, endpoint=ep)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "view_image"])
    )
    asyncio.run(_run_three_modality_suite(agent, f"AZURE:{model}", tmp_path, "live-p2-azure"))


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p2_gemini_31_flash_lite_three_modalities(tmp_path):
    env = _load_env_keys()
    key = env.get("GEMINI_API_KEY")
    if not key:
        pytest.skip("GEMINI_API_KEY missing")
    from logicore import Agent

    model = env.get("LOGICORE_GEMINI_MODEL", "gemini-3.1-flash-lite")
    agent = (
        Agent(provider="gemini", model=model, api_key=key)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "view_image"])
    )
    asyncio.run(_run_three_modality_suite(agent, f"GEMINI:{model}", tmp_path, "live-p2-gemini"))


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p2_ollama_local_three_modalities(tmp_path):
    import ollama
    from logicore import Agent
    from logicore.providers.base import ProviderCapability

    try:
        listed = ollama.Client(timeout=5.0).list()
        models = [
            m.get("model") or m.get("name")
            for m in (listed.get("models") if isinstance(listed, dict) else getattr(listed, "models", [])) or []
        ]
    except Exception as exc:
        pytest.skip(f"Ollama unreachable: {exc}")
    if not models:
        pytest.skip("No Ollama models installed")

    model = os.environ.get("LOGICORE_OLLAMA_MODEL") or models[0]
    agent = (
        Agent(provider="ollama", model=model)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_reasoning("off")
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "view_image"])
    )
    assert agent.provider.supports(ProviderCapability.VISION) is True, f"{model} did not detect VISION"
    asyncio.run(_run_three_modality_suite(agent, f"OLLAMA:{model}", tmp_path, "live-p2-ollama"))


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p2_groq_text_and_cross_provider_vision_model(tmp_path):
    env = _load_env_keys()
    groq_key = env.get("GROQ_API_KEY")
    gem_key = env.get("GEMINI_API_KEY")
    if not groq_key:
        pytest.skip("GROQ_API_KEY missing")
    from logicore import Agent
    from logicore.providers.gemini_provider import GeminiProvider

    groq_model = env.get("LOGICORE_GROQ_MODEL", "openai/gpt-oss-20b")
    code_img = _make_static_code_image(tmp_path / "groq_card.png", code="4291")

    # 1. Text-only Groq agent: confirms vision is off by default and text + memory works.
    agent_txt = (
        Agent(provider="groq", model=groq_model, api_key=groq_key)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "view_image"])
    )
    assert agent_txt._is_vision_enabled() is False

    async def go_groq():
        rt = await agent_txt.chat(
            "Remember codeword AMBER-19 and reply strictly with STORED.",
            session_id="live-p2-groq-txt",
        )
        print(f"\n[GROQ:{groq_model}] text turn 1: {rt!r}")
        rt2 = await agent_txt.chat(
            "What codeword did I give you?",
            session_id="live-p2-groq-txt",
        )
        print(f"[GROQ:{groq_model}] text turn 2: {rt2!r}")
        assert "amber" in str(rt2).lower() and "19" in str(rt2)

        # 2. Cross-provider vision_model routing: Groq handles text, Gemini handles vision frames!
        if gem_key:
            vis_prov = GeminiProvider(model_name="gemini-3.1-flash-lite", api_key=gem_key)
            agent_hybrid = (
                Agent(provider="groq", model=groq_model, api_key=groq_key)
                .configure_vision(vision_model=vis_prov)
                .configure_permissions(workspace_root=str(tmp_path))
                .configure_context(save_transcripts=False)
                .configure_tools(tools=["read_file", "view_image"])
            )
            assert agent_hybrid._is_vision_enabled() is True
            r_vis = await agent_hybrid.chat(
                f"Inspect {code_img} and report the 4-digit code and the color of the left rectangle.",
                session_id="live-p2-groq-hybrid",
            )
            print(f"[GROQ+GEMINI_VISION] reply: {r_vis!r}")
            assert "4291" in str(r_vis)
            assert "green" in str(r_vis).lower()

    asyncio.run(go_groq())
