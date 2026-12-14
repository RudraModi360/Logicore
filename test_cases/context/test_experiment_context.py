"""Experiment context engine (logicore.runtime.context.experiment) tests.

Covers:
- adapter seam used by ChatOrchestrator (prepare/hints/token estimator),
- Logicore system prompt preserved as the experiment view base prompt,
- vision content-parts passthrough (backlog B1 guard),
- forced compaction through the maintain() pipeline with a stub gateway,
- legacy fallback when experiment prepare fails,
- gateway stream helpers (heartbeat + idle timeout, no silent truncation),
- OpenAI gateway streaming usage/finish_reason capture.
"""

import asyncio
import queue
import threading
import time
from types import SimpleNamespace as NS

import pytest

from logicore.gateway.base import (
    NormalizedMessage,
    StreamIdleTimeout,
    _async_iter_stream,
    _queue_stream,
)
from logicore.gateway.openai_gateway import OpenAIGateway
from logicore.runtime.context.compat import ContextEngineAdapter
from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter


READ_FILE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "read a file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
}


class FakeGateway:
    async def chat(self, messages, tools=None, max_tokens=None):
        return NormalizedMessage(
            role="assistant",
            content=(
                "## Objective\nbe concise\n\n## Constraints & preferences\nnone\n\n"
                "## Progress\ncompleted earlier turns\n\n## Key findings\n"
                "big tool outputs existed\n\n## Open items & next step\ncontinue\n\n"
                "## Dead ends\nnone"
            ),
            tool_calls=[],
            usage={"prompt_tokens": 42, "completion_tokens": 7},
        )

    async def chat_stream(self, messages, tools=None, on_token=None, on_event=None, max_tokens=None):
        return await self.chat(messages, tools, max_tokens)


def _fake_agent(window=8192, save_transcripts=None):
    agent = NS(
        gateway=FakeGateway(),
        model_name="test-model",
        model_profile=NS(context_length=window),
        workspace_root=None,
    )
    if save_transcripts is not None:
        agent.save_transcripts = save_transcripts
    return agent


def _run(coro):
    return asyncio.run(coro)


# ── Adapter seam ─────────────────────────────────────────────────────────────


def test_adapter_preserves_system_hints_and_image_parts():
    adapter = ExperimentContextAdapter(agent=_fake_agent(), legacy_engine=None, mode="experiment")
    adapter.set_tool_schemas([READ_FILE_SCHEMA])
    msgs = [
        {"role": "system", "content": "LOGICORE SYSTEM PROMPT"},
        {"role": "user", "content": "hello"},
    ]

    async def go():
        _ctx, view = await adapter.prepare_messages(msgs, session_id="s1")
        assert "LOGICORE SYSTEM PROMPT" in str(view[0]["content"])
        adapter.inject_hint(msgs, "remember hint XYZ")
        msgs.append({"role": "assistant", "content": "hi"})
        msgs.append({
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
            ],
        })
        _ctx, view = await adapter.prepare_messages(msgs, session_id="s1")
        assert any(isinstance(m.get("content"), list) for m in view), "image parts must survive prepare"
        assert any("hint XYZ" in str(m.get("content")) for m in view), "hint must reach the view"
        adapter.remove_hint(msgs, "remember hint XYZ")
        _ctx, view = await adapter.prepare_messages(msgs, session_id="s1")
        assert not any("hint XYZ" in str(m.get("content")) for m in view)

    _run(go())


def test_adapter_tool_result_sync_and_dedupe_meta():
    adapter = ExperimentContextAdapter(agent=_fake_agent(32768), legacy_engine=None, mode="experiment")
    adapter.set_tool_schemas([READ_FILE_SCHEMA])
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "read it"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {"name": "read_file", "arguments": '{"path": "/tmp/x.py"}'},
            }],
        },
        {"role": "tool", "name": "read_file", "content": "file-body", "tool_call_id": "call_1"},
    ]

    async def go():
        _ctx, view = await adapter.prepare_messages(msgs, session_id="s2")
        tool_msgs = [m for m in view if m.get("role") == "tool"]
        assert tool_msgs and tool_msgs[0]["content"] == "file-body"
        assert tool_msgs[0].get("tool_call_id") == "call_1"
        assert tool_msgs[0].get("name") == "read_file"
        # Wire hygiene: nonstandard experiment keys must not reach endpoints.
        assert "tool_name" not in tool_msgs[0]
        assert all("tool_call_ids" not in m for m in view)

    _run(go())


