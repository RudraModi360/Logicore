"""Real-world complex user scenarios for Logicore Phase P2 (Text + Vision + Temporal Memory).

Covers:
  - End-to-end 3-modality pipeline (text + direct user image attachments + temporal
    multi-frame sequence) through ExperimentContextAdapter and ContextView.
  - Distinct base64 frames with identical prompt text do NOT collide in _msg_key().
  - VisualMemory records F1..F4 timeline and surfaces it for multi-frame sequences.
  - Image eviction under token pressure keeps VisualMemory summaries and advances
    FileTracker eviction epoch so re-viewing works cleanly.
  - Dedicated vision_model routing for a text-only main model.
  - Capability-vs-safety 400 strip-and-retry (capability latches off; safety after
    prior success strips single request only; safety before success re-raises).
  - Live TokenCounter delta-pair image_scale calibration hook via record_usage().
"""

from __future__ import annotations

import asyncio
import base64
import io
from pathlib import Path
from types import SimpleNamespace as NS

from PIL import Image

from logicore import Agent
from logicore.agent.chat_orchestrator import ChatOrchestrator
from logicore.gateway.base import NormalizedMessage, ProviderEndpointError
from logicore.providers.base import LLMProvider, ProviderCapability
from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter


def _frame_data_url(color: tuple[int, int, int], size=(128, 128), box_x: int = 0) -> str:
    im = Image.new("RGB", size, color)
    for x in range(box_x, min(size[0], box_x + 24)):
        for y in range(20, 44):
            im.putpixel((x, y), (255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class _StubProvider(LLMProvider):
    provider_name = "custom"

    def __init__(self, model_name: str = "stub", supports_vision: bool = True):
        self.model_name = model_name
        self.supports_vision = supports_vision
        self.endpoint = "https://stub.invalid/v1"
        self.api_key = "stub"
        self._capabilities = {ProviderCapability.CHAT, ProviderCapability.TOOLS, ProviderCapability.STREAMING}
        self.setup_model_profile({"context_length": 32768})

    def get_model_name(self) -> str:
        return self.model_name


class _StubGateway:
    def __init__(self, fn):
        self._fn = fn
        self.calls = []

    async def chat(self, messages, tools=None, **kw):
        self.calls.append(messages)
        return await self._fn(messages, tools, kw)

    async def chat_stream(self, messages, tools=None, on_token=None, on_event=None, **kw):
        return await self.chat(messages, tools=tools, **kw)


def test_p2_complex_multimodal_temporal_frames_no_key_collision_and_timeline(tmp_path):
    agent = (
        Agent(provider=_StubProvider("vis-main", supports_vision=True))
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "view_image"])
    )
    adapter = agent.context_engine._get_experiment_adapter()

    frames = [
        _frame_data_url((20, 40, 80), box_x=0),
        _frame_data_url((20, 40, 80), box_x=32),
        _frame_data_url((20, 40, 80), box_x=64),
        _frame_data_url((20, 40, 80), box_x=96),
    ]
    msgs = [{"role": "system", "content": "SYS"}]
    for idx, url in enumerate(frames, 1):
        msgs.append({
            "role": "user",
            "content": [
                {"type": "text", "text": "Track the white square position."},
                {"type": "image_url", "image_url": {"url": url}, "_image_name": f"frame_{idx}.png"},
            ],
        })
        _ctx, view = asyncio.run(adapter.prepare_messages(msgs, session_id="temporal-1"))

    sctx = adapter._sessions["temporal-1"]
    visual = sctx.manager.state.visual
    assert len(visual.frames) == 4
    assert [f["frame_id"] for f in visual.frames] == ["F1", "F2", "F3", "F4"]
    # Prefix never reset (all 4 frames incrementally added, no base64 prefix collision).
    assert sctx.synced_count == 4
    # Rendered volatile state surfaces the temporal VISUAL TIMELINE for 2+ frames.
    rendered_timeline = visual.render()
    assert "VISUAL TIMELINE" in rendered_timeline
    assert "F1" in rendered_timeline and "F4" in rendered_timeline
    # Every lifted user message carries real image_url pixels from SessionStore attachments.
    img_msgs = [m for m in view if isinstance(m.get("content"), list)]
    assert len(img_msgs) == 4
    # TokenCounter breakdown counts image tokens accurately (>0).
    t_est, i_est = sctx.manager.counter.message_breakdown(sctx.manager.history[-1])
    assert t_est > 0 and i_est > 0


