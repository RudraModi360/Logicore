"""Verification tests for walkthrough removal, modular DB/media storage,
tokenizer/latency hardening, unified async streaming, and Wave 2 HIGH fixes.

Note: logicore/memory/ is intentionally untouched (parallel work in progress).
"""

from __future__ import annotations

import asyncio
import inspect
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from logicore.agent.base import Agent
from logicore.agent.chat_orchestrator import ChatOrchestrator
from logicore.agent.feedback_detector import FeedbackDetector
from logicore.agent.permissions import (
    PermissionDecision,
    PermissionMode,
    PermissionSystem,
    ToolPermissionChecker,
)
from logicore.agent.tool_executor import ApprovalDecision, ToolExecutor
from logicore.agent.variants.basic import BasicAgent
from logicore.agent.variants.copilot import CopilotAgent
from logicore.agent.variants.mcp import MCPAgent
from logicore.gateway.azure_gateway import AzureGateway
from logicore.gateway.base import NormalizedMessage, ProviderGateway
from logicore.gateway.gemini_gateway import GeminiGateway
from logicore.gateway.resilient import ResilientGateway
from logicore.providers.availability import (
    AvailabilityConfig,
    FailureCategory,
    HealthState,
    ModelAvailabilityService,
)
from logicore.runtime.context.experiment.config import Config as ExpConfig
from logicore.runtime.context.experiment.storage.session_store import SessionStore
from logicore.runtime.hooks.system import HookAction, HookContext, HookPoint, HookResult, HookSystem
from logicore.runtime.token_estimation import TokenEstimator
from logicore.storage import (
    DatabaseBackend,
    FilesystemSnapshotBackend,
    LocalMediaBackend,
    MediaBackend,
    MediaInfo,
    SqliteBackend,
    StorageConfig,
    StorageManager,
    create_storage,
)
from logicore.storage.utils import resolve_under_root, validate_identifier
from logicore.stream.emitter import StreamEmitter
from logicore.stream.events import StreamEvent, StreamEventType
from logicore.stream.result import AgentRunResult
from logicore.tasks.session_progress import SessionProgressWriter
from logicore.tasks.store import TaskStore
from logicore.telemetry.pricing import resolve_billing_route
from logicore.tools.filesystem import get_workspace_root, set_workspace_root
from logicore.tools.web import _validate_url_safety


def _run(coro):
    return asyncio.run(coro)


class _DummyProvider:
    provider_name = "custom"
    model_name = "dummy-model"
    base_url = None
    api_key = None

    def get_model_name(self):
        return self.model_name


class _DummyGateway(ProviderGateway):
    def __init__(self, provider=None, stream_chunks=None, reply_text="final ok"):
        super().__init__(provider or _DummyProvider())
        self.stream_chunks = stream_chunks or []
        self.reply_text = reply_text
        self.calls = 0

    async def chat(self, messages, tools=None, **kwargs):
        self.calls += 1
        return NormalizedMessage(
            role="assistant",
            content=self.reply_text,
            usage={"prompt_tokens": 10, "completion_tokens": 5},
        )

    async def chat_stream(self, messages, tools=None, on_token=None, on_event=None, **kwargs):
        self.calls += 1
        acc = ""
        for ev_type, data in self.stream_chunks:
            if on_event:
                await on_event({"type": ev_type, "data": data})
            if ev_type == "token":
                acc += data.get("delta", "")
        return NormalizedMessage(
            role="assistant",
            content=acc or self.reply_text,
            usage={"prompt_tokens": 12, "completion_tokens": 6},
        )


# ─── 1. Walkthrough removal ───────────────────────────────────────────────────


def test_walkthrough_completely_removed():
    for target in (
        Agent.chat,
        Agent.stream_run,
        ChatOrchestrator.run,
        BasicAgent.chat,
        BasicAgent.chat_sync,
        CopilotAgent.chat,
        MCPAgent.chat,
    ):
        assert "generate_walkthrough" not in inspect.signature(target).parameters, target
    assert not hasattr(Agent, "_generate_walkthrough_summary")
    assert not hasattr(StreamEventType, "WALKTHROUGH")


# ─── 2. Modular DB & Media storage ────────────────────────────────────────────