def test_adapter_forces_compaction_on_small_window():
    adapter = ExperimentContextAdapter(agent=_fake_agent(8192), legacy_engine=None, mode="experiment")
    adapter.set_tool_schemas([READ_FILE_SCHEMA])
    msgs = [{"role": "system", "content": "SYS"}]
    for i in range(6):
        # Unique payloads/paths: identical ones would (correctly) be dedupe-stubbed.
        big = f"turn-{i}-unique-" + "x" * 6000
        msgs.append({"role": "user", "content": f"turn {i} do the thing"})
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": f"c{i}",
                "type": "function",
                "function": {"name": "read_file", "arguments": {"path": f"/tmp/x{i}.py"}},
            }],
        })
        msgs.append({"role": "tool", "name": "read_file", "content": big, "tool_call_id": f"c{i}"})
        msgs.append({"role": "assistant", "content": f"done {i}"})

    async def go():
        _ctx, view = await adapter.prepare_messages(msgs, session_id="s3")
        sctx = adapter._sessions["s3"]
        # The pipeline must have reacted: rolled into the summary, folded
        # history, or masked/cleared at least one bulky tool output.
        masked = any(
            (m.get("_meta") or {}).get("cleared") or (m.get("_meta") or {}).get("stubbed")
            for m in sctx.manager.history
        )
        assert sctx.manager.state.summary or len(sctx.manager.history) < len(msgs) - 1 or masked

    _run(go())


def test_adapter_falls_back_to_legacy_on_failure(monkeypatch):
    class Legacy:
        async def prepare_messages(self, messages, session_id="default"):
            return ("legacy-result", list(messages))

    adapter = ExperimentContextAdapter(agent=_fake_agent(), legacy_engine=Legacy(), mode="experiment")

    def boom(*a, **kw):
        raise RuntimeError("synthetic explosion")

    monkeypatch.setattr(adapter, "_prepare_sync", boom)

    async def go():
        result, view = await adapter.prepare_messages(
            [{"role": "user", "content": "x"}], session_id="s4"
        )
        assert result == "legacy-result"

    _run(go())


def test_compat_adapter_delegates_experiment_mode():
    agent = _fake_agent()
    agent.context_mode = "experiment"
    agent.context_resolved_policy = None
    compat = ContextEngineAdapter(agent=agent, legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]

    async def go():
        _ctx, view = await compat.prepare_messages(msgs, session_id="s5")
        assert view and view[0]["role"] == "system"
        # Token estimator surface used by orchestrator/PromptAssembler.
        assert compat.token_estimator.count_messages_tokens(view) > 0
        assert compat.token_estimator.count_tokens("hello world") > 0

    _run(go())


def test_default_context_mode_is_experiment():
    import inspect

    from logicore.agent import base as agent_base

    source = inspect.getsource(agent_base.Agent.__init__)
    assert 'context_mode or "experiment"' in source


# ── save_transcripts flag ────────────────────────────────────────────────────


def _cleanup_session(adapter, session_id):
    import shutil

    sctx = adapter._sessions.get(session_id)
    if sctx is not None and sctx.manager is not None:
        shutil.rmtree(sctx.manager.store.dir, ignore_errors=True)


