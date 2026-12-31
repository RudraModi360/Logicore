"""Regression tests for the Persistent Memory v2 audit findings (1-7)."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

from logicore import Agent
from logicore.memory import PersistentMemory, PersistentMemoryConfig
from logicore.memory.rollup import DualConditionRollup
from logicore.memory.types import (
    MemoryDomain, MemoryKind, MemoryMetadata, MemoryType,
)
from logicore.providers.base import LLMProvider
from logicore.runtime.hooks.types import HookContext, HookPoint

from ._fakes import DummyProvider, ScriptedWorkerProvider

SUBSTANTIVE_USER = (
    "Please remember that our background memory worker must always use local "
    "Ollama Nemotron on port 11434 for extraction, never a cloud model."
)
SUBSTANTIVE_ASSISTANT = (
    "Understood. The preference about local Nemotron on port 11434 is noted "
    "for this project and will be applied going forward."
)


def _global_cfg(tmp_path, provider=None, **over):
    kw = dict(
        scope="global", global_dir=str(tmp_path / "m"),
        worker_provider=provider if provider is not None else None,
        drain_timeout=5.0, retry_base_delay=0.05,
    )
    kw.update(over)
    return PersistentMemoryConfig(**kw)


def _seed(mem, i, *, when, slug=None):
    md = MemoryMetadata(
        name=slug or f"t{i}", description=f"Topic {i} about subject {i}",
        type=MemoryType.PROJECT, domain=MemoryDomain.KNOWLEDGE, kind=MemoryKind.FACT,
        created=when, updated=when, index_summary=f"Topic {i} summary",
    )
    with mem.store.locked("global"):
        path = mem.store.write_entry(
            "global", md, f"Verbatim body number {i} with concrete grounded facts.",
            slug=slug or f"t{i}", touch_updated=False,
        )
        mem.store.rebuild_index("global")
    return path


# --------------------------------------------------------------------- F1

def test_final_no_tool_turn_captured_e2e(tmp_path):
    """Regression (finding 1): a no-tool final reply must still fire
    AFTER_TURN so PersistentMemory captures + enqueues the turn."""
    counter = {"n": 0}

    class _Completions:
        def create(self, **kw):
            counter["n"] += 1
            msg = NS(content=SUBSTANTIVE_ASSISTANT, tool_calls=None)
            return NS(
                choices=[NS(message=msg, finish_reason="stop")],
                usage=NS(prompt_tokens=10, completion_tokens=2, total_tokens=12,
                         prompt_tokens_details=None, completion_tokens_details=None),
            )

    class _FakeProvider(LLMProvider):
        provider_name = "openai"

        def __init__(self):
            self._model = "fake-model"
            self.client = NS(chat=NS(completions=_Completions()))
            self.setup_model_profile({"context_length": 32768})

        def get_model_name(self):
            return self._model

    worker = ScriptedWorkerProvider()
    mem = PersistentMemory(_global_cfg(
        tmp_path, provider=worker, checkpoint_salient_turns=1,
    ))
    agent = (
        Agent(provider=_FakeProvider())
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
        .use(mem)
    )

    async def go():
        out = await agent.chat(SUBSTANTIVE_USER)
        assert SUBSTANTIVE_ASSISTANT[:30] in str(out)
        assert mem._worker.wait_drained(timeout=5)
        await agent.cleanup()

    asyncio.run(go())
    assert counter["n"] >= 1
    assert worker.calls == 1  # exactly one background extraction
    assert len(mem.store.list_entry_paths("global")) == 1
    mem.close()


# --------------------------------------------------------------------- F2

def test_workspace_root_resolution_never_pollutes(tmp_path):
    cfg = PersistentMemoryConfig(
        scope="hybrid", global_dir=str(tmp_path / "g"), worker_provider=None,
    )
    # Inherited from agent workspace -> nested, never the workspace itself.
    assert cfg.workspace_root(str(tmp_path / "ws")) == tmp_path / "ws" / ".logicore" / "memory"
    # Explicit workspace_dir wins verbatim.
    explicit = PersistentMemoryConfig(
        scope="workspace", workspace_dir=str(tmp_path / "explicit"), worker_provider=None,
    )
    assert explicit.workspace_root(str(tmp_path / "ws")) == tmp_path / "explicit"

    mem = PersistentMemory(cfg)
    agent = Agent(provider=DummyProvider()).configure_permissions(workspace_root=str(tmp_path)).configure_tools(tools=[])
    agent.use(mem)
    assert (tmp_path / ".logicore" / "memory" / "entries").is_dir()
    # Project root stays clean of memory-store directories/files.
    assert not (tmp_path / "entries").exists()
    assert not (tmp_path / "ACTIVE_INDEX.md").exists()
    assert not (tmp_path / "queue").exists()
    assert not (tmp_path / "archive").exists()
    mem.close()


# --------------------------------------------------------------------- F3

def test_archive_drilldown_by_mem_id_verbatim_no_touch(tmp_path):
    cfg = _global_cfg(tmp_path, max_active_index_lines=2, retention_days=30)
    mem = PersistentMemory(cfg)
    mem.ensure_started()
    old = datetime.now() - timedelta(days=40)
    for i in range(1, 4):
        _seed(mem, i, when=old)
    asyncio.run(DualConditionRollup(
        mem.store, cfg, llm_caller=ScriptedWorkerProvider().chat,
    ).maybe_rollup("global"))
    archived = mem.store.list_archived_files("global")
    assert len(archived) == 3 and mem.store.list_entry_paths("global") == []

    target = next(p for p in archived if p.name.startswith("mem_001"))
    before = target.read_text()
    got = mem.read_memory(memory_id="mem_001", include_archive=True)
    assert got["found"] is True
    result = got["results"][0]
    assert result["archived"] is True
    assert "Verbatim body number 1" in result["body"]
    # Archived files are immutable: no last_accessed touch rewrite on read.
    assert target.read_text() == before

    excluded = mem.read_memory(memory_id="mem_001", include_archive=False)
    assert excluded["found"] is False
    mem.close()


# --------------------------------------------------------------------- F4

def test_slug_rename_keeps_single_file_and_index_line(tmp_path):
    mem = PersistentMemory(_global_cfg(tmp_path))
    mem.ensure_started()

    def _write(slug, body):
        md = MemoryMetadata(
            name=slug, description="Slug dedup target", type=MemoryType.PROJECT,
            domain=MemoryDomain.KNOWLEDGE, kind=MemoryKind.FACT,
            memory_id="mem_001", index_summary="Slug dedup target entry",
        )
        with mem.store.locked("global"):
            return mem.store.write_entry("global", md, body, slug=slug)

    _write("alpha", "First grounded body for slug rename test here.")
    _write("beta", "Updated grounded body after slug rename here.")
    files = mem.store.list_entry_paths("global")
    assert [p.name for p in files] == ["mem_001_beta.md"]
    with mem.store.locked("global"):
        index = mem.store.rebuild_index("global")
    assert index.count("mem_001") == 1
    mem.close()


# --------------------------------------------------------------------- F5

def test_legacy_migration_imports_once_originals_untouched(tmp_path):
    root = tmp_path / "m"
    root.mkdir()
    (root / "old_style.md").write_text(
        "---\nname: old_style\ndescription: Legacy style pref\ntype: user\n"
        "domain: preferences\nkind: guideline\n---\nLegacy grounded body about formal style.\n"
    )
    (root / "old_proj.md").write_text(
        "---\nname: old_proj\ndescription: Legacy project fact\ntype: project\n---\nLegacy grounded project body facts.\n"
    )
    (root / "MEMORY.md").write_text("# old v1 index\n")
    (root / "junk.md").write_text("no frontmatter here")
    originals = {p.name: p.read_text() for p in root.glob("*.md")}

    cfg = PersistentMemoryConfig(scope="global", global_dir=str(root), worker_provider=None)
    mem = PersistentMemory(cfg)
    mem.ensure_started()
    entries = mem.store.list_entry_paths("global")
    assert len(entries) == 2  # old_style + old_proj; MEMORY.md excluded, junk unparseable
    assert (root / ".migrated_v2").is_file()
    for name, text in originals.items():
        assert (root / name).read_text() == text  # originals untouched
    index = mem.store.read_active_index_file("global")
    assert "Legacy style pref" in index and "MEMORY" not in index
    mem.close()

    # Second attach: marker prevents duplicates.
    mem2 = PersistentMemory(PersistentMemoryConfig(
        scope="global", global_dir=str(root), worker_provider=None))
    mem2.ensure_started()
    assert len(mem2.store.list_entry_paths("global")) == 2
    mem2.close()


# --------------------------------------------------------------------- F6

def test_compaction_callback_fires_on_real_compaction(tmp_path):
    """ContextManager.compact(changed=True) must invoke on_compact."""
    from logicore.runtime.context.experiment_adapter import (
        ExperimentContextAdapter, _ExperimentFileTracker, _ExperimentSessionStore,
        _ExperimentTokenCounter, _ExperimentWorkingState,
    )
    from logicore.runtime.context.experiment.context.manager import ContextManager

    adapter = ExperimentContextAdapter(agent=None)
    cfg = adapter._build_cfg()
    cfg.num_ctx = 4096
    cfg.num_predict = 256
    store = _ExperimentSessionStore(cfg)
    store.sid = "s1"
    store.dir = str(tmp_path / "sess")
    os.makedirs(store.dir, exist_ok=True)

    fired = []
    manager = ContextManager(
        cfg, _ExperimentTokenCounter(), None, _ExperimentFileTracker(),
        _ExperimentWorkingState(cfg), store, [],
        on_compact=lambda changed: fired.append(changed),
    )
    filler = (
        " This is detailed project context about deployment topology and "
        "configuration choices made by the team during planning sessions."
    )
    for i in range(6):
        manager.add({"role": "user", "content": f"Topic {i}: please note this decision for the record." + filler * 4})
        manager.add({"role": "assistant", "content": f"Acknowledged topic {i} and recorded it in the project log." + filler * 4})

    changed = manager.compact(keep_tokens=1, use_llm=False, force_cut_active=True)
    assert changed is True
    assert fired == [True]

    # Nothing left to fold -> no callback.
    manager.compact(keep_tokens=1, use_llm=False, force_cut_active=True)
    assert fired == [True]


def test_plugin_compaction_wiring_flushes_buffer(tmp_path):
    """attach_to wires agent.context_engine.set_compaction_callback; invoking
    it flushes that session's buffered delta to the daemon worker."""
    worker = ScriptedWorkerProvider()
    mem = PersistentMemory(_global_cfg(
        tmp_path, provider=worker, checkpoint_salient_turns=99,  # no checkpoint flush
    ))
    agent = Agent(provider=DummyProvider()).configure_permissions(workspace_root=str(tmp_path)).configure_tools(tools=[])
    agent.use(mem)

    exp = agent.context_engine._get_experiment_adapter()
    assert exp.on_compaction == mem._on_compaction

    async def buffer_turn():
        ctx = HookContext(
            hook_point=HookPoint.AFTER_TURN,
            messages=[
                {"role": "user", "content": SUBSTANTIVE_USER},
                {"role": "assistant", "content": SUBSTANTIVE_ASSISTANT},
            ],
            session_id="compact-sess", turn_number=1,
        )
        await mem._after_turn_hook(ctx)

    asyncio.run(buffer_turn())
    assert mem.stats()["buffered_messages"] == 2
    assert worker.calls == 0

    # Simulate adapter compaction notification for this session.
    assert mem._on_compaction("compact-sess") is True
    assert mem._worker.wait_drained(timeout=5)
    assert worker.calls == 1
    assert len(mem.store.list_entry_paths("global")) == 1

    agent.unuse(mem)
    assert exp.on_compaction is None
    mem.close()


