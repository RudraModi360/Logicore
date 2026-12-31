"""Real-world intermediate user scenarios for Logicore Phase P3.

Covers:
  - SemanticLoopGuard: duplicate warn/block/stop, cross-spelling aliases, line coverage
    (`turn_ranges`), eviction-epoch invalidation, real bash mutation tracking + freshness
    staleness + partial mutation, period 2-4 oscillation (and no false positive for
    parallel calls in one turn), mutation-surviving `result_ledger`, `image_views_exact`,
    block expiry, benign exit-1 exemption, and `read_file_offset_hint`.
  - ReadFileTool bypassing `[FILE_READ_CACHED]` after eviction epoch bump.
  - ParallelBatcher: real concurrent overlap, key-collision splitting, approval-required
    serialization, mutation splitting, exception isolation, and original-order preservation.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from logicore.agent.parallel_batcher import (
    compute_tool_caps,
    execute_batch_parallel,
    partition_call_batches,
)
from logicore.agent.semantic_loop_guard import SemanticLoopGuard, detect_oscillation
from logicore.runtime.context.experiment.state.file_tracker import FileTracker
from logicore.runtime.context.experiment.state.working_state import WorkingState
from logicore.runtime.context.experiment.config import Config
from logicore.tools.base import ToolContext, reset_tool_context, set_tool_context
from logicore.tools.filesystem import ReadFileTool


def _make_call(name: str, args: dict, call_id: str = "c1") -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}


def _guard_for(tmp_path: Path):
    cfg = Config()
    files = FileTracker()
    state = WorkingState(cfg)
    guard = SemanticLoopGuard(
        warn_at=3,
        stop_at=5,
        read_default_lines=450,
        workspace_root=str(tmp_path),
        file_tracker=files,
        working_state=state,
    )
    return guard, files, state


# ---------------------------------------------------------------------------
# 1. SemanticLoopGuard
# ---------------------------------------------------------------------------

def test_duplicate_warn_block_stop_and_cross_spelling_dedup(tmp_path: Path):
    f = tmp_path / "app.py"
    f.write_text("\n".join(f"line {i}" for i in range(1, 21)), encoding="utf-8")
    guard, _files, _state = _guard_for(tmp_path)

    # 1st read OK
    t1 = guard.begin_batch()
    it1 = guard.prescreen_call(_make_call("read_file", {"file_path": "app.py"}), cap=4000, read_cap=8000, total_calls=1)
    assert it1.pre_blocked is False
    o1 = guard.finalize_call_outcome(it1, {"success": True, "content": f.read_text()}, turn_id=t1, step_number=1)
    assert o1.ok and not o1.blocked and "duplicate warning" not in o1.text

    # 2nd read (different alias `path`) -> duplicate warning
    t2 = guard.begin_batch()
    it2 = guard.prescreen_call(_make_call("read_file", {"path": "app.py"}), cap=4000, read_cap=8000, total_calls=1)
    assert it2.pre_blocked is False
    o2 = guard.finalize_call_outcome(it2, {"success": True, "content": f.read_text()}, turn_id=t2, step_number=2)
    assert o2.ok and not o2.blocked and "duplicate warning" in o2.text

    # 3rd read -> pre-blocked!
    t3 = guard.begin_batch()
    it3 = guard.prescreen_call(_make_call("read_file", {"file_path": "app.py"}), cap=4000, read_cap=8000, total_calls=1)
    assert it3.pre_blocked is True
    o3 = guard.finalize_call_outcome(it3, None, turn_id=t3, step_number=3)
    assert not o3.ok and o3.blocked and "[loop-guard BLOCKED]" in o3.text


def test_distinct_line_ranges_allowed_and_eviction_epoch_clears_block(tmp_path: Path):
    f = tmp_path / "big.py"
    f.write_text("\n".join(f"line {i}" for i in range(1, 101)), encoding="utf-8")
    guard, files, _state = _guard_for(tmp_path)

    # Read 1-30, then 31-60 -> both allowed with zero warning
    t1 = guard.begin_batch()
    it1 = guard.prescreen_call(_make_call("read_file", {"file_path": "big.py", "start_line": 1, "end_line": 30}), cap=4000, read_cap=8000, total_calls=1)
    o1 = guard.finalize_call_outcome(it1, {"success": True, "content": "chunk1"}, turn_id=t1, step_number=1)
    assert o1.ok and "duplicate warning" not in o1.text

    t2 = guard.begin_batch()
    it2 = guard.prescreen_call(_make_call("read_file", {"file_path": "big.py", "start_line": 31, "end_line": 60}), cap=4000, read_cap=8000, total_calls=1)
    o2 = guard.finalize_call_outcome(it2, {"success": True, "content": "chunk2"}, turn_id=t2, step_number=2)
    assert o2.ok and "duplicate warning" not in o2.text

    # Re-reading subset 10-20 via bash sed IS coverage-redundant
    t3 = guard.begin_batch()
    it3 = guard.prescreen_call(_make_call("bash", {"command": "sed -n 10,20p big.py"}), cap=4000, read_cap=8000, total_calls=1)
    assert it3.coverage_redundant is True

    # Block 1-30, then bump eviction epoch -> re-read allowed again!
    t4 = guard.begin_batch()
    it4 = guard.prescreen_call(_make_call("read_file", {"file_path": "big.py", "start_line": 1, "end_line": 30}), cap=4000, read_cap=8000, total_calls=1)
    guard.finalize_call_outcome(it4, {"success": True, "content": "chunk1"}, turn_id=t4, step_number=4)
    t5 = guard.begin_batch()
    it5 = guard.prescreen_call(_make_call("read_file", {"file_path": "big.py", "start_line": 1, "end_line": 30}), cap=4000, read_cap=8000, total_calls=1)
    assert it5.pre_blocked is True

    files.bump_eviction(str(f))
    t6 = guard.begin_batch()
    it6 = guard.prescreen_call(_make_call("read_file", {"file_path": "big.py", "start_line": 1, "end_line": 30}), cap=4000, read_cap=8000, total_calls=1)
    assert it6.pre_blocked is False

    # Offset hint when omitting start_line/end_line on partially read file
    hint = guard._read_file_offset_hint("read_file", {"file_path": "big.py"})
    assert "start_line=61" in hint


def test_read_file_tool_bypasses_cached_stub_after_eviction(tmp_path: Path):
    f = tmp_path / "memo.txt"
    f.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    tool = ReadFileTool()
    files = FileTracker()
    tok = set_tool_context(ToolContext(workspace_root=str(tmp_path), file_tracker=files))
    try:
        r1 = tool.run(file_path=str(f), start_line=1, end_line=2)
        assert r1.ok and "alpha" in r1.text
        r2 = tool.run(file_path=str(f), start_line=1, end_line=2)
        assert r2.ok and "[FILE_READ_CACHED]" in r2.text
        files.bump_eviction(str(f))
        r3 = tool.run(file_path=str(f), start_line=1, end_line=2)
        assert r3.ok and "alpha" in r3.text and "[FILE_READ_CACHED]" not in r3.text
    finally:
        reset_tool_context(tok)


def test_bash_real_and_partial_mutation_updates_file_tracker_and_clears_loop(tmp_path: Path):
    f = tmp_path / "notes.txt"
    f.write_text("v1\n", encoding="utf-8")
    guard, files, state = _guard_for(tmp_path)

    # Read notes.txt twice so next repeat would be blocked
    for step in (1, 2):
        t = guard.begin_batch()
        it = guard.prescreen_call(_make_call("read_file", {"file_path": "notes.txt"}), cap=4000, read_cap=8000, total_calls=1)
        guard.finalize_call_outcome(it, {"success": True, "content": "v1\n"}, turn_id=t, step_number=step)

    # Mutate via bash AND exit non-zero (partial mutation)
    t3 = guard.begin_batch()
    it_m = guard.prescreen_call(_make_call("bash", {"command": "echo v2 > notes.txt && false"}), cap=4000, read_cap=8000, total_calls=1)
    f.write_text("v2 changed\n", encoding="utf-8")
    om = guard.finalize_call_outcome(it_m, {"success": False, "error": "exit 1"}, turn_id=t3, step_number=3)
    assert om.real_file_mutated is True
    assert om.step_outcome == "partial"
    assert files.get(str(f)) is not None

    # After mutation, re-reading notes.txt is allowed again!
    t4 = guard.begin_batch()
    it4 = guard.prescreen_call(_make_call("read_file", {"file_path": "notes.txt"}), cap=4000, read_cap=8000, total_calls=1)
    assert it4.pre_blocked is False
    assert state.step_ledger[-1]["outcome"] == "partial"


def test_oscillation_detection_and_parallel_same_turn_safe():
    # Parallel calls inside ONE turn (same turn_id=1) must NOT flag oscillation
    one_turn = [("k1", 0, "d1", 1, True), ("k2", 0, "d2", 1, True)] * 3
    assert detect_oscillation(one_turn) == (1, 0)

    # Alternating A -> B across distinct turns IS detected as period-2, 3 cycles
    multi_turn = [
        ("k1", 0, "d1", 1, True),
        ("k2", 0, "d2", 2, True),
        ("k1", 0, "d1", 3, True),
        ("k2", 0, "d2", 4, True),
        ("k1", 0, "d1", 5, True),
        ("k2", 0, "d2", 6, True),
    ]
    assert detect_oscillation(multi_turn) == (3, 2)


def test_result_ledger_survives_mutations_and_image_eviction_guard(tmp_path: Path):
    guard, files, _state = _guard_for(tmp_path)
    img = tmp_path / "shot.png"
    img.write_bytes(b"PNG-FAKE-BYTES-123")

    # 5 distinct commands returning the exact same error trigger terminal_ledger
    for idx in range(5):
        t = guard.begin_batch()
        it = guard.prescreen_call(_make_call("bash", {"command": f"run_variant_{idx}.sh"}), cap=4000, read_cap=8000, total_calls=1)
        out = guard.finalize_call_outcome(it, {"success": False, "error": "PermissionError: denied"}, turn_id=t, step_number=idx + 1)
    kind, reason, attempts = guard.terminal_trigger()
    assert kind == "terminal_ledger"
    assert "same error" in reason
    assert len(attempts) >= 3

    # Reset and verify image_views_exact survives clear_images() epoch bumps
    guard.reset_for_pivot()
    for view_idx in range(1, 6):
        files.bump_eviction(str(img))  # simulates clear_images() every step
        t = guard.begin_batch()
        it = guard.prescreen_call(_make_call("view_image", {"path": "shot.png"}), cap=4000, read_cap=8000, total_calls=1)
        if view_idx < 5:
            assert it.pre_blocked is False
            out = guard.finalize_call_outcome(
                it,
                {"success": True, "content": "viewed", "images": [{"path": "attachments/a.png"}]},
                turn_id=t,
                step_number=view_idx,
            )
            if view_idx == 4:
                assert "duplicate warning" in out.text
        else:
            assert it.pre_blocked is True and it.pre_reason == "image_eviction_loop"
            out = guard.finalize_call_outcome(it, None, turn_id=t, step_number=view_idx)
            assert not out.ok and out.blocked and out.images == []


def test_benign_exit1_exempt_and_block_expiry(tmp_path: Path):
    f = tmp_path / "code.py"
    f.write_text("hello\n", encoding="utf-8")
    guard, _files, _state = _guard_for(tmp_path)

    # Benign exit-1 searches don't count as empty/failure repeats in target_digest
    for idx in range(3):
        t = guard.begin_batch()
        it = guard.prescreen_call(_make_call("bash", {"command": f"rg nope_{idx} code.py"}), cap=4000, read_cap=8000, total_calls=1)
        out = guard.finalize_call_outcome(
            it,
            {"success": True, "content": "(no matches)", "meta": {"benign_exit1": True}},
            turn_id=t,
            step_number=idx + 1,
        )
        assert out.step_outcome == "done-negative"
        assert not out.blocked

    # Block expiry after 8 turns allows retrying
    it_blk = guard.prescreen_call(_make_call("read_file", {"file_path": "code.py"}), cap=4000, read_cap=8000, total_calls=1)
    guard.tracker["blocked_keys"][(it_blk.key, it_blk.epoch)] = 1
    guard.tracker["turn"] = 1
    assert guard.prescreen_call(_make_call("read_file", {"file_path": "code.py"}), cap=4000, read_cap=8000, total_calls=1).pre_blocked is True
    guard.tracker["turn"] = 12  # > 8 turns later
    assert guard.prescreen_call(_make_call("read_file", {"file_path": "code.py"}), cap=4000, read_cap=8000, total_calls=1).pre_blocked is False


# ---------------------------------------------------------------------------
# 2. ParallelBatcher
# ---------------------------------------------------------------------------

def test_partition_batches_mixed_posix_powershell_approvals_and_duplicates():
    calls = [
        _make_call("read_file", {"file_path": "a.py"}, "1"),
        _make_call("bash", {"command": "Get-Content b.py"}, "2"),
        _make_call("search_text", {"keyword": "foo"}, "3"),
        _make_call("read_file", {"file_path": "a.py"}, "4"),  # duplicate key splits!
        _make_call("web_search", {"query": "python"}, "5"),  # needs approval -> sequential!
        _make_call("write_file", {"file_path": "c.py", "content": "x"}, "6"),
        _make_call("list_files", {"directory": "."}, "7"),
        _make_call("bash", {"command": "ls src"}, "8"),
    ]
    batches = partition_call_batches(
        calls,
        approval_checker=lambda name, _args: name == "web_search",
    )
    assert [(par, [c["id"] for c in b]) for par, b in batches] == [
        (True, ["1", "2", "3"]),
        (True, ["4"]),
        (False, ["5"]),
        (False, ["6"]),
        (True, ["7", "8"]),
    ]

    cap, read_cap = compute_tool_caps(4, prompt_limit=32000, max_tool_chars=24000)
    assert 800 <= cap <= read_cap <= 24000


def test_execute_batch_parallel_runs_concurrently_and_isolates_exceptions():
    async def _run():
        active = {"n": 0, "peak": 0}

        async def _worker(item):
            active["n"] += 1
            active["peak"] = max(active["peak"], active["n"])
            try:
                await asyncio.sleep(0.05)
                if item == "boom":
                    raise ValueError("worker crashed")
                return {"success": True, "content": f"ok:{item}"}
            finally:
                active["n"] -= 1

        t0 = time.monotonic()
        res = await execute_batch_parallel(["a", "boom", "c", "d"], _worker, max_workers=4)
        elapsed = time.monotonic() - t0
        return res, active["peak"], elapsed

    res, peak, elapsed = asyncio.run(_run())
    assert peak >= 2
    assert elapsed < 0.18  # 4 x 0.05s ran in parallel, not 0.20s+
    assert res[0]["content"] == "ok:a"
    assert res[1]["success"] is False and "worker crashed" in res[1]["error"]
    assert res[2]["content"] == "ok:c"
    assert res[3]["content"] == "ok:d"