def test_p2_complex_vision_model_routing_for_text_only_main_model(tmp_path):
    text_prov = _StubProvider("text-main", supports_vision=False)
    vis_prov = _StubProvider("vision-helper", supports_vision=True)
    agent = (
        Agent(provider=text_prov)
        .configure_vision(vision_model=vis_prov)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "view_image"])
    )
    assert agent._is_vision_enabled() is True

    main_gw = _StubGateway(lambda _m, _t, _k: asyncio.sleep(0, result=NormalizedMessage(role="assistant", content="TEXT_MAIN")))
    vis_gw = _StubGateway(lambda _m, _t, _k: asyncio.sleep(0, result=NormalizedMessage(role="assistant", content="VISION_HELPER")))
    agent.gateway = main_gw
    agent._vision_gateway = vis_gw
    agent._vision_gateway_built_for = id(vis_prov)

    async def go():
        r_text = await agent.chat("Hello text only", session_id="route-1")
        assert r_text == "TEXT_MAIN"
        assert len(main_gw.calls) == 1 and len(vis_gw.calls) == 0

        img = tmp_path / "dot.png"
        Image.new("RGB", (64, 64), (255, 0, 0)).save(img, format="PNG")
        r_vis = await agent.chat(f"What color is {img} ?", session_id="route-1")
        assert r_vis == "VISION_HELPER"
        assert len(vis_gw.calls) == 1

    asyncio.run(go())


def test_p2_complex_capability_vs_safety_fallback_and_usage_calibration(tmp_path):
    prov = _StubProvider("flaky-vis", supports_vision=True)
    agent = (
        Agent(provider=prov)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["view_image"])
    )
    orch = agent._chat_orchestrator
    img_msgs = [
        {"role": "user", "content": [{"type": "text", "text": "describe"}, {"type": "image_url", "image_url": {"url": _frame_data_url((10, 10, 10))}, "_image_name": "x.png"}]}
    ]

    # 1. Safety error BEFORE vision ever succeeded must NOT silently strip and bypass moderation.
    async def safety_fail(_m, _t, _k):
        raise ProviderEndpointError("blocked", status_code=400, body_snippet="content_filter safety screening")

    agent.gateway = _StubGateway(safety_fail)
    try:
        asyncio.run(orch._call_gateway_with_vision_fallback(
            llm_messages=img_msgs, all_tools=None, use_stream=False, on_token=None, on_event=None, session_id="fb-1"
        ))
        raise AssertionError("Expected safety error to propagate before vision succeeded")
    except ProviderEndpointError:
        pass
    assert orch._vision_rejected is False

    # 2. After vision succeeds once, a safety error strips single request WITHOUT latching vision off.
    state = {"n": 0}

    async def ok_then_safety(m, _t, _k):
        state["n"] += 1
        if state["n"] == 1:
            return NormalizedMessage(role="assistant", content="seen", usage={"prompt_tokens": 500})
        if state["n"] == 2:
            raise ProviderEndpointError("blocked", status_code=400, body_snippet="content_filter safety screening")
        assert isinstance(m[0]["content"], str) and "unavailable" in m[0]["content"]
        return NormalizedMessage(role="assistant", content="stripped_once")

    agent.gateway = _StubGateway(ok_then_safety)
    r1 = asyncio.run(orch._call_gateway_with_vision_fallback(
        llm_messages=img_msgs, all_tools=None, use_stream=False, on_token=None, on_event=None, session_id="fb-1"
    ))
    assert r1.content == "seen" and orch._vision_succeeded is True
    r2 = asyncio.run(orch._call_gateway_with_vision_fallback(
        llm_messages=img_msgs, all_tools=None, use_stream=False, on_token=None, on_event=None, session_id="fb-1"
    ))
    assert r2.content == "stripped_once"
    assert orch._vision_rejected is False

    # 3. Capability error latches _vision_rejected=True and retries with stripped text.
    async def cap_fail_then_ok(m, _t, _k):
        if isinstance(m[0]["content"], list):
            raise ProviderEndpointError("bad req", status_code=400, body_snippet="Model does not support image input")
        return NormalizedMessage(role="assistant", content="text_fallback_ok")

    agent.gateway = _StubGateway(cap_fail_then_ok)
    r3 = asyncio.run(orch._call_gateway_with_vision_fallback(
        llm_messages=img_msgs, all_tools=None, use_stream=False, on_token=None, on_event=None, session_id="fb-1"
    ))
    assert r3.content == "text_fallback_ok"
    assert orch._vision_rejected is True
    assert agent._is_vision_enabled() is False