def test_transcripts_off_by_default_no_files(monkeypatch):
    import os

    monkeypatch.delenv("LOGICORE_SAVE_TRANSCRIPTS", raising=False)
    adapter = ExperimentContextAdapter(agent=_fake_agent(), legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hello"}]
    try:
        async def go():
            _ctx, view = await adapter.prepare_messages(msgs, session_id="tx-off")
            return view

        view = _run(go())
        sctx = adapter._sessions["tx-off"]
        store_dir = sctx.manager.store.dir
        assert not os.path.exists(os.path.join(store_dir, "transcript.jsonl"))
        assert not os.path.exists(os.path.join(store_dir, "debug"))
        # Sequence numbers still advance in memory (manager.add relies on them).
        assert (sctx.manager.history[0].get("_meta") or {}).get("seq") is not None
        assert sctx.cfg.save_transcripts is False
    finally:
        _cleanup_session(adapter, "tx-off")


def test_transcripts_on_writes_wire_and_state_dumps(monkeypatch):
    import json
    import os

    monkeypatch.delenv("LOGICORE_SAVE_TRANSCRIPTS", raising=False)
    adapter = ExperimentContextAdapter(
        agent=_fake_agent(save_transcripts=True), legacy_engine=None, mode="experiment"
    )
    adapter.set_tool_schemas([READ_FILE_SCHEMA])
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hello"}]
    try:
        async def go():
            _ctx, view = await adapter.prepare_messages(msgs, session_id="tx-on")
            return view

        view = _run(go())
        sctx = adapter._sessions["tx-on"]
        store_dir = sctx.manager.store.dir
        transcript = os.path.join(store_dir, "transcript.jsonl")
        assert os.path.exists(transcript) and os.path.getsize(transcript) > 0
        dump_path = os.path.join(store_dir, "debug", "prepare_0001.json")
        assert os.path.exists(dump_path)
        dump = json.loads(open(dump_path).read())
        assert dump["session_id"] == "tx-on"
        assert [m["role"] for m in dump["messages"]] == [m["role"] for m in view]
        assert dump["messages"][0]["content"] == view[0]["content"]
        assert "state" in dump and "files" in dump and "manager_history" in dump
        assert dump["manager_history"], "manager history snapshot must be kept"
    finally:
        _cleanup_session(adapter, "tx-on")


def test_transcripts_env_var_overrides_agent_false(monkeypatch):
    import os

    monkeypatch.setenv("LOGICORE_SAVE_TRANSCRIPTS", "1")
    adapter = ExperimentContextAdapter(
        agent=_fake_agent(save_transcripts=False), legacy_engine=None, mode="experiment"
    )
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hello"}]
    try:
        async def go():
            await adapter.prepare_messages(msgs, session_id="tx-env")

        _run(go())
        sctx = adapter._sessions["tx-env"]
        assert sctx.cfg.save_transcripts is True
        assert os.path.exists(os.path.join(sctx.manager.store.dir, "transcript.jsonl"))
    finally:
        _cleanup_session(adapter, "tx-env")


def test_summarizer_calls_captured_when_transcripts_on(monkeypatch):
    import glob
    import json
    import os

    monkeypatch.delenv("LOGICORE_SAVE_TRANSCRIPTS", raising=False)
    adapter = ExperimentContextAdapter(
        agent=_fake_agent(8192, save_transcripts=True), legacy_engine=None, mode="experiment"
    )
    adapter.set_tool_schemas([READ_FILE_SCHEMA])
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "start"}]
    try:
        async def go():
            await adapter.prepare_messages(msgs, session_id="tx-sum")
            # Force the compact+summarize path on the next prepare by
            # tightening the live budget ratios (BudgetPolicy reads cfg
            # fields dynamically on every limits() call).
            cfg = adapter._sessions["tx-sum"].manager.cfg
            cfg.trigger_ratio = 0.05
            cfg.clear_target_ratio = 0.05
            cfg.keep_ratio = 0.05
            for i in range(6):
                msgs.append({"role": "user", "content": f"turn {i} do the thing"})
                msgs.append({
                    "role": "assistant", "content": "",
                    "tool_calls": [{
                        "id": f"c{i}", "type": "function",
                        "function": {"name": "read_file", "arguments": {"path": f"/tmp/x{i}.py"}},
                    }],
                })
                msgs.append({"role": "tool", "name": "read_file",
                             "content": f"turn-{i}-unique-" + "x" * 6000, "tool_call_id": f"c{i}"})
                msgs.append({"role": "assistant", "content": f"done {i}"})
            await adapter.prepare_messages(msgs, session_id="tx-sum")

        _run(go())
        sctx = adapter._sessions["tx-sum"]
        captures = glob.glob(os.path.join(sctx.manager.store.dir, "debug", "summarizer_*.json"))
        assert captures, "summarizer gateway calls must be captured when transcripts are on"
        data = json.loads(open(captures[0]).read())
        first_system = str(data["request"]["messages"][0].get("content"))
        assert "working memory" in first_system
        assert "response" in data and data["response"]["content"]
    finally:
        _cleanup_session(adapter, "tx-sum")