def test_create_storage_root_no_nameerror_and_no_default_thread(tmp_path: Path):
    mgr = create_storage(root=str(tmp_path))
    try:
        assert mgr.initialized
        assert mgr.has_db and mgr.has_media
        assert not mgr.has_snapshot
        assert not (tmp_path / "snapshots").exists()
        assert mgr.get_worker_status() == {"running": False, "pending": 0}
    finally:
        mgr.close()


def test_sqlite_thread_safety_and_upsert_telemetry(tmp_path: Path):
    db = SqliteBackend(tmp_path / "sessions.db")
    db.initialize()
    try:
        db.create_session("s1", provider="groq", model="m1")
        db.save_messages("s1", [{"role": "user", "content": "hi"}])

        # Concurrent writes/reads across threads must not raise sqlite errors.
        errors = []

        def worker(i: int):
            try:
                db.save_messages("s1", [{"role": "user", "content": f"msg-{i}"}])
                db.get_session("s1")
                db.upsert_telemetry("s1", input_tokens=i, output_tokens=i * 2, api_calls=1)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(1, 16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors

        # upsert_telemetry replaces totals instead of adding quadratically.
        db.upsert_telemetry("s1", input_tokens=100, output_tokens=40, tool_calls=2, api_calls=3, estimated_cost_usd=0.05, cost_status="estimated")
        db.upsert_telemetry("s1", input_tokens=120, output_tokens=55, tool_calls=3, api_calls=4, estimated_cost_usd=0.07, cost_status="actual")
        t = db.load_telemetry("s1")
        assert t["input_tokens"] == 120
        assert t["output_tokens"] == 55
        assert t["tool_calls"] == 3
        assert t["api_calls"] == 4
        assert t["cost_status"] == "actual"
        assert db.get_session("s1")["session_id"] == "s1"
        assert db.get_schema_version() == 2
    finally:
        db.close()


def test_local_media_backend_and_traversal_guards(tmp_path: Path):
    local = LocalMediaBackend(tmp_path / "media")
    local.initialize()
    info = local.put("sess_1", "img1", b"hello-png", "image/png; charset=binary")
    assert info.path == "sess_1/img1.png"
    assert local.get(info.path) == b"hello-png"
    assert local.exists(info.path)
    assert local.delete(info.path)
    assert not local.exists(info.path)

    for bad in ("../evil", "a/b", "a\\b", ".hidden"):
        with pytest.raises(ValueError):
            validate_identifier(bad)
    with pytest.raises(ValueError):
        local.get("../outside.txt")
    with pytest.raises(ValueError):
        resolve_under_root(tmp_path / "media", "sess_1/../../etc/passwd")

def test_snapshot_backend_atomic_pruning_and_traversal(tmp_path: Path):
    snap = FilesystemSnapshotBackend(tmp_path / "snaps", max_versions=3)
    snap.initialize()
    for rev in range(1, 6):
        snap.save_snapshot("s1", {"session_id": "s1", "revision": rev, "messages": []})
    assert snap.load_snapshot("s1")["revision"] == 5
    versions = snap.list_versions("s1")
    assert len(versions) == 3
    assert {v["revision"] for v in versions} == {3, 4, 5}
    with pytest.raises(ValueError):
        snap.delete_snapshot("../escape")


def test_storage_manager_from_backends_agent_attach_and_no_double_upload(tmp_path: Path):
    db = SqliteBackend(tmp_path / "agent.db")
    media = MagicMock(spec=MediaBackend)
    media.put.return_value = MediaInfo(file_id="notes.txt", path="s1/notes.txt", mime="text/plain", sha256="abc", size=5)

    storage = StorageManager.from_backends(db=db, media=media)
    assert storage.has_db and storage.has_media and not storage.has_snapshot

    agent = Agent(provider=_DummyProvider(), model="dummy-model").configure_tools(tools=[])
    agent.gateway = _DummyGateway()
    storage.attach_to(agent)

    sess = agent.get_session("s1")
    sess.files["notes.txt"] = "hello"
    agent._session_usage["s1"] = {
        "input_tokens": 20, "output_tokens": 10, "cache_read_tokens": 0,
        "cache_write_tokens": 0, "reasoning_tokens": 0, "tool_calls": 1,
        "api_calls": 1, "estimated_cost_usd": 0.01, "cost_status": "estimated",
    }
    agent._persist_session("s1")
    agent._persist_session("s1")  # unchanged file + same usage -> no duplicate upload or double count!
    assert media.put.call_count == 1
    tel = storage.load_telemetry("s1")
    assert tel["input_tokens"] == 20 and tel["output_tokens"] == 10 and tel["api_calls"] == 1

    # Changing file triggers re-upload
    sess.files["notes.txt"] = "hello world"
    agent._persist_session("s1")
    assert media.put.call_count == 2

    # delete_session removes from storage too
    assert agent.delete_session("s1")
    assert not storage.session_exists("s1")
    assert agent.detach_storage() is storage
    storage.close()


def test_storage_config_from_env_is_local_only(monkeypatch):
    monkeypatch.setenv("LOGICORE_STORAGE_MEDIA_ROOT", "/tmp/logicore-media-test")
    cfg = StorageConfig.from_env()
    assert cfg.media.root == "/tmp/logicore-media-test"
    # Cloud/S3-only config surface is gone; external stores plug in as backends.
    assert not hasattr(cfg.media, "endpoint_url")
    assert not hasattr(cfg.media, "aws_access_key_id")
    assert not hasattr(cfg.media, "aws_secret_access_key")
    assert not hasattr(cfg.media, "region")
    assert not hasattr(cfg.media, "is_s3")
    assert not hasattr(cfg.database, "password")
    assert not hasattr(cfg.database, "pool_size")
    assert not hasattr(cfg.database, "is_postgresql")
    with pytest.raises(ValueError):
        type(cfg.database)(url="postgresql://u:p@host/db")
    with pytest.raises(ValueError):
        type(cfg.media)(root="s3://my-bucket/prefix")


class _MinimalDatabaseBackend(DatabaseBackend):
    """Only the 9 core abstract methods — no lifecycle boilerplate."""

    def __init__(self):
        self.sessions = {}
        self.messages = {}
        self.telemetry = {}
        self.closed = False

    def create_session(self, session_id, provider="", model="", description=""):
        self.sessions[session_id] = {
            "session_id": session_id, "provider": provider, "model": model,
            "description": description, "revision": 1,
        }

    def session_exists(self, session_id):
        return session_id in self.sessions

    def save_messages(self, session_id, messages):
        self.messages[session_id] = list(messages)

    def load_messages(self, session_id):
        return self.messages.get(session_id)

    def update_session(self, session_id, description=None, provider=None, model=None,
                       has_attachments=None, snapshot_path=None, context=None):
        session = self.sessions.setdefault(session_id, {"session_id": session_id})
        for key, value in {
            "description": description, "provider": provider, "model": model,
            "has_attachments": has_attachments, "snapshot_path": snapshot_path,
            "context": context,
        }.items():
            if value is not None:
                session[key] = value

    def list_sessions(self, limit=50):
        return list(self.sessions.values())[:limit]

    def delete_session(self, session_id):
        existed = session_id in self.sessions
        self.sessions.pop(session_id, None)
        self.messages.pop(session_id, None)
        self.telemetry.pop(session_id, None)
        return existed

    def save_telemetry(self, session_id, **counters):
        self.telemetry.setdefault(session_id, {}).update(counters)

    def load_telemetry(self, session_id):
        return self.telemetry.get(session_id)

    def close(self):
        self.closed = True


class _MinimalMediaBackend(MediaBackend):
    """Only put/get/delete/exists — no lifecycle boilerplate."""

    def __init__(self):
        self.objects = {}
        self.closed = False

    def put(self, session_id, file_id, data, mime="application/octet-stream"):
        import hashlib

        path = f"{session_id}/{file_id}"
        self.objects[path] = bytes(data)
        return MediaInfo(
            file_id=file_id, path=path, mime=mime,
            sha256=hashlib.sha256(data).hexdigest(), size=len(data),
        )

    def get(self, path):
        return self.objects.get(path)

    def delete(self, path):
        return self.objects.pop(path, None) is not None

    def exists(self, path):
        return path in self.objects

    def close(self):
        self.closed = True


def test_minimal_custom_backends_optional_defaults():
    db = _MinimalDatabaseBackend()
    # Optional helpers work without any subclass boilerplate.
    db.initialize()  # default no-op
    assert db.get_schema_version() == 1
    db.set_schema_version(3)
    assert db.get_schema_version() == 3
    assert db.get_pending_syncs() == []
    db.add_pending_sync("s1")
    db.remove_pending_sync("s1")
    db.reload_schema()
    db.create_session("s1", provider="ollama", model="m")
    assert db.increment_revision("s1") == 2  # default reads revision via get_session scan
    assert db.get_session("s1")["provider"] == "ollama"
    db.upsert_telemetry("s1", input_tokens=7, api_calls=1)  # default delegates to save_telemetry
    assert db.load_telemetry("s1")["input_tokens"] == 7

    media = _MinimalMediaBackend()
    media.initialize()  # default no-op
    with pytest.raises(NotImplementedError):
        media.get_path("s1", "f1")  # remote backends have no local paths


def test_minimal_custom_backends_end_to_end_from_backends():
    db = _MinimalDatabaseBackend()
    media = _MinimalMediaBackend()
    storage = StorageManager.from_backends(db=db, media=media)
    assert storage.has_db and storage.has_media and not storage.has_snapshot

    storage.save_session(
        "s1", [{"role": "user", "content": "hello"}], provider="ollama", model="m",
        metadata={"tag": "demo"},
    )
    assert storage.load_session("s1") == [{"role": "user", "content": "hello"}]
    # Default load_metadata (via get_session scan + context JSON) — the minimal
    # backend does not implement load_metadata itself.
    assert storage.load_session_metadata("s1") == {"tag": "demo"}
    storage.save_telemetry("s1", input_tokens=11, output_tokens=4, api_calls=2)
    telemetry = storage.load_telemetry("s1")
    assert telemetry["input_tokens"] == 11 and telemetry["api_calls"] == 2

    # Partial telemetry dict (subset of counters only) must not KeyError in
    # get_telemetry_summary and must compute totals from stored fields.
    db.telemetry["s1"] = {"input_tokens": 11, "output_tokens": 4, "api_calls": 2}
    summary = storage.get_telemetry_summary("s1")
    assert summary["total_tokens"] == 15
    assert summary["total_input"] == 11 and summary["total_output"] == 4
    assert summary["cache_read_tokens"] == 0 and summary["reasoning_tokens"] == 0

    info = storage.save_attachment("s1", "att1", b"blob-bytes", "application/octet-stream")
    assert storage.load_attachment(info.path) == b"blob-bytes"

    storage.shutdown()  # closes BOTH db and media
    assert db.closed is True and media.closed is True


def test_minimal_custom_backends_via_create_storage(tmp_path):
    db = _MinimalDatabaseBackend()
    media = _MinimalMediaBackend()
    storage = create_storage(root=str(tmp_path), db=db, media=media)
    storage.save_session("s2", [{"role": "user", "content": "yo"}], provider="groq", model="x")
    assert storage.load_session("s2")[0]["content"] == "yo"
    info = storage.save_attachment("s2", "att2", b"zz", "text/plain")
    assert storage.load_attachment(info.path) == b"zz"
    storage.shutdown()
    assert db.closed is True and media.closed is True


def test_from_backends_and_create_storage_type_validation():
    with pytest.raises(TypeError, match="DatabaseBackend"):
        StorageManager.from_backends(db=object())
    with pytest.raises(TypeError, match="MediaBackend"):
        StorageManager.from_backends(media=object())
    with pytest.raises(TypeError, match="SnapshotBackend"):
        StorageManager.from_backends(snapshot=object())
    with pytest.raises(TypeError, match="DatabaseBackend"):
        create_storage(db="not-a-backend")


def test_backend_registry_helpers():
    from logicore.storage import (
        create_database_backend,
        create_media_backend,
        register_database_backend,
        register_media_backend,
    )

    register_database_backend("minimal-test-db", lambda: _MinimalDatabaseBackend())
    register_media_backend("minimal-test-media", lambda: _MinimalMediaBackend())
    assert isinstance(create_database_backend("minimal-test-db"), _MinimalDatabaseBackend)
    assert isinstance(create_media_backend("minimal-test-media"), _MinimalMediaBackend)
    # Built-ins are pre-registered.
    assert isinstance(create_database_backend("sqlite", ":memory:"), SqliteBackend)
    with pytest.raises(KeyError):
        create_database_backend("does-not-exist")
    register_database_backend("bad-db", lambda: object())
    with pytest.raises(TypeError):
        create_database_backend("bad-db")


# ─── 3. Tokenizer telemetry, latency & lazy dirs ─────────────────────────────


def test_feedback_detector_word_boundaries():
    det = FeedbackDetector()
    called = []

    async def fake_llm(prompt: str) -> str:
        called.append(prompt)
        return '{"is_correction": false}'

    for benign in (
        "Please parse this json document now",
        "I know another node is running",
        "Take a note about nothing important",
    ):
        _run(det.detect_with_llm_fallback(benign, llm_call=fake_llm))
    assert called == []

    _run(det.detect_with_llm_fallback("seriously are you sure about this", llm_call=fake_llm))
    assert len(called) == 1


def test_token_estimator_hf_defaults_offline_and_pricing_gemini():
    est = TokenEstimator(provider="custom", model="nonexistent-org/nonexistent-model-xyz")
    # Must fall back cleanly without hanging on remote HF download.
    assert est.count_tokens("hello world") >= 1
    route = resolve_billing_route("gemini-2.5-flash", provider="gemini")
    assert route.provider == "google"


def test_task_store_and_progress_writer_no_eager_dirs(tmp_path: Path):
    store = TaskStore(base_dir=str(tmp_path / "tasks"), task_list_id="s1")
    writer = SessionProgressWriter(workspace_root=str(tmp_path / "sessions"), session_id="s1")
    assert not (tmp_path / "tasks" / "s1").exists()
    assert not (tmp_path / "sessions" / "s1").exists()
    assert store.list_all() == []
    assert writer.session_id == "s1"


# ─── 4. Unified async streaming object API (§7B) ─────────────────────────────


def test_agent_run_result_tokens_reasoning_sse_and_usage():
    async def go():
        emitter = StreamEmitter(session_id="s1", run_id="r1", maxsize=64)

        async def producer():
            emitter.emit(StreamEvent.create(StreamEventType.REASONING, {"delta": "think"}))
            emitter.emit(StreamEvent.create(StreamEventType.TOKEN, {"delta": "Hello "}))
            emitter.emit(StreamEvent.create(StreamEventType.TOKEN, {"delta": "world"}))
            emitter.emit(StreamEvent.create(StreamEventType.USAGE, {"input_tokens": 5, "output_tokens": 2}))
            emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": "Hello world"}))
            emitter.close()

        run = AgentRunResult(emitter, asyncio.create_task(producer()))
        toks = [t async for t in run.tokens()]
        assert "".join(toks) == "Hello world"
        assert await run == "Hello world"
        assert run.text == "Hello world"
        assert run.usage == {"input_tokens": 5, "output_tokens": 2}

        # SSE stream
        em2 = StreamEmitter(session_id="s2", run_id="r2", maxsize=64)

        async def prod2():
            em2.emit(StreamEvent.create(StreamEventType.REASONING, {"delta": "step1"}))
            em2.emit(StreamEvent.create(StreamEventType.TOKEN, {"delta": "ok"}))
            em2.close()

        run2 = AgentRunResult(em2, asyncio.create_task(prod2()))
        frames = [f async for f in run2.to_sse()]
        assert any('"type": "reasoning"' in f for f in frames)
        assert frames[-1] == "data: [DONE]\n\n"

    _run(go())


def test_stream_emitter_cross_thread_emit_and_gateway_stream():
    async def go():
        emitter = StreamEmitter(session_id="ts", run_id="tr", maxsize=16)

        def bg_emit():
            emitter.emit(StreamEvent.create(StreamEventType.TOKEN, {"delta": "from-thread"}))
            emitter.close()

        t = threading.Thread(target=bg_emit)
        t.start()
        evs = [ev async for ev in emitter]
        t.join()
        assert len(evs) == 1 and evs[0].data["delta"] == "from-thread"

        gw = _DummyGateway(stream_chunks=[
            ("reasoning", {"delta": "r1"}),
            ("token", {"delta": "hi"}),
        ])
        gw_evs = [ev async for ev in gw.stream([{"role": "user", "content": "x"}])]
        types = [ev.type for ev in gw_evs]
        assert StreamEventType.REASONING in types
        assert StreamEventType.TOKEN in types
        assert StreamEventType.USAGE in types
        assert types[-1] == StreamEventType.DONE

    _run(go())


# ─── 5. Wave 2 HIGH security & reliability fixes ─────────────────────────────


def test_s04_session_store_traversal_rejected(tmp_path: Path):
    cfg = ExpConfig(home=str(tmp_path))
    ss = SessionStore(cfg)
    assert not ss.open_session("../../etc")
    with pytest.raises(ValueError):
        ss.tombstone_path("../escape")


def test_s05_ssrf_hardening(monkeypatch):
    for bad_url in (
        "http://::ffff:127.0.0.1/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://0.0.0.0/",
        "http://100.64.0.1/",
    ):
        ok, _ = _validate_url_safety(bad_url)
        assert not ok, bad_url

    import socket
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: (_ for _ in ()).throw(socket.gaierror("fail")))
    ok, _ = _validate_url_safety("https://nonexistent.invalid/")
    assert not ok


