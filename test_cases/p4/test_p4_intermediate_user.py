"""P4 Intermediate tests: write_file_chunked, url_fetch spill-and-page, memory tools, and parallel independence guarantees."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from logicore.agent.parallel_batcher import execute_batch_parallel, partition_call_batches
from logicore.runtime.context.experiment.config import Config as ExpConfig
from logicore.runtime.context.experiment.state.working_state import WorkingState
from logicore.runtime.context.experiment.storage.session_store import SessionStore
from logicore.tools.base import ToolContext, reset_tool_context, set_tool_context
from logicore.tools.filesystem import WriteFileChunkedTool, set_workspace_root
from logicore.tools.memory import (
    MarkMilestoneTool,
    ReadHistoryTool,
    SaveNoteTool,
    SearchHistoryTool,
    UpdatePlanTool,
)
from logicore.tools.web import UrlFetchTool


class _FakeChunkLLM:
    def __init__(self, handler):
        self._handler = handler
        self.supports_streaming = False

    def chat(self, messages, tools=None, **kwargs):
        content, finish = self._handler(messages)
        return SimpleNamespace(message={"content": content}, finish_reason=finish)


class TestWriteFileChunked:
    def test_parallel_chunked_write_continuations_and_overlap_stitch(self, tmp_path):
        set_workspace_root(str(tmp_path))
        calls_lock = threading.Lock()
        call_counts = {}
        active = {"n": 0, "max": 0}

        def handler(messages):
            user = messages[1]["content"]
            is_cont = len(messages) >= 4
            key = "s1" if "section 1 of 2" in user else "s2"
            with calls_lock:
                call_counts[key] = call_counts.get(key, 0) + 1
                active["n"] += 1
                active["max"] = max(active["max"], active["n"])
            try:
                time.sleep(0.05)
                if key == "s1" and not is_cont:
                    return "def alpha():\n    value_marker = 'OVERLAP_SEAM_1234567890'", "length"
                if key == "s1" and is_cont:
                    return "value_marker = 'OVERLAP_SEAM_1234567890'\n    return value_marker\n", "stop"
                return "```python\ndef beta():\n    return alpha() + '_ok'\n```\n", "stop"
            finally:
                with calls_lock:
                    active["n"] -= 1

        try:
            target = str(tmp_path / "mod.py")
            tool = WriteFileChunkedTool(llm_factory=lambda: (_FakeChunkLLM(handler), False))
            res = tool.run(
                file_path=target,
                contract="Define alpha() and beta().",
                sections=[
                    {"title": "Alpha", "instructions": "Implement alpha"},
                    {"title": "Beta", "instructions": "Implement beta"},
                ],
                parallel=True,
                max_workers=2,
            )
            assert res.ok, res.text
            assert active["max"] >= 2, "Sections did not execute concurrently"
            assert res.meta["chunked"] is True and res.meta["sections"] == 2
            content = (tmp_path / "mod.py").read_text(encoding="utf-8")
            assert "```" not in content
            assert content.count("OVERLAP_SEAM_1234567890") == 1, "Overlap seam not stitched"
            assert "SYNTAX WARNING" not in res.text
        finally:
            set_workspace_root(None)

    def test_chunked_write_syntax_warning_and_atomic_abort_on_error(self, tmp_path):
        set_workspace_root(str(tmp_path))
        try:
            # Syntax warning for broken Python
            bad_py = str(tmp_path / "bad.py")
            tool_bad = WriteFileChunkedTool(
                llm_factory=lambda: (_FakeChunkLLM(lambda _m: ("def broken(\n", "stop")), False)
            )
            res_warn = tool_bad.run(file_path=bad_py, sections=[{"title": "One", "instructions": "write"}])
            assert res_warn.ok and "SYNTAX WARNING (python)" in res_warn.text

            # Negative: failing section aborts atomically leaving existing file untouched
            existing = tmp_path / "keep.py"
            existing.write_text("ORIGINAL = True\n", encoding="utf-8")

            def flaky(messages):
                if "section 2 of 2" in messages[1]["content"]:
                    raise RuntimeError("boom")
                return "NEW = True\n", "stop"

            tool_fail = WriteFileChunkedTool(llm_factory=lambda: (_FakeChunkLLM(flaky), False))
            res_fail = tool_fail.run(
                file_path=str(existing),
                sections=[
                    {"title": "A", "instructions": "a"},
                    {"title": "B", "instructions": "b"},
                ],
                overwrite=True,
            )
            assert not res_fail.ok and "aborted" in res_fail.text.lower()
            assert existing.read_text(encoding="utf-8") == "ORIGINAL = True\n"

            # Negative: missing llm_factory fails cleanly
            res_nofac = WriteFileChunkedTool().run(
                file_path=str(tmp_path / "x.py"),
                sections=[{"title": "A", "instructions": "a"}],
            )
            assert not res_nofac.ok and "llm_factory" in res_nofac.text
        finally:
            set_workspace_root(None)


class TestUrlFetchSpillAndPage:
    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://127.0.0.1:8080/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost/secret",
            "file:///etc/passwd",
        ],
    )
    def test_ssrf_blocked(self, bad_url):
        res = UrlFetchTool().run(url=bad_url)
        assert not res.ok

    def test_spill_and_pagination(self, tmp_path):
        store = SessionStore(ExpConfig(home=str(tmp_path / "session")))
        store.new_session()
        long_text = "".join(f"Paragraph {i} contains marker_{i}. " * 10 for i in range(60))
        ctx = ToolContext(session_id="s1", session_store=store)
        tok = set_tool_context(ctx)
        try:
            with patch("logicore.tools.web.fetch_page_content", return_value=long_text):
                p1 = UrlFetchTool().run(url="https://example.com/report", offset_chars=0, limit_chars=500)
                assert p1.ok
                assert p1.meta["spill"] and os.path.exists(p1.meta["spill"])
                assert "next: offset_chars=500" in p1.text
                p2 = UrlFetchTool().run(url="https://example.com/report", offset_chars=500, limit_chars=500)
                assert p2.ok and p2.meta["offset_chars"] == 500
                p_end = UrlFetchTool().run(url="https://example.com/report", offset_chars=len(long_text) + 10, limit_chars=500)
                assert p_end.ok and "past end" in p_end.text
        finally:
            reset_tool_context(tok)


import os  # noqa: E402


class TestCompactionProofMemoryTools:
    def test_plan_milestone_note_and_history_lifecycle(self, tmp_path):
        cfg = ExpConfig(home=str(tmp_path / "mem"), max_plan_chars=1000, max_note_chars=120, max_notes_chars=200, max_tool_chars=3000)
        store = SessionStore(cfg)
        store.new_session()
        store.append_transcript({"role": "user", "content": "Remember budget cap is $42,500 USD."})
        store.append_transcript({"role": "assistant", "content": "Acknowledged budget cap $42,500 USD."})
        store.append_transcript({"role": "user", "content": "Now summarize phase milestones."})
        state = WorkingState(cfg)
        state.set_goal_for_turn("Track quarterly review")

        tok = set_tool_context(ToolContext(
            session_id="mem1",
            session_store=store,
            extras={"cfg": cfg, "working_state": state, "turn_start_seq": 3},
        ))
        try:
            up = UpdatePlanTool().run(plan="- [ ] Gather Q1 filings\n- [ ] Verify totals")
            assert up.ok and "2 milestone" in up.text

            # Negative: missing mark_status
            assert not UpdatePlanTool().run(mark_id="m1").ok
            # Negative: invalid milestone id
            assert not MarkMilestoneTool().run(mark_id="m99", mark_status="completed").ok

            mm = MarkMilestoneTool().run(mark_id="m1", mark_status="completed", evidence="filings read")
            assert mm.ok and "1 pending" in mm.text

            # Note save + overflow archival into episodic store
            n1 = SaveNoteTool().run(key="budget", content="Cap is $42,500 USD")
            assert n1.ok
            n2 = SaveNoteTool().run(key="ticker_a", content="A" * 110)
            assert n2.ok
            n3 = SaveNoteTool().run(key="ticker_b", content="B" * 110)
            assert n3.ok and "archived" in n3.text

            # Search history recovers both archived note and pre-turn transcript
            sh = SearchHistoryTool().run(query="42,500")
            assert sh.ok and "42,500" in sh.text
            assert not SearchHistoryTool().run(query="   ").ok

            # Read history + pagination + negative invalid start_turn
            rh = ReadHistoryTool().run(start_turn="T1", limit=2)
            assert rh.ok and "T1-T2" in rh.text
            assert not ReadHistoryTool().run(start_turn="abc").ok
        finally:
            reset_tool_context(tok)

    def test_memory_tools_fail_cleanly_without_context(self):
        assert not UpdatePlanTool().run(plan="- [ ] x").ok
        assert not SaveNoteTool().run(key="k", content="v").ok
        assert not SearchHistoryTool().run(query="x").ok
        assert not ReadHistoryTool().run(start_turn=1).ok


class TestParallelBatchingIndependence:
    def test_four_read_search_url_web_tools_batch_concurrently_only_when_independent(self):
        calls = [
            {"function": {"name": "read_file", "arguments": {"file_path": "a.py"}}},
            {"function": {"name": "search_files", "arguments": {"pattern": "TODO"}}},
            {"function": {"name": "url_fetch", "arguments": {"url": "https://a.example"}}},
            {"function": {"name": "web_search", "arguments": {"user_input": "python 3.13"}}},
        ]
        batches = partition_call_batches(calls)
        assert len(batches) == 1 and batches[0][0] is True and len(batches[0][1]) == 4

        # Dependent write between reads MUST split into 3 sequential batches
        dep_calls = [
            {"function": {"name": "read_file", "arguments": {"file_path": "a.py"}}},
            {"function": {"name": "write_file", "arguments": {"file_path": "a.py", "content": "x"}}},
            {"function": {"name": "read_file", "arguments": {"file_path": "a.py"}}},
        ]
        dep_batches = partition_call_batches(dep_calls)
        assert [b[0] for b in dep_batches] == [True, False, True]
        assert [len(b[1]) for b in dep_batches] == [1, 1, 1]

        # Duplicate identical keys MUST split sequentially
        dup_calls = [
            {"function": {"name": "web_search", "arguments": {"user_input": "same query"}}},
            {"function": {"name": "web_search", "arguments": {"user_input": "same query"}}},
        ]
        dup_batches = partition_call_batches(dup_calls)
        assert len(dup_batches) == 2

        # Approval-required calls MUST serialize
        app_batches = partition_call_batches(
            calls,
            approval_checker=lambda name, _args: name in {"url_fetch", "web_search"},
        )
        assert app_batches[0][0] is True and len(app_batches[0][1]) == 2  # read_file + search_files
        assert app_batches[1][0] is False  # url_fetch serialized
        assert app_batches[2][0] is False  # web_search serialized

    def test_execute_batch_parallel_runs_concurrently_and_isolates_errors(self):
        barrier = threading.Barrier(4, timeout=2.0)

        async def run_one(item):
            def _work():
                barrier.wait()
                if item == "fail":
                    raise ValueError("isolated failure")
                return {"success": True, "content": f"ok:{item}"}
            return await asyncio.to_thread(_work)

        results = asyncio.run(execute_batch_parallel(["read", "search", "url", "fail"], run_one, max_workers=4))
        assert results[0]["success"] and results[0]["content"] == "ok:read"
        assert results[1]["success"] and results[1]["content"] == "ok:search"
        assert results[2]["success"] and results[2]["content"] == "ok:url"
        assert not results[3]["success"] and "isolated failure" in results[3]["error"]