def test_transcripts_home_is_inside_workspace(monkeypatch, tmp_path):
    import os

    monkeypatch.delenv("LOGICORE_SAVE_TRANSCRIPTS", raising=False)
    agent = _fake_agent(save_transcripts=True)
    agent.workspace_root = str(tmp_path)
    adapter = ExperimentContextAdapter(agent=agent, legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hello"}]

    async def go():
        await adapter.prepare_messages(msgs, session_id="tx-ws")

    _run(go())
    sctx = adapter._sessions["tx-ws"]
    expected_root = str(tmp_path / "context_experiment" / "sessions" / "tx-ws")
    assert sctx.manager.store.dir == expected_root
    assert os.path.exists(os.path.join(expected_root, "transcript.jsonl"))
    assert os.path.exists(os.path.join(expected_root, "debug", "prepare_0001.json"))


def test_walkthrough_prompt_is_ephemeral_not_persisted(monkeypatch):
    monkeypatch.delenv("LOGICORE_SAVE_TRANSCRIPTS", raising=False)
    adapter = ExperimentContextAdapter(agent=_fake_agent(), legacy_engine=None, mode="experiment")
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "real task"},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": (
            "Task execution is complete! Please review your execution details "
            "below and generate a 'Walkthrough Summary'.\n\nExecution Records:\n[tool] bash"
        )},
    ]
    try:
        async def go():
            _c, view1 = await adapter.prepare_messages(msgs, session_id="tx-walk")
            _c, view2 = await adapter.prepare_messages(msgs, session_id="tx-walk")
            return view1, view2

        view1, view2 = _run(go())
        # Present for the walkthrough call itself…
        assert any("Walkthrough Summary" in str(m.get("content")) for m in view1)
        # …but not persisted into manager history or later views.
        sctx = adapter._sessions["tx-walk"]
        assert not any("Walkthrough Summary" in str(m.get("content")) for m in sctx.manager.history)
        assert not any("Walkthrough Summary" in str(m.get("content")) for m in view2)
    finally:
        _cleanup_session(adapter, "tx-walk")


def test_freshness_marks_externally_edited_read_stale(tmp_path):
    target = tmp_path / "game.py"
    target.write_text("print('v1')\n" * 20)
    adapter = ExperimentContextAdapter(agent=_fake_agent(32768), legacy_engine=None, mode="experiment")
    adapter.set_tool_schemas([READ_FILE_SCHEMA])
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "read the file"},
        {
            "role": "assistant", "content": "",
            "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "read_file", "arguments": {"path": str(target)}},
            }],
        },
        {"role": "tool", "name": "read_file", "content": "print('v1')\n" * 20, "tool_call_id": "c1"},
    ]
    try:
        async def go():
            _c, view1 = await adapter.prepare_messages(msgs, session_id="tx-fresh")
            # External edit (different length => different version stamp).
            target.write_text("print('v2-changed')\n" * 25)
            _c, view2 = await adapter.prepare_messages(msgs, session_id="tx-fresh")
            return view1, view2

        _view1, view2 = _run(go())
        sctx = adapter._sessions["tx-fresh"]
        assert sctx.manager.files.records, "adapter must populate FileTracker from tool results"
        tool_contents = [str(m.get("content")) for m in view2 if m.get("role") == "tool"]
        assert tool_contents and "STALE" in tool_contents[0]
    finally:
        _cleanup_session(adapter, "tx-fresh")


def test_tool_envelope_failure_marks_meta_not_ok():
    adapter = ExperimentContextAdapter(agent=_fake_agent(32768), legacy_engine=None, mode="experiment")
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "run it"},
        {
            "role": "assistant", "content": "",
            "tool_calls": [{
                "id": "c9", "type": "function",
                "function": {"name": "bash", "arguments": {"command": "python3 missing.py"}},
            }],
        },
        {"role": "tool", "name": "bash",
         "content": '{"tool": "bash", "success": false, "error": "Command failed (Exit Code 2)"}',
         "tool_call_id": "c9"},
    ]
    try:
        async def go():
            await adapter.prepare_messages(msgs, session_id="tx-env-ok")

        _run(go())
        sctx = adapter._sessions["tx-env-ok"]
        tool_msgs = [m for m in sctx.manager.history if m.get("role") == "tool"]
        assert tool_msgs
        meta = tool_msgs[0].get("_meta") or {}
        assert meta.get("ok") is False
        assert meta.get("success") is False
    finally:
        _cleanup_session(adapter, "tx-env-ok")


