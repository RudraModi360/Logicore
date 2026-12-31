"""Real-world intermediate user scenarios for Logicore Phase P1.

Covers VisualMemory keyframe prioritization, pixel-first image clearing with
eviction epoch advancement, SessionStore content-addressed traversal-safe
attachments, Unicode/Indic search tokenization, and FileTracker VFS hook.
"""

from __future__ import annotations

from logicore.runtime.context.experiment.config import Config
from logicore.runtime.context.experiment.context.strategies.clear import OutputClearStrategy
from logicore.runtime.context.experiment.context.token_counter import TokenCounter
from logicore.runtime.context.experiment.state.file_tracker import FileTracker
from logicore.runtime.context.experiment.state.visual_memory import VisualMemory
from logicore.runtime.context.experiment.storage.session_store import SessionStore, _compile_query


def test_p1_intermediate_visual_memory_keyframe_prefers_state_change():
    vm = VisualMemory()
    vm.record_frame(source="take_screenshot", step=1, sha="1111" * 4, effect="major_change")
    vm.record_frame(source="take_screenshot", step=2, sha="2222" * 4, effect="no_op")
    vm.record_frame(source="take_screenshot", step=3, sha="3333" * 4, effect="no_op")
    picked = vm.keyframe_shas(budget=2, candidate_shas=["1111" * 4, "2222" * 4, "3333" * 4])
    assert "3333" * 4 in picked  # latest always kept
    assert "1111" * 4 in picked  # real state change survives over duplicate no_op


def test_p1_intermediate_clear_images_drops_pixels_and_bumps_eviction_epoch():
    cleared_keys = []
    strat = OutputClearStrategy(
        emit=lambda *a, **k: None,
        save_full=lambda tag, text, desc=None: "spill/x.txt",
        on_clear_file=cleared_keys.append,
    )
    msg = {
        "role": "tool",
        "tool_name": "view_image",
        "content": "page 1",
        "_meta": {
            "tool": "view_image",
            "path": "/ws/page1.png",
            "images": [{"path": "attachments/abc.png", "width": 800, "height": 600, "est_tokens": 500}],
        },
    }
    assert strat.clear_images(msg) is True
    assert "images" not in msg["_meta"]
    assert msg["_meta"]["image_cleared"] is True
    assert "image cleared" in msg["content"]
    assert "/ws/page1.png" in cleared_keys


def test_p1_intermediate_session_store_attachments_dedup_and_traversal_safe(tmp_path):
    cfg = Config(home=str(tmp_path), show_context=False, save_transcripts=False)
    store = SessionStore(cfg)
    store.dir = str(tmp_path / "sess")
    rel1 = store.save_attachment(b"pngbytes-1", ".png")
    rel2 = store.save_attachment(b"pngbytes-1", ".png")
    assert rel1 == rel2
    assert rel1.startswith("attachments/")
    # Traversal attempt must collapse safely to basename inside attachments_dir
    safe_path = store.attachment_path("../../etc/passwd")
    assert safe_path.startswith(store.attachments_dir)
    url = store.attachment_data_url({"path": rel1, "mime": "image/png"})
    assert url is not None and url.startswith("data:image/png;base64,")


def test_p1_intermediate_session_store_unicode_indic_query_tokens():
    _rx, terms = _compile_query("चालान संख्या ₹4500 कुल")
    assert any("₹4500" in t for t in terms)
    assert any("चालान" in t for t in terms)


def test_p1_intermediate_file_tracker_vfs_version_hook():
    ft = FileTracker()
    versions = {"/vfs/main.py": "v1"}
    ft.vfs_version_fn = lambda p: versions.get(p)
    ft.note_read("/vfs/main.py", 1, 20, 20, "v1")
    assert ft.refresh() == []
    versions["/vfs/main.py"] = "v2"
    changed = ft.refresh()
    assert len(changed) == 1
    assert changed[0][1] == "v2"
    assert ft.get("/vfs/main.py").changed_externally is True