def test_p2_complex_record_usage_calibrates_image_scale_delta_pair(tmp_path):
    prov = _StubProvider("cal-vis", supports_vision=True)
    agent = (
        Agent(provider=prov)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["view_image"])
    )
    adapter = agent.context_engine._get_experiment_adapter()
    text_msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]
    _ctx, view_t = asyncio.run(adapter.prepare_messages(text_msgs, session_id="cal-1"))
    adapter.record_usage("cal-1", view_t, actual_prompt_tokens=200)

    img_msgs = text_msgs + [{
        "role": "user",
        "content": [
            {"type": "text", "text": "now image"},
            {"type": "image_url", "image_url": {"url": _frame_data_url((50, 90, 130), size=(512, 512))}, "_image_name": "p.png"},
        ],
    }]
    _ctx, view_i = asyncio.run(adapter.prepare_messages(img_msgs, session_id="cal-1"))
    # Simulate provider billing +100 tokens for an image estimated at ~170..1000 tokens
    adapter.record_usage("cal-1", view_i, actual_prompt_tokens=300)
    sctx = adapter._sessions["cal-1"]
    assert sctx.manager.actual_prompt_tokens == 300
    assert sctx.manager.counter.image_scale <= 1.0


def test_p2_complex_evicted_view_image_advances_epoch_and_keeps_visual_summary(tmp_path):
    prov = _StubProvider("ep-vis", supports_vision=True)
    agent = (
        Agent(provider=prov)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["view_image"])
    )
    adapter = agent.context_engine._get_experiment_adapter()
    img = tmp_path / "page.png"
    Image.new("RGB", (64, 64), (10, 120, 200)).save(img, format="PNG")

    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "Inspect page.png"}]
    asyncio.run(adapter.prepare_messages(msgs, session_id="ep-1"))

    # Execute view_image through ChatOrchestrator._execute_single_tool so ToolContext binds cleanly.
    from logicore.agent.session import AgentSession
    sess = agent.get_session("ep-1")
    sess.messages = list(msgs)
    sess.add_message({"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": {"path": str(img)}}}]})
    res = asyncio.run(agent._chat_orchestrator._execute_single_tool(
        "view_image", {"path": str(img)}, "c1", sess, "ep-1", {}, {}
    ))
    assert res["success"] is True
    assert res.get("images")
    _ctx, view = asyncio.run(adapter.prepare_messages(sess.messages, session_id="ep-1"))
    sctx = adapter._sessions["ep-1"]
    tool_hist = [m for m in sctx.manager.history if m.get("role") == "tool"]
    assert len(tool_hist) == 1
    assert tool_hist[0]["_meta"]["images"]
    assert sctx.manager.state.visual.frames[-1]["source"] == "view_image"

    # Evict image pixels -> advances FileTracker epoch and leaves VisualMemory frame summary.
    assert sctx.manager.clear_strategy.clear_images(tool_hist[0]) is True
    assert sctx.manager.files.eviction_epoch(str(img.resolve())) >= 1
    _ctx2, view2 = asyncio.run(adapter.prepare_messages(sess.messages, session_id="ep-1"))
    evicted_tool_msgs = [m for m in view2 if m.get("role") == "tool"]
    assert "F1" in str(evicted_tool_msgs[0]["content"])