def test_tiny_history_never_invokes_summarizer(monkeypatch, tmp_path):
    import glob
    import os

    monkeypatch.delenv("LOGICORE_SAVE_TRANSCRIPTS", raising=False)
    # Huge fixed overhead vs tiny window: without the guard/floor this
    # 2-message history sits permanently "over trigger".
    adapter = ExperimentContextAdapter(
        agent=_fake_agent(8192, save_transcripts=True), legacy_engine=None, mode="experiment"
    )
    msgs = [
        {"role": "system", "content": "SYS-PROMPT-" + "y" * 20000},
        {"role": "user", "content": "hi"},
    ]
    try:
        async def go():
            _c, view = await adapter.prepare_messages(msgs, session_id="tx-tiny")
            return view

        view = _run(go())
        sctx = adapter._sessions["tx-tiny"]
        assert glob.glob(os.path.join(sctx.manager.store.dir, "debug", "summarizer_*.json")) == []
        assert any(m.get("role") == "user" and m.get("content") == "hi" for m in view)
        # Window floor raised the effective num_ctx above the configured 8192.
        assert sctx.manager.cfg.num_ctx > 8192
    finally:
        _cleanup_session(adapter, "tx-tiny")


def test_validate_path_resolves_symlinked_workspace(tmp_path):
    import os

    from logicore.tools.filesystem import set_workspace_root, validate_path

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    os.symlink(real_dir, link_dir)
    set_workspace_root(str(link_dir))
    try:
        ok, err = validate_path(str(link_dir / "game.py"))
        assert ok, err
    finally:
        set_workspace_root(None)


def test_tool_output_validation_hook_tolerates_string_args():
    # Regression from the silly-game run: raw model arguments arrive as a
    # JSON string; the hook used to crash with "'str' object has no attribute 'get'".
    from logicore.agent.builtin_hooks import tool_output_validation_hook
    from logicore.runtime.hooks.types import HookContext, HookPoint

    ctx = HookContext(
        hook_point=HookPoint.AFTER_TOOL_EXECUTION,
        tool_name="create_file",
        tool_args='{"file_path": "silly_game.py", "content": "print(1)"}',
        tool_result={"success": True, "content": "File created successfully"},
    )
    result = _run(tool_output_validation_hook(ctx))
    assert result is not None  # no exception; CONTINUE or MODIFY both fine


def test_chat_without_session_id_reuses_single_default_session(tmp_path, monkeypatch):
    """Regression: chat() used to mint default-<uuid> per call, so every turn
    became a new session/folder and history was silently dropped."""
    import json
    import os

    monkeypatch.delenv("LOGICORE_SAVE_TRANSCRIPTS", raising=False)
    from types import SimpleNamespace as _NS

    from logicore.agent.base import Agent
    from logicore.providers.base import LLMProvider

    counter = {"n": 0}

    class _Completions:
        def create(self, **kw):
            counter["n"] += 1
            msg = _NS(content=f"reply-{counter['n']}", tool_calls=None)
            return _NS(
                choices=[_NS(message=msg, finish_reason="stop")],
                usage=_NS(prompt_tokens=10, completion_tokens=2, total_tokens=12,
                          prompt_tokens_details=None, completion_tokens_details=None),
            )

    class _FakeProvider(LLMProvider):
        provider_name = "openai"

        def __init__(self):
            self._model = "fake-model"
            self.client = _NS(chat=_NS(completions=_Completions()))
            self.setup_model_profile({"context_length": 32768})

        def get_model_name(self):
            return self._model

    agent = Agent(
        provider=_FakeProvider(),
        workspace_root=str(tmp_path),
        save_transcripts=True,
    )

    async def go():
        await agent.chat("first-turn-alpha")
        await agent.chat("second-turn-beta")

    _run(go())

    # Exactly one Logicore session, the stable default.
    assert list(agent.sessions.keys()) == ["default"]
    session = agent.sessions["default"]
    user_texts = [str(m.get("content")) for m in session.messages if m.get("role") == "user"]
    assert any("first-turn-alpha" in t for t in user_texts)
    assert any("second-turn-beta" in t for t in user_texts)

    # Exactly one experiment context session + transcript folder.
    adapter = agent.context_engine._get_experiment_adapter()
    assert list(adapter._sessions.keys()) == ["default"]
    sessions_root = tmp_path / "context_experiment" / "sessions"
    session_dirs = [p for p in sessions_root.iterdir() if p.is_dir()]
    assert [p.name for p in session_dirs] == ["default"]
    transcript_text = (session_dirs[0] / "transcript.jsonl").read_text()
    assert "first-turn-alpha" in transcript_text
    assert "second-turn-beta" in transcript_text
    # And it is a single transcript sequence (no per-turn resets).
    seqs = [json.loads(l)["seq"] for l in transcript_text.splitlines() if l.strip()]
    assert seqs == sorted(seqs) and len(seqs) >= 2