def test_s07_normalize_approval_fails_closed():
    assert ToolExecutor._normalize_approval("deny", {}) == (False, False, {})
    assert ToolExecutor._normalize_approval("no", {}) == (False, False, {})
    assert ToolExecutor._normalize_approval({"approved": False}, {}) == (False, False, {})
    assert ToolExecutor._normalize_approval(None, {}) == (False, False, {})
    assert ToolExecutor._normalize_approval(True, {"a": 1}) == (True, False, {"a": 1})
    assert ToolExecutor._normalize_approval(ApprovalDecision.ALLOW_SESSION, {}) == (True, True, {})


def test_s08_permissions_plan_mode_and_ask_fail_closed():
    class _WriteTool:
        name = "write_file"

        def is_read_only(self, _args):
            return False

        def is_destructive(self, _args):
            return True

    ps = PermissionSystem()
    ps.enter_plan_mode()
    res = ps.check_permission(_WriteTool(), {"file_path": "/tmp/a.txt"})
    assert res.decision == PermissionDecision.DENY

    ps2 = PermissionSystem(mode=PermissionMode.PLAN)
    ps2.exit_plan_mode()
    assert ps2.get_mode() == PermissionMode.DEFAULT

    checker = ToolPermissionChecker(PermissionSystem(mode=PermissionMode.DEFAULT))
    ran = []
    out = checker.check_and_execute(_WriteTool(), {"file_path": "/tmp/a.txt"}, lambda *_a: ran.append(1))
    assert not ran and out["success"] is False and out["needs_approval"] is True


