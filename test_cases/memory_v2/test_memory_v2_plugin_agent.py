"""Phase 5: PersistentMemory plugin + Agent wiring + deprecated shim."""

from __future__ import annotations

import asyncio
import warnings
from datetime import datetime

import pytest

from logicore import Agent
from logicore.memory import PersistentMemory, PersistentMemoryConfig
from logicore.runtime.hooks.types import HookContext, HookPoint

from ._fakes import DummyProvider, ScriptedWorkerProvider


def _agent(tmp_path, **kw):
    mem = kw.pop("memory", None)
    agent = (
        Agent(provider=DummyProvider())
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
    )
    if mem is not None:
        agent.use(mem)
    return agent


def _seed_entry(mem, slug="style"):
    mem.ensure_started()
    from logicore.memory.types import (
        MemoryDomain, MemoryKind, MemoryMetadata, MemoryType,
    )
    md = MemoryMetadata(
        name=slug, description="Formal structured communication style",
        type=MemoryType.USER, domain=MemoryDomain.PREFERENCES, kind=MemoryKind.GUIDELINE,
        index_summary="Communication Style: Formal, structured headings",
    )
    with mem.store.locked("global"):
        mem.store.write_entry("global", md, "User prefers formal structured headings in all answers.", slug=slug)
        mem.store.rebuild_index("global")
    return md


def test_opt_in_zero_overhead_without_attach(tmp_path):
    agent = _agent(tmp_path)
    assert "read_memory" not in agent.tool_executor.get_registered_tool_names()
    hook_names = [h.name for h in agent._chat_orchestrator._hook_system.get_hooks(HookPoint.AFTER_TURN)]
    assert "persistent_memory_after_turn" not in hook_names
    assert getattr(agent, "_memory", None) is None
    assert getattr(agent, "_persistent_memory_index", None) is None


def test_use_attaches_tool_hook_and_frozen_index(tmp_path):
    cfg = PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    mem = PersistentMemory(cfg)
    _seed_entry(mem)

    agent = _agent(tmp_path)
    assert agent.use(mem) is agent  # fluent
    assert "read_memory" in agent.tool_executor.get_registered_tool_names()
    names = [t.get("function", {}).get("name") for t in agent.internal_tools]
    assert "read_memory" in names
    hook_names = [h.name for h in agent._chat_orchestrator._hook_system.get_hooks(HookPoint.AFTER_TURN)]
    assert "persistent_memory_after_turn" in hook_names
    assert agent._memory is mem
    assert "Communication Style" in agent.default_system_message

    # Frozen: a later rebuild (tool/skill registration) keeps exactly one copy.
    agent._rebuild_system_prompt_with_tools()
    assert agent.default_system_message.count("Persistent Memory Index") == 1
    mem.close()


def test_use_attaches_memory_fluent(tmp_path):
    cfg = PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    mem = PersistentMemory(cfg)
    _seed_entry(mem)
    agent = (
        Agent(provider=DummyProvider())
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
        .use(mem)
    )
    assert agent._memory is mem
    assert "read_memory" in agent.tool_executor.get_registered_tool_names()
    assert "Communication Style" in agent.default_system_message
    mem.close()


def test_mid_session_attach_does_not_error(tmp_path):
    cfg = PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    mem = PersistentMemory(cfg)
    _seed_entry(mem)
    agent = _agent(tmp_path)
    session = agent.get_session("s1")  # session already exists before attach
    agent.use(mem)  # decision: allowed, one-time prefix update
    assert "Communication Style" in agent.default_system_message
    assert "Communication Style" in session.messages[0]["content"]
    assert agent.default_system_message.count("Persistent Memory Index") == 1
    mem.close()


def test_unuse_detaches_everything(tmp_path):
    cfg = PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    mem = PersistentMemory(cfg)
    _seed_entry(mem)
    agent = _agent(tmp_path)
    agent.use(mem)
    agent.unuse(mem)
    assert "read_memory" not in agent.tool_executor.get_registered_tool_names()
    names = [t.get("function", {}).get("name") for t in agent.internal_tools]
    assert "read_memory" not in names
    hook_names = [h.name for h in agent._chat_orchestrator._hook_system.get_hooks(HookPoint.AFTER_TURN)]
    assert "persistent_memory_after_turn" not in hook_names
    assert agent._memory is None
    assert "Persistent Memory Index" not in agent.default_system_message
    assert mem.attached is False
    assert mem.health()["running"] is False