def test_no_per_call_session_minting_in_entry_points():
    import inspect

    from logicore.agent.base import Agent

    for fn in (Agent.chat, Agent.stream_run):
        src = inspect.getsource(fn)
        assert 'f"default-' not in src
        assert '"default"' in src


def test_budget_ratios_account_for_fixed_overhead():
    # Black-hole run regression: 45k-char system + 10k-token schemas put even
    # turn 1 over trigger, so maintain()/summarizer fired every call.
    adapter = ExperimentContextAdapter(agent=_fake_agent(32768), legacy_engine=None, mode="experiment")
    adapter.set_tool_schemas([READ_FILE_SCHEMA])
    big_system = "SYS-" + "y" * 30000
    msgs = [{"role": "system", "content": big_system}, {"role": "user", "content": "hi"}]
    try:
        async def go():
            await adapter.prepare_messages(msgs, session_id="tx-budget")

        _run(go())
        sctx = adapter._sessions["tx-budget"]
        sys_tokens = sctx.manager.counter.text(big_system)
        lim = sctx.manager.limits()
        assert lim.trigger > sys_tokens, "trigger must sit above fixed system overhead"
        assert lim.clear_target > sys_tokens
        assert lim.prompt_limit > sys_tokens + 4000
    finally:
        _cleanup_session(adapter, "tx-budget")


def test_spill_aliases_rewritten_to_absolute_paths_and_harness_notes_present(tmp_path):
    import os

    adapter = ExperimentContextAdapter(agent=_fake_agent(32768), legacy_engine=None, mode="experiment")
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "first"}]
    try:
        async def go():
            await adapter.prepare_messages(msgs, session_id="tx-spill")
            sctx = adapter._sessions["tx-spill"]
            spill_file = os.path.join(sctx.manager.store.spill_dir, "probe_spill.txt")
            with open(spill_file, "w") as fh:
                fh.write("full copy")
            msgs.append({"role": "user", "content": "details in spill/probe_spill.txt please"})
            _c, view = await adapter.prepare_messages(msgs, session_id="tx-spill")
            return view, spill_file

        view, spill_file = _run(go())
        contents = [str(m.get("content")) for m in view]
        assert any(spill_file in c for c in contents), "spill alias must become an absolute path"
        assert sum("TEXT-ONLY HARNESS NOTES" in c for c in contents) == 1
        assert "cannot view images" in view[0]["content"]
        assert "Do not re-read unchanged files" in view[0]["content"]
    finally:
        _cleanup_session(adapter, "tx-spill")