def test_experiment_adapter_notify_forwards(tmp_path):
    from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter

    adapter = ExperimentContextAdapter(agent=None)
    seen = []
    adapter.on_compaction = seen.append
    adapter._notify_compaction("sess-42")
    assert seen == ["sess-42"]
    adapter.on_compaction = None
    adapter._notify_compaction("sess-42")  # no-op, must not raise
    assert seen == ["sess-42"]


# --------------------------------------------------------------------- F7

def test_worker_persists_only_extract_jobs(tmp_path):
    worker = ScriptedWorkerProvider()
    mem = PersistentMemory(_global_cfg(tmp_path, provider=worker))
    mem.ensure_started()
    mem.start_worker()
    try:
        mem.enqueue_delta([
            {"role": "user", "content": SUBSTANTIVE_USER},
            {"role": "assistant", "content": SUBSTANTIVE_ASSISTANT},
        ], session_id="s1")
        persisted = mem.store.list_jobs()
        assert len(persisted) == 1 and persisted[0]["kind"] == "extract"

        # touch / rollup_check stay in-memory only (no outbox churn on reads).
        mem._worker.enqueue({"kind": "touch", "root": "global", "path": "/nonexistent/x.md"})
        mem._worker.enqueue({"kind": "rollup_check", "roots": ["global"]})
        kinds = [j["kind"] for j in mem.store.list_jobs()]
        assert kinds == ["extract"]

        assert mem._worker.wait_drained(timeout=5)
        assert mem.store.list_jobs() == []  # extract acked out of the outbox
    finally:
        mem.close()