def test_r06_agent_does_not_mutate_global_workspace_root(tmp_path: Path):
    prev = get_workspace_root()
    set_workspace_root("")
    try:
        agent = (
            Agent(provider=_DummyProvider(), model="dummy-model")
            .configure_permissions(workspace_root=str(tmp_path))
            .configure_tools(tools=[])
        )
        assert agent.workspace_root == str(tmp_path.resolve())
        assert agent.tool_executor.workspace_root == str(tmp_path.resolve())
        assert get_workspace_root() is None
    finally:
        set_workspace_root(prev or "")


def test_r08_hook_system_preserves_tool_result():
    hs = HookSystem()

    @hs.register(HookPoint.AFTER_TOOL_EXECUTION, name="scrub")
    async def _mod(ctx: HookContext) -> HookResult:
        return HookResult(action=HookAction.MODIFY, tool_result={"success": True, "content": "scrubbed"})

    ctx = HookContext(hook_point=HookPoint.AFTER_TOOL_EXECUTION, tool_result={"success": True, "content": "raw"})
    res = _run(hs.execute(HookPoint.AFTER_TOOL_EXECUTION, ctx))
    assert res.tool_result == {"success": True, "content": "scrubbed"}
    assert ctx.tool_result == {"success": True, "content": "scrubbed"}


