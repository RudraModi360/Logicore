"""Real-world beginner user scenarios for Logicore Phase P1.

Covers Indic-aware token counting, separated text/visual/temporal memory
snapshots, and MaintainPass telemetry basics.
"""

from __future__ import annotations

from types import SimpleNamespace as NS

from logicore.runtime.context.experiment.config import Config
from logicore.runtime.context.experiment.context.manager import ContextManager
from logicore.runtime.context.experiment.context.telemetry import MaintainPass
from logicore.runtime.context.experiment.context.token_counter import TokenCounter
from logicore.runtime.context.experiment.state.file_tracker import FileTracker
from logicore.runtime.context.experiment.state.working_state import WorkingState
from logicore.runtime.context.experiment.storage.session_store import SessionStore
from logicore.runtime.context.experiment.utilities.text import extract_think


def test_p1_beginner_indic_token_density_higher_than_ascii():
    counter = TokenCounter()
    ascii_tok = counter.text("hello world today")
    indic_tok = counter.text("नमस्ते दुनिया आज कैसे")
    assert indic_tok > ascii_tok * 2


def test_p1_beginner_extract_think_splits_inline_and_unclosed_blocks():
    visible, thought = extract_think("<think>step 1</think>Final answer.")
    assert visible == "Final answer."
    assert thought == "step 1"

    vis2, th2 = extract_think("prefix <think>running out")
    assert vis2 == "prefix"
    assert th2 == "running out"


def test_p1_beginner_memory_snapshot_separates_text_visual_temporal(tmp_path):
    cfg = Config(num_ctx=32768, home=str(tmp_path), verbose=False, show_context=False, save_transcripts=False)
    store = SessionStore(cfg)
    store.dir = str(tmp_path / "sess")
    files = FileTracker()
    state = WorkingState(cfg)
    mgr = ContextManager(cfg, TokenCounter(), NS(supports_vision=False), files, state, store, [])

    state.notes["budget"] = "$42"
    state.visual.record_frame(source="view_image", step=1, path="attachments/a.png", sha="a" * 16, width=640, height=480)
    mgr.add({"role": "user", "content": "hi"})

    snap = mgr.memory_snapshot()
    assert set(snap.keys()) == {"text", "visual", "temporal"}
    assert snap["text"]["history_messages"] == 1
    assert snap["text"]["notes"] == 1
    assert snap["visual"]["frames"] == 1
    assert snap["visual"]["vision_enabled"] is False
    assert snap["temporal"]["telemetry_passes"] == 0


def test_p1_beginner_maintain_pass_telemetry_distinguishes_actions():
    p = MaintainPass(
        tokens_before=20000, limit=25000, trigger=18000, clear_target=15000,
        window=32000, reserve_out=4096, tools=2000,
    )
    p.masked(3, 20000, 14000)
    p.compressed(6, 4, 14000, 9000, summary_chars=500, llm=True)
    d = p.to_dict()
    assert len(d["actions"]) == 2
    assert d["actions"][0]["kind"] == "mask"
    assert d["actions"][1]["kind"] == "compress"
    assert MaintainPass.from_dict(d).tokens_before == 20000