def test_read_root_names_all_scopes():
    assert PersistentMemoryConfig(scope="workspace", workspace_dir="/tmp/w").read_root_names() == ["workspace"]
    assert PersistentMemoryConfig(scope="global", global_dir="/tmp/g").read_root_names() == ["global"]
    assert PersistentMemoryConfig(scope="custom", custom_dir="/tmp/c").read_root_names() == ["custom"]
    assert PersistentMemoryConfig(scope="hybrid").read_root_names() == ["workspace", "global"]


# --------------------------------------------------------------------- S-17

def test_s17_touch_last_accessed_confined_and_never_resurrects(tmp_path):
    mem = PersistentMemory(_global_cfg(tmp_path))
    mem.ensure_started()
    try:
        # Escaping path must raise ValueError
        outside = tmp_path / "outside.md"
        outside.write_text("---\nname: out\ndescription: x\n---\nbody\n", encoding="utf-8")
        with pytest.raises(ValueError):
            mem.store.touch_last_accessed(outside, root_name="global")
        with pytest.raises(ValueError):
            mem.store.touch_last_accessed(outside)

        # Active entry can be touched; archived/deleted entry is never resurrected
        entry_path = _seed(mem, 1, when=datetime.now())
        assert mem.store.touch_last_accessed(entry_path, root_name="global") is True

        archived_ids = mem.store.move_to_archive("global", [entry_path])
        assert archived_ids == ["mem_001"]
        assert not entry_path.exists()
        # Touching the old entries/ path after archival must return False and NOT recreate it
        assert mem.store.touch_last_accessed(entry_path, root_name="global") is False
        assert not entry_path.exists()

        # Touching the archived file itself must also return False
        archived_file = mem.store.list_archived_files("global")[0]
        assert mem.store.touch_last_accessed(archived_file, root_name="global") is False

        # Worker _process_touch rejects escaping path cleanly without raising
        mem._worker._process_touch({"kind": "touch", "root": "global", "path": str(outside)})
    finally:
        mem.close()