def test_r09_r10_r13_r14_gateway_reliability():
    # R-09: Gemini joins multiple system messages
    gg = GeminiGateway.__new__(GeminiGateway)
    gg.provider = _DummyProvider()
    _contents, sys_instr = gg._build_contents([
        {"role": "system", "content": "Rule 1"},
        {"role": "system", "content": "Rule 2"},
        {"role": "user", "content": "hi"},
    ])
    assert "Rule 1" in sys_instr and "Rule 2" in sys_instr

    # R-10: Azure Anthropic merges tool_result blocks, emits tool_use, joins system
    ag = AzureGateway.__new__(AzureGateway)
    sys_c, amsgs = ag._format_for_anthropic([
        {"role": "system", "content": "Sys A"},
        {"role": "system", "content": "Sys B"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "function": {"name": "foo", "arguments": '{"x": 1}'}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "r1"},
        {"role": "tool", "tool_call_id": "t2", "content": "r2"},
    ])
    assert len(sys_c) == 2
    assert any(b["type"] == "tool_use" for b in amsgs[0]["content"])
    assert len(amsgs[1]["content"]) == 2 and all(b["type"] == "tool_result" for b in amsgs[1]["content"])

    # R-13: Availability word boundaries + failure_threshold honored
    svc = ModelAvailabilityService(AvailabilityConfig(failure_threshold=3, terminal_threshold=5))
    assert svc._classify_failure(Exception("timeout after 4041ms")) == FailureCategory.TIMEOUT
    assert svc._classify_failure(Exception("HTTP 404 not found")) == FailureCategory.MODEL_NOT_FOUND
    svc.register_provider("p1", _DummyProvider())
    svc.report_failure("p1", Exception("connection reset"))
    assert svc.get_health("p1").health_state == HealthState.UNHEALTHY_RETRY

    # R-14: ResilientGateway must not retry mid-stream after emitting tokens
    class _PartialFailGW(_DummyGateway):
        async def chat_stream(self, messages, tools=None, on_token=None, on_event=None, **kwargs):
            self.calls += 1
            if on_token:
                await on_token("partial ")
            raise RuntimeError("connection reset during stream")

    rg = ResilientGateway(_DummyProvider(), enable_stream_retry=True, max_stream_retries=3)
    partial_gw = _PartialFailGW()
    rg._inner_gateway = partial_gw
    with pytest.raises(RuntimeError, match="connection reset"):
        _run(rg.chat_stream([{"role": "user", "content": "hi"}]))
    assert partial_gw.calls == 1


