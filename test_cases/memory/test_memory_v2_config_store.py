"""Phase 1: config + scoped store (layout, atomic writes, index, outbox)."""

from __future__ import annotations

import pytest

from logicore.memory import PersistentMemoryConfig, ScopedMemoryStore
from logicore.memory.storage import validate_memory_path
from logicore.memory.types import (
    MemoryDomain, MemoryKind, MemoryMetadata, MemoryType,
)


def _meta(i, **kw):
    base = dict(
        name=f"t{i}", description=f"Topic {i} description",
        type=MemoryType.PROJECT, domain=MemoryDomain.KNOWLEDGE, kind=MemoryKind.FACT,
        index_summary=f"Topic {i} summary",
    )
    base.update(kw)
    return MemoryMetadata(**base)


def test_config_defaults_match_spec():
    cfg = PersistentMemoryConfig()
    assert cfg.scope == "hybrid"
    assert cfg.max_active_index_lines == 100
    assert cfg.retention_days == 30
    assert cfg.rollup_batch_size == 25
    assert cfg.idle_flush_seconds == 90.0
    assert cfg.checkpoint_salient_turns == 6
    assert cfg.enable_explicit_save_tool is False


def test_config_validation():
    with pytest.raises(ValueError):
        PersistentMemoryConfig(scope="nope")
    with pytest.raises(ValueError):
        PersistentMemoryConfig(scope="custom")  # custom_dir required
    with pytest.raises(ValueError):
        PersistentMemoryConfig(max_active_index_lines=0)


def test_scoped_roots_and_hybrid_routing(tmp_path):
    cfg = PersistentMemoryConfig(scope="hybrid", workspace_dir=str(tmp_path / "w"),
                                 global_dir=str(tmp_path / "g"))
    roots = cfg.resolve_roots()
    assert set(roots) == {"global", "workspace"}
    assert cfg.write_root_for_domain("identity") == "global"
    assert cfg.write_root_for_domain("preferences") == "global"
    assert cfg.write_root_for_domain("relationships") == "global"
    assert cfg.write_root_for_domain("knowledge") == "workspace"
    assert cfg.write_root_for_domain("operational") == "workspace"


def test_store_layout_atomic_write_and_index(tmp_path):
    store = ScopedMemoryStore({"global": tmp_path / "m"}, outbox_root="global")
    for sub in ("entries", "archive/digests", "archive/files", "queue", "logs"):
        assert (tmp_path / "m" / sub).is_dir()

    with store.locked("global"):
        p1 = store.write_entry("global", _meta(1, pinned=True), "Body one with grounded facts here.", slug="t1")
        p2 = store.write_entry("global", _meta(2), "Body two with grounded facts here.", slug="t2")
        content = store.rebuild_index("global")
    assert p1.name.startswith("mem_001_")
    assert p2.name.startswith("mem_002_")
    lines = [l for l in content.splitlines() if l.startswith("- [")]
    assert len(lines) == 2
    assert "mem_001" in lines[0] and "pinned" in lines[0]  # pinned first
    assert "Topic 1 summary" in lines[0]
    # No leftover tmp files from atomic writes.
    assert not list((tmp_path / "m" / "entries").glob(".*tmp*"))


def test_store_confines_paths():
    # Legacy validator is weak (known); the v2 store must confine by itself.
    assert validate_memory_path("/tmp/x/../../etc/passwd") is True  # documents legacy weakness
    store_roots = {"global": None}
    store = object.__new__(ScopedMemoryStore)
    store.roots = {"global": __import__("pathlib").Path("/tmp/memroot")}
    with pytest.raises(ValueError):
        store._confined("global", store.roots["global"] / ".." / ".." / "etc" / "passwd")


def test_id_allocation_never_reused_after_archive(tmp_path):
    store = ScopedMemoryStore({"global": tmp_path / "m"}, outbox_root="global")
    with store.locked("global"):
        p1 = store.write_entry("global", _meta(1), "Body one grounded content here ok.", slug="t1")
        store.move_to_archive("global", [p1])
        p2 = store.write_entry("global", _meta(2), "Body two grounded content here ok.", slug="t2")
    assert p2.name.startswith("mem_002_")  # mem_001 lives in archive/files, not reused


def test_outbox_append_remove_and_dead_letter(tmp_path):
    store = ScopedMemoryStore({"global": tmp_path / "m"}, outbox_root="global")
    store.append_job({"job_id": "j1", "kind": "extract", "delta": []})
    store.append_job({"job_id": "j2", "kind": "touch", "path": "/x"})
    assert [j["job_id"] for j in store.list_jobs()] == ["j1", "j2"]
    store.remove_job("j1")
    assert [j["job_id"] for j in store.list_jobs()] == ["j2"]
    store.append_dead_letter({"job_id": "j2", "error": "boom"})
    dl = tmp_path / "m" / "logs" / "worker_errors.jsonl"
    assert dl.is_file() and "boom" in dl.read_text()


def test_legacy_toplevel_files_copied_import_originals_untouched(tmp_path):
    # Decision (finding 5): one-time NON-DESTRUCTIVE copy-import into entries/,
    # guarded by .migrated_v2; originals stay untouched.
    root = tmp_path / "m"
    root.mkdir()
    legacy = root / "old_memory.md"
    legacy.write_text("---\nname: old\ndescription: d\ntype: project\n---\nlegacy grounded body content\n")
    (root / "MEMORY.md").write_text("# old index\n")
    store = ScopedMemoryStore({"global": root}, outbox_root="global")
    assert legacy.is_file() and "name: old" in legacy.read_text()  # original untouched
    assert (root / "MEMORY.md").is_file()
    entries = store.list_entry_paths("global")
    assert len(entries) == 1 and entries[0].name.startswith("mem_001_old_memory")
    assert (root / ".migrated_v2").is_file()
    # Re-init does not duplicate (marker present).
    store2 = ScopedMemoryStore({"global": root}, outbox_root="global")
    assert len(store2.list_entry_paths("global")) == 1