def test_s17_locked_uses_inprocess_rlock_and_is_reentrant(tmp_path):
    import threading
    import time

    mem = PersistentMemory(_global_cfg(tmp_path))
    mem.ensure_started()
    try:
        # Re-entrant in same thread
        with mem.store.locked("global"):
            with mem.store.locked("global"):
                pass

        # Mutual exclusion across threads even without relying on flock
        active = {"count": 0, "max_concurrent": 0}

        def _worker():
            for _ in range(10):
                with mem.store.locked("global"):
                    active["count"] += 1
                    active["max_concurrent"] = max(active["max_concurrent"], active["count"])
                    time.sleep(0.002)
                    active["count"] -= 1

        threads = [threading.Thread(target=_worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert active["max_concurrent"] == 1
    finally:
        mem.close()


def test_s17_outbox_concurrent_append_and_remove_no_lost_jobs(tmp_path):
    import threading

    mem = PersistentMemory(_global_cfg(tmp_path))
    mem.ensure_started()
    try:
        # Seed removable jobs
        for i in range(25):
            mem.store.append_job({"job_id": f"drop_{i}", "kind": "extract"})

        def _appender():
            for i in range(25):
                mem.store.append_job({"job_id": f"keep_{i}", "kind": "extract"})

        def _remover():
            for i in range(25):
                mem.store.remove_job(f"drop_{i}")

        t1 = threading.Thread(target=_appender)
        t2 = threading.Thread(target=_remover)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        remaining_ids = {j["job_id"] for j in mem.store.list_jobs()}
        expected_ids = {f"keep_{i}" for i in range(25)}
        assert remaining_ids == expected_ids
    finally:
        mem.close()


def test_s17_extract_no_double_retry_multiplier(tmp_path):
    class _AlwaysFailProvider:
        def __init__(self):
            self.calls = 0

        async def chat(self, messages):
            self.calls += 1
            raise TimeoutError("transient timeout")

    provider = _AlwaysFailProvider()
    cfg = _global_cfg(
        tmp_path,
        provider=provider,
        max_retries=2,
        retry_base_delay=0.01,
        circuit_failure_threshold=10,
    )
    mem = PersistentMemory(cfg)
    mem.ensure_started()
    mem.start_worker()
    try:
        mem.enqueue_delta([
            {"role": "user", "content": SUBSTANTIVE_USER},
            {"role": "assistant", "content": SUBSTANTIVE_ASSISTANT},
        ], session_id="s-retry")
        assert mem._worker.wait_drained(timeout=5)
        # 1 initial attempt + 2 retries = 3 LLM calls total (no nested retry multiplier)
        assert provider.calls == 3
        assert mem._worker.health()["failed_jobs"] == 1
    finally:
        mem.close()


def test_s17_zero_silent_except_pass_in_memory_package():
    import ast
    from pathlib import Path

    mem_dir = Path(__file__).resolve().parents[2] / "logicore" / "memory"
    silent = []
    for py_file in sorted(mem_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    silent.append(f"{py_file.name}:{node.lineno}")
    assert silent == []

