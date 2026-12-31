"""Phase 3/4: daemon worker (extract/dead-letter/recovery) + dual-condition roll-up."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from logicore.memory import PersistentMemory, PersistentMemoryConfig
from logicore.memory.rollup import DualConditionRollup
from logicore.memory.types import (
    MemoryDomain, MemoryKind, MemoryMetadata, MemoryStability, MemoryType,
)

from ._fakes import ScriptedWorkerProvider

DELTA = [
    {"role": "user", "content": (
        "Please remember: our background memory worker runs Ollama Nemotron "
        "locally on port 11434, never a cloud model."
    )},
    {"role": "assistant", "content": (
        "Noted — local Nemotron on port 11434 for all background memory "
        "extraction from now on. I will keep that configuration."
    )},
]


def _cfg(tmp_path, provider, **over):
    kw = dict(
        scope="global", global_dir=str(tmp_path / "m"),
        worker_provider=provider, idle_flush_seconds=0.2,
        checkpoint_salient_turns=2, drain_timeout=5.0,
        retry_base_delay=0.05, circuit_cooldown_seconds=1.0,
        circuit_failure_threshold=2,
    )
    kw.update(over)
    return PersistentMemoryConfig(**kw)


def test_daemon_extracts_writes_and_acks(tmp_path):
    provider = ScriptedWorkerProvider()
    mem = PersistentMemory(_cfg(tmp_path, provider))
    mem.ensure_started()
    mem.start_worker()
    try:
        job_id = mem.enqueue_delta(DELTA, session_id="s1")
        assert job_id
        assert mem._worker.wait_drained(timeout=5)
        entries = mem.store.list_entry_paths("global")
        assert len(entries) == 1 and entries[0].name.startswith("mem_001_")
        index = mem.store.read_active_index_file("global")
        assert "mem_001" in index and "Nemotron" in index
        assert provider.calls == 1  # exactly one lightweight LLM call
        assert mem.store.list_jobs() == []  # acked out of the crash-safe queue
        assert mem.health()["total_extractions"] == 1
    finally:
        mem.close()


def test_trivial_delta_never_calls_llm(tmp_path):
    provider = ScriptedWorkerProvider()
    mem = PersistentMemory(_cfg(tmp_path, provider))
    mem.ensure_started()
    mem.start_worker()
    try:
        assert mem.enqueue_delta([{"role": "user", "content": "ok thanks"}], session_id="s1") is None
        assert mem.flush(timeout=2) in (True, False)
        assert provider.calls == 0
        assert mem.store.list_entry_paths("global") == []
    finally:
        mem.close()


def test_worker_failure_dead_letters_and_isolates(tmp_path):
    provider = ScriptedWorkerProvider(fail=True)
    mem = PersistentMemory(_cfg(tmp_path, provider, max_retries=1))
    mem.ensure_started()
    mem.start_worker()
    try:
        mem.enqueue_delta(DELTA, session_id="s1")
        deadline = time.time() + 8
        while time.time() < deadline and mem.health()["failed_jobs"] == 0:
            time.sleep(0.1)
        health = mem.health()
        assert health["failed_jobs"] == 1
        assert health["last_error"]
        dl = tmp_path / "m" / "logs" / "worker_errors.jsonl"
        assert dl.is_file()
        record = json.loads(dl.read_text().strip().splitlines()[-1])
        assert record["kind"] == "extract"
        assert mem.store.list_entry_paths("global") == []
    finally:
        mem.close()


def test_crash_recovery_from_outbox(tmp_path):
    # Simulate a crashed previous process: job sits in pending_jobs.jsonl.
    mem = PersistentMemory(_cfg(tmp_path, ScriptedWorkerProvider()))
    mem.ensure_started()
    mem.store.append_job({
        "job_id": "job_recovered", "kind": "extract", "session_id": "old",
        "delta": DELTA, "attempts": 0,
    })
    mem.start_worker()
    try:
        assert mem._worker.wait_drained(timeout=5)
        assert len(mem.store.list_entry_paths("global")) == 1
        assert mem.store.list_jobs() == []
    finally:
        mem.close()


def _seed_aged(mem, i, *, days_old, pinned=False, domain=MemoryDomain.KNOWLEDGE,
               stability=MemoryStability.EVOLVING, in_month=None):
    when = datetime.now() - timedelta(days=days_old)
    if in_month is not None:
        when = in_month
    md = MemoryMetadata(
        name=f"t{i}", description=f"Topic {i} about subject {i}",
        type=MemoryType.PROJECT, domain=domain, kind=MemoryKind.FACT,
        stability=stability, created=when, updated=when, pinned=pinned,
        index_summary=f"Topic {i} summary about subject {i}",
    )
    with mem.store.locked("global"):
        path = mem.store.write_entry(
            "global", md, f"Topic {i} concrete grounded body facts number {i}.",
            slug=f"t{i}", touch_updated=False,
        )
        mem.store.rebuild_index("global")
    return path


def test_rollup_noop_under_cap(tmp_path):
    mem = PersistentMemory(_cfg(tmp_path, ScriptedWorkerProvider(), max_active_index_lines=100))
    mem.ensure_started()
    _seed_aged(mem, 1, days_old=90)
    rollup = DualConditionRollup(mem.store, mem.config, llm_caller=ScriptedWorkerProvider().chat)
    stats = asyncio.run(rollup.maybe_rollup("global"))
    assert stats["status"] == "noop" and stats["rolled_up"] == 0
    assert len(mem.store.list_entry_paths("global")) == 1
    mem.close()


def test_rollup_old_entries_monthly_merge_zero_loss(tmp_path):
    cfg = _cfg(tmp_path, ScriptedWorkerProvider(), max_active_index_lines=3, retention_days=30)
    mem = PersistentMemory(cfg)
    mem.ensure_started()
    nov = datetime(2026, 11, 10, 12, 0, 0)
    for i in range(1, 5):
        _seed_aged(mem, i, days_old=0, in_month=nov + timedelta(days=i))
    rollup = DualConditionRollup(mem.store, cfg, llm_caller=ScriptedWorkerProvider(digest="Nov digest.").chat)
    stats = asyncio.run(rollup.maybe_rollup("global"))
    assert stats["rolled_up"] == 4
    assert mem.store.list_entry_paths("global") == []
    assert len(mem.store.list_archived_files("global")) == 4  # zero data loss
    pointers = mem.store.parse_pointers("global")
    assert len(pointers) == 1 and pointers[0].archive_id == "arc_2026_11"
    assert pointers[0].count == 4
    digest = mem.store.digest_path("global", "2026-11")
    assert digest.is_file() and "Nov digest." in digest.read_text()
    index = mem.store.read_active_index_file("global")
    assert index.count("arc_2026_11") == 1  # single pointer line
    mem.close()


def test_rollup_busy_month_uses_oldest_batch(tmp_path):
    cfg = _cfg(tmp_path, ScriptedWorkerProvider(), max_active_index_lines=5,
               retention_days=30, rollup_batch_size=3)
    mem = PersistentMemory(cfg)
    mem.ensure_started()
    now = datetime.now()
    for i in range(1, 9):  # all fresh (today) — age rule cannot fire
        _seed_aged(mem, i, days_old=0, in_month=now - timedelta(hours=i))
    rollup = DualConditionRollup(mem.store, cfg, llm_caller=ScriptedWorkerProvider().chat)
    stats = asyncio.run(rollup.maybe_rollup("global"))
    assert stats["rolled_up"] >= 3
    assert mem.store.count_active_lines(["global"]) <= 5
    # Oldest (highest i, seeded earliest hours ago) went first.
    remaining = {p.name for p in mem.store.list_entry_paths("global")}
    assert any("t1" in n for n in remaining)  # newest survived
    mem.close()


def test_rollup_never_touches_pinned_or_stable_identity(tmp_path):
    cfg = _cfg(tmp_path, ScriptedWorkerProvider(), max_active_index_lines=2, retention_days=30)
    mem = PersistentMemory(cfg)
    mem.ensure_started()
    _seed_aged(mem, 1, days_old=60, pinned=True)
    _seed_aged(mem, 2, days_old=60, domain=MemoryDomain.IDENTITY, stability=MemoryStability.STABLE)
    _seed_aged(mem, 3, days_old=60)
    _seed_aged(mem, 4, days_old=60)
    rollup = DualConditionRollup(mem.store, cfg, llm_caller=ScriptedWorkerProvider().chat)
    stats = asyncio.run(rollup.maybe_rollup("global"))
    assert stats["rolled_up"] == 2
    remaining_names = {p.name for p in mem.store.list_entry_paths("global")}
    assert any("t1" in n for n in remaining_names)  # pinned survived
    assert any("t2" in n for n in remaining_names)  # stable identity survived
    mem.close()