def test_unified_streaming_cleanup_and_console_handler(capsys):
    import inspect
    from logicore.agent.base import Agent
    from logicore.agent.chat_orchestrator import ChatOrchestrator
    from logicore.agent.variants.basic import BasicAgent
    from logicore.agent.variants.mcp import MCPAgent
    from logicore.agent.variants.copilot import CopilotAgent
    from logicore.stream import StreamEvent, StreamEventType, make_console_stream_handler

    # Legacy chat(stream=..., streaming_funct=...) parameters removed
    for fn in (
        Agent.chat,
        ChatOrchestrator.run,
        BasicAgent.chat,
        MCPAgent.chat,
        CopilotAgent.chat,
        CopilotAgent.explain_code,
        CopilotAgent.review_file,
        CopilotAgent.write_code,
        CopilotAgent.fix_bug,
        CopilotAgent.discuss,
    ):
        params = inspect.signature(fn).parameters
        assert "stream" not in params, f"{fn.__qualname__} still accepts legacy 'stream'"
        assert "streaming_funct" not in params, f"{fn.__qualname__} still accepts legacy 'streaming_funct'"

    # BasicAgent.set_callbacks no longer exposes on_token, and BasicAgent.astream exists
    assert "on_token" not in inspect.signature(BasicAgent.set_callbacks).parameters
    assert hasattr(BasicAgent, "astream")

    # Reusable console stream handler handles plain + transformed output cleanly
    handler = make_console_stream_handler(
        color=False,
        thinking_tags=True,
        show_tool_call_chunks=True,
        text_transform=lambda s: s.replace("x", "y"),
    )
    handler(StreamEvent.create(StreamEventType.REASONING, {"delta": "think"}))
    handler(StreamEvent.create(StreamEventType.TOKEN, {"delta": "box"}))
    handler(StreamEvent.create(StreamEventType.TOOL_CALL_START, {"name": "calc", "args": {"a": 1}}))
    handler(StreamEvent.create(StreamEventType.TOOL_CALL_END, {"success": True, "preview": "42"}))
    handler(StreamEvent.create(StreamEventType.TOOL_OUTPUT, {"stream": "stderr", "line": "warn"}))
    handler(StreamEvent.create(StreamEventType.ERROR, {"message": "boom"}))
    handler(StreamEvent.create(StreamEventType.DONE, {}))

    out = capsys.readouterr().out
    assert "<THINKING>think</THINKING>" in out
    assert "boy" in out  # text_transform applied
    assert "[tool] calc(" in out
    assert "[tool -> ok] 42" in out
    assert "[stderr] warn" in out
    assert "[error] boom" in out