def test_string_tool_arguments_do_not_crash_turn(tmp_path, monkeypatch):
    """Regression: provider emits arguments as JSON string "{}" for read_file.

    Pre-execution consumers (tool guardrails) assumed a dict and crashed the
    whole turn with "'str' object has no attribute 'get'" before the tool
    ever ran. The turn must now complete with a clean tool error delivered
    back to the model.
    """
    from types import SimpleNamespace as _NS

    from logicore.agent.base import Agent
    from logicore.providers.base import LLMProvider

    counter = {"n": 0}

    class _Completions:
        def create(self, **kw):
            counter["n"] += 1
            if counter["n"] == 1:
                tc = _NS(id="call_1", type="function",
                         function=_NS(name="read_file", arguments="{}"))
                msg = _NS(content="reading now", tool_calls=[tc])
                finish = "tool_calls"
            else:
                msg = _NS(content=f"done reply {counter['n']}", tool_calls=None)
                finish = "stop"
            return _NS(
                choices=[_NS(message=msg, finish_reason=finish)],
                usage=_NS(prompt_tokens=10, completion_tokens=2, total_tokens=12,
                          prompt_tokens_details=None, completion_tokens_details=None),
            )

    class _FakeProvider(LLMProvider):
        provider_name = "openai"

        def __init__(self):
            self._model = "fake-model"
            self.client = _NS(chat=_NS(completions=_Completions()))
            self.setup_model_profile({"context_length": 32768})

        def get_model_name(self):
            return self._model

    agent = Agent(provider=_FakeProvider(), workspace_root=str(tmp_path))
    agent.set_auto_approve_all(True)

    async def go():
        return await agent.chat("read something", generate_walkthrough=False)

    result = _run(go())
    assert "'str' object has no attribute 'get'" not in str(result)
    assert "Error during execution" not in str(result)
    session = agent.sessions["default"]
    tool_msgs = [m for m in session.messages if m.get("role") == "tool"]
    assert tool_msgs, "the failed read_file call must still produce a tool reply"
    assert "file_path" in str(tool_msgs[0].get("content"))


def test_agent_save_transcripts_param_defaults_false():
    import inspect

    from logicore.agent.base import Agent

    param = inspect.signature(Agent.__init__).parameters["save_transcripts"]
    assert param.default is False


# ── Gateway stream helpers ───────────────────────────────────────────────────


def test_queue_stream_heartbeat_and_idle_timeout():
    async def go():
        events = []
        q: queue.Queue = queue.Queue()

        def worker():
            q.put(("chunk", 1))
            time.sleep(0.12)
            q.put(("chunk", 2))
            q.put(("done", None))

        threading.Thread(target=worker, daemon=True).start()
        got = []
        async for _t, data in _queue_stream(q, events.append, idle_timeout=2, heartbeat_interval=0.05):
            got.append(data)
        assert got == [1, 2]

        q2: queue.Queue = queue.Queue()
        with pytest.raises(StreamIdleTimeout):
            async for _ in _queue_stream(q2, None, idle_timeout=0.2, heartbeat_interval=0.05):
                pass

        q3: queue.Queue = queue.Queue()
        q3.put(("error", ValueError("boom")))
        with pytest.raises(ValueError):
            async for _ in _queue_stream(q3, None, idle_timeout=2, heartbeat_interval=0.05):
                pass

    _run(go())


def test_async_iter_stream_idle_timeout():
    async def go():
        async def hang():
            yield "a"
            await asyncio.sleep(5)
            yield "b"

        with pytest.raises(StreamIdleTimeout):
            async for _ in _async_iter_stream(hang(), None, idle_timeout=0.2, heartbeat_interval=0.05):
                pass

    _run(go())


def test_openai_gateway_stream_usage_and_finish_reason():
    def chunk(content=None, finish=None, usage=None, reasoning=None):
        delta = NS(content=content, reasoning_content=reasoning, tool_calls=None)
        return NS(choices=[NS(delta=delta, finish_reason=finish)], usage=usage)

    class FakeCompletions:
        def create(self, **kw):
            usage = NS(
                prompt_tokens=11,
                completion_tokens=4,
                total_tokens=15,
                prompt_tokens_details=NS(cached_tokens=3, cache_write_tokens=None, reasoning_tokens=None),
                completion_tokens_details=None,
            )
            yield chunk(reasoning="thinking...")
            yield chunk(content="Hel")
            yield chunk(content="lo", finish="stop")
            yield NS(choices=[], usage=usage)

    provider = NS(
        get_model_name=lambda: "fake-model",
        provider_name="openai",
        client=NS(chat=NS(completions=FakeCompletions())),
        _is_ollama=False,
        debug=False,
    )
    gw = OpenAIGateway(provider)

    async def go():
        toks, evs = [], []
        resp = await gw.chat_stream(
            [{"role": "user", "content": "hi"}], tools=None,
            on_token=toks.append, on_event=evs.append,
        )
        assert resp.content == "Hello"
        assert resp.finish_reason == "stop"
        assert resp.usage and resp.usage["prompt_tokens"] == 11
        assert "reasoning" in [e["type"] for e in evs]

    _run(go())