def test_after_turn_capture_checkpoint_flush(tmp_path):
    provider = ScriptedWorkerProvider()
    cfg = PersistentMemoryConfig(
        scope="global", global_dir=str(tmp_path / "m"), worker_provider=provider,
        checkpoint_salient_turns=1, drain_timeout=5.0, retry_base_delay=0.05,
    )
    mem = PersistentMemory(cfg)
    agent = _agent(tmp_path)
    agent.use(mem)

    async def run():
        ctx = HookContext(
            hook_point=HookPoint.AFTER_TURN,
            messages=[
                {"role": "system", "content": "sys"},
                {"role": "user", "content": (
                    "Please remember our worker uses Ollama Nemotron locally "
                    "on port 11434 and never cloud models for extraction."
                )},
                {"role": "assistant", "content": (
                    "Understood, local Nemotron on 11434 for extraction only. "
                    "I will remember that configuration going forward."
                )},
            ],
            session_id="sess-1", turn_number=1,
        )
        await mem._after_turn_hook(ctx)

    asyncio.run(run())
    assert mem._worker.wait_drained(timeout=5)
    assert len(mem.store.list_entry_paths("global")) == 1
    assert provider.calls == 1
    mem.close()


def test_after_turn_trivial_turns_buffered_then_dropped(tmp_path):
    provider = ScriptedWorkerProvider()
    cfg = PersistentMemoryConfig(
        scope="global", global_dir=str(tmp_path / "m"), worker_provider=provider,
        checkpoint_salient_turns=10, drain_timeout=5.0,
    )
    mem = PersistentMemory(cfg)
    agent = _agent(tmp_path)
    agent.use(mem)

    async def run():
        ctx = HookContext(
            hook_point=HookPoint.AFTER_TURN,
            messages=[
                {"role": "user", "content": "ok thanks"},
                {"role": "assistant", "content": "Anytime! Glad that worked out nicely for you there."},
            ],
            session_id="sess-2", turn_number=1,
        )
        await mem._after_turn_hook(ctx)

    asyncio.run(run())
    mem.flush(timeout=2)
    assert provider.calls == 0  # gate dropped it: zero LLM calls
    mem.close()


def test_health_and_stats_shape(tmp_path):
    mem = PersistentMemory(PersistentMemoryConfig(
        scope="global", global_dir=str(tmp_path / "m"), worker_provider=None))
    health = mem.health()
    for key in ("running", "queue_depth", "circuit_open", "total_extractions",
                "total_rollups", "failed_jobs", "last_error", "active_index_lines"):
        assert key in health
    mem.close()


def test_cleanup_closes_plugin(tmp_path):
    cfg = PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    mem = PersistentMemory(cfg)
    agent = _agent(tmp_path)
    agent.use(mem)

    async def run():
        await agent.cleanup()

    asyncio.run(run())
    assert mem.health()["running"] is False
    assert agent._plugins == []


def test_basic_agent_memory_delegation(tmp_path):
    from logicore import BasicAgent

    cfg = PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    mem = PersistentMemory(cfg)
    _seed_entry(mem)
    wrapper = (
        BasicAgent(name="B", provider=DummyProvider())
        .configure_permissions(workspace_root=str(tmp_path))
        .use(mem)
    )
    assert wrapper.memory is mem
    assert "Communication Style" in wrapper._agent.default_system_message
    wrapper.unuse(mem)
    assert wrapper.memory is None
    assert "read_memory" not in wrapper._agent.tool_executor.get_registered_tool_names()


def test_memorymanager_shim_delegates_and_warns(tmp_path):
    from logicore.memory.manager import MemoryManager

    provider = ScriptedWorkerProvider()
    with pytest.warns(DeprecationWarning):
        mm = MemoryManager(memory_dir=str(tmp_path / "m"), llm_provider=provider, llm_model="fake")
    assert isinstance(mm._plugin, PersistentMemory)

    async def run():
        await mm.start()
        msgs = [{"role": "user", "content": "hello there friend"}]
        out = await mm.inject_context(msgs, user_input="hello there friend", use_llm_selection=True)
        assert provider.calls == 0  # v2 inject_context: ZERO LLM calls
        await mm.submit_for_extraction([
            {"role": "user", "content": (
                "Remember we use Ollama Nemotron on port 11434 locally for the "
                "background memory worker in this project always."
            )},
            {"role": "assistant", "content": (
                "Confirmed, local Nemotron extraction on 11434 only, no cloud. "
                "I will keep using that setup going forward."
            )},
        ], session_id="legacy")
        assert mm.flush() is True or mm._plugin._worker.wait_drained(timeout=5)
        await mm.stop()

    asyncio.run(run())
    assert provider.calls >= 1  # extraction went through the one v2 engine
    assert mm.store is not None
    assert mm.get_stats()["deprecated"] is True
