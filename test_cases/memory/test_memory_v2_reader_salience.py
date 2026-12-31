"""Phase 2/3: MemoryReader (0-LLM), read_memory tool, SalienceGate."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

from logicore.memory import PersistentMemory, PersistentMemoryConfig, SalienceGate
from logicore.memory.reader import MemoryReader
from logicore.memory.storage import ScopedMemoryStore
from logicore.memory.tools import ReadMemoryTool
from logicore.memory.types import MemoryDomain, MemoryKind, MemoryMetadata, MemoryType


def _seed(store, root="global", slug="nemotron", when=None, pinned=False, **kw):
    when = when or datetime.now()
    md = MemoryMetadata(
        name=slug, description=kw.get("description", "Ollama Nemotron worker config"),
        type=MemoryType.PROJECT, domain=MemoryDomain.KNOWLEDGE, kind=MemoryKind.FACT,
        created=when, updated=when, pinned=pinned,
        index_summary=kw.get("index_summary", "Ollama Nemotron local worker"),
        tags=kw.get("tags", ["ollama"]),
    )
    with store.locked(root):
        path = store.write_entry(root, md, kw.get("body", "Worker runs Nemotron on port 11434 locally."), slug=slug, touch_updated=False)
        store.rebuild_index(root)
    return md.memory_id, path


def _store(tmp_path, cfg=None):
    cfg = cfg or PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    return cfg, ScopedMemoryStore(cfg.resolve_roots(), outbox_root="global")


def test_reader_by_id_and_touch(tmp_path):
    cfg, store = _store(tmp_path)
    mid, path = _seed(store)
    assert mid == "mem_001"
    reader = MemoryReader(store, cfg)
    got = reader.read(memory_id=mid)
    assert got["found"] and got["results"][0]["id"] == "mem_001"
    assert "11434" in got["results"][0]["body"]
    missing = reader.read(memory_id="mem_999")
    assert missing["found"] is False


def test_reader_query_lexical_no_llm(tmp_path):
    cfg, store = _store(tmp_path)
    _seed(store, slug="nemotron")
    _seed(store, slug="cooking", description="Pasta cooking recipe",
          body="Boil pasta in salted water for eleven minutes exactly.", tags=["food"])
    reader = MemoryReader(store, cfg)
    hits = reader.read(query="Nemotron port")
    assert hits["found"] and hits["results"][0]["id"] == "mem_001"
    none = reader.read(query="quantum entanglement zebra")
    assert none["found"] is False


def test_reader_archive_pointer_drilldown(tmp_path):
    cfg, store = _store(tmp_path)
    mid, path = _seed(store, when=datetime.now() - timedelta(days=40))
    with store.locked("global"):
        store.write_digest("global", "2026-11", "# Archived\n\nDigest body with Nemotron facts.")
        moved = store.move_to_archive("global", [path])
        from logicore.memory.types import ArchivePointer
        store.upsert_pointer("global", ArchivePointer(
            archive_id="arc_2026_11", period_key="2026-11",
            date_range="2026-11-01..2026-11-30", count=len(moved),
            summary="Nemotron tuning", file_ids=moved,
        ))
        store.rebuild_index("global")
    reader = MemoryReader(store, cfg)
    got = reader.read(memory_id="arc_2026_11")
    assert got["found"] and got["results"][0]["archived"] is True
    assert "Digest body" in got["results"][0]["body"]
    assert got["results"][0]["archived_file_ids"] == ["mem_001"]
    # Keyword search reaches archived digests too.
    hits = reader.read(query="Nemotron facts digest")
    assert hits["found"] and hits["results"][0]["archived"] is True


def test_read_memory_tool_contract(tmp_path):
    cfg, store = _store(tmp_path)
    _seed(store)
    reader = MemoryReader(store, cfg)
    tool = ReadMemoryTool(reader)
    assert tool.is_read_only() is True
    assert tool.is_concurrency_safe() is True
    assert tool.name == "read_memory"
    ok = tool.run(memory_id="mem_001", max_chars=5000)
    assert ok["success"] and "11434" in ok.text
    capped = tool.run(memory_id="mem_001", max_chars=200)
    assert len(capped.text) <= 400  # header + capped body, budget honored
    err = tool.run()
    assert err["success"] is False


def test_salience_gate_drops_trivial_and_short():
    cfg = PersistentMemoryConfig(worker_provider=None)  # min_delta_chars=80
    gate = SalienceGate(cfg)
    assert gate.is_salient([]) is False
    assert gate.is_salient([{"role": "user", "content": "ok"}]) is False
    assert gate.is_salient([
        {"role": "user", "content": "thanks"},
        {"role": "assistant", "content": "You're welcome, glad that worked out for you."},
    ]) is False  # all user turns trivial
    assert gate.is_salient([
        {"role": "user", "content": "short"},
        {"role": "assistant", "content": "tiny reply"},
    ]) is False  # below min_delta_chars


def test_salience_gate_passes_substantive():
    cfg = PersistentMemoryConfig(worker_provider=None)
    gate = SalienceGate(cfg)
    delta = [
        {"role": "user", "content": (
            "Important: from now on the memory worker must use Ollama Nemotron "
            "locally on port 11434 and never a cloud model for extraction."
        )},
        {"role": "assistant", "content": (
            "Understood — local Nemotron on 11434 for all background extraction, "
            "no cloud calls. I will keep that configuration."
        )},
    ]
    assert gate.is_salient(delta) is True
    assert gate.salient_turn_count(delta) == 1


def test_plugin_read_memory_roundtrip(tmp_path):
    cfg = PersistentMemoryConfig(scope="global", global_dir=str(tmp_path / "m"), worker_provider=None)
    mem = PersistentMemory(cfg)
    mem.ensure_started()
    mem._store = ScopedMemoryStore(cfg.resolve_roots(), outbox_root="global")
    # rebind reader to the same store instance used by the plugin
    from logicore.memory.reader import MemoryReader as _MR
    mem._reader = _MR(mem._store, mem.config, on_touch=mem._on_touch)
    _seed(mem._store, slug="style", description="Style pref", body="Formal structured headings always.")
    got = mem.read_memory(query="structured headings")
    assert got["found"] is True
    mem.close()
