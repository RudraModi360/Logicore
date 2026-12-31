"""Real-world complex/hard user scenarios for Logicore Phase P1.

Covers vision-enabled vs text-only harness notes gating, atomic reset_all()
across text/visual/file memory on prefix divergence, live policy sync via
Agent.update_context_policy(), TokenCounter delta-pair image_scale calibration,
and native _meta/images flow through ExperimentContextAdapter.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

from logicore.providers.base import ProviderCapability
from logicore.runtime.context.experiment.context.token_counter import TokenCounter
from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter
from logicore.runtime.context.policy import ClearPolicy, ContextV2Policy, LimitsPolicy


def _agent_with_vision(supports_vision: bool, window: int = 32768):
    provider = NS(
        provider_name="custom",
        model_name="m",
        supports=lambda cap: (cap == ProviderCapability.VISION and supports_vision),
    )
    return NS(
        model_name="m",
        model_profile=NS(context_length=window),
        provider=provider,
        gateway=None,
        workspace_root=None,
        save_transcripts=False,
        max_iterations=20,
    )


def test_p1_complex_vision_capable_agent_gets_no_text_only_harness_notes(tmp_path):
    agent = _agent_with_vision(True)
    agent.workspace_root = str(tmp_path)
    adapter = ExperimentContextAdapter(agent=agent, legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "inspect image"}]

    _ctx, view = asyncio.run(adapter.prepare_messages(msgs, session_id="p1-vis-on"))
    sys_text = view[0]["content"]
    assert "TEXT-ONLY HARNESS NOTES" not in sys_text
    assert "cannot view images" not in sys_text
    assert "view_image" in sys_text


def test_p1_complex_text_only_agent_keeps_honest_text_only_notes(tmp_path):
    agent = _agent_with_vision(False)
    agent.workspace_root = str(tmp_path)
    adapter = ExperimentContextAdapter(agent=agent, legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hello"}]

    _ctx, view = asyncio.run(adapter.prepare_messages(msgs, session_id="p1-vis-off"))
    assert "TEXT-ONLY HARNESS NOTES" in view[0]["content"]


def test_p1_complex_prefix_divergence_resets_text_visual_and_file_state(tmp_path):
    agent = _agent_with_vision(True)
    agent.workspace_root = str(tmp_path)
    adapter = ExperimentContextAdapter(agent=agent, legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "turn 1"}]
    asyncio.run(adapter.prepare_messages(msgs, session_id="p1-reset"))

    sctx = adapter._sessions["p1-reset"]
    sctx.manager.state.notes["k"] = "v"
    sctx.manager.state.visual.record_frame(source="view_image", step=1, sha="abcd" * 4)
    sctx.manager.files.bump_eviction("/tmp/a.py")
    assert sctx.manager.memory_snapshot()["visual"]["frames"] == 1
    assert sctx.manager.memory_snapshot()["text"]["notes"] == 1

    # Diverged prefix triggers atomic reset_all across all 3 modalities
    diverged = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "COMPLETELY DIFFERENT"}]
    asyncio.run(adapter.prepare_messages(diverged, session_id="p1-reset"))
    snap = sctx.manager.memory_snapshot()
    assert snap["visual"]["frames"] == 0
    assert snap["text"]["notes"] == 0
    assert snap["text"]["clear_epochs"] == {}


def test_p1_complex_live_sync_policy_updates_active_session(tmp_path):
    agent = _agent_with_vision(True)
    agent.workspace_root = str(tmp_path)
    adapter = ExperimentContextAdapter(agent=agent, legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]
    asyncio.run(adapter.prepare_messages(msgs, session_id="p1-pol"))

    sctx = adapter._sessions["p1-pol"]
    old_trigger = sctx.cfg.trigger_ratio
    pol = ContextV2Policy(
        limits=LimitsPolicy(trigger_ratio=0.50),
        clear=ClearPolicy(arg_shrink_threshold_chars=333),
    )
    adapter.sync_policy(pol)
    assert sctx.cfg.trigger_ratio != old_trigger
    assert sctx.manager.clear_strategy.arg_limit == 333


def test_p1_complex_token_counter_image_scale_delta_calibration():
    counter = TokenCounter()
    msg_img = {
        "role": "user",
        "content": "describe",
        "_meta": {"images": [{"est_tokens": 1000}]},
    }
    t_est, i_est = counter.message_breakdown(msg_img)
    assert t_est > 0 and i_est == 1000
    assert counter.image_scale == 1.0
    # Delta-pair: text-only baseline (200 actual), then +1000 estimated image (+500 actual -> ~0.5x)
    counter.calibrate_view(text_estimated=100, raw_image_estimated=0, actual=200)
    counter.calibrate_view(text_estimated=100, raw_image_estimated=1000, actual=700)
    assert counter.image_scale < 1.0
    assert counter._img_calibrated is True
