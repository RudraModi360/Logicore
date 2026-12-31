"""Regression coverage for the Wave 2 isolation, media and async residuals."""
import asyncio
import base64
import os
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from logicore.agent.base import Agent
from logicore.agent.tool_executor import ToolExecutor
from logicore.providers import utils as media
from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter
from logicore.runtime.context.compat import ContextEngineAdapter
from logicore.agent.turn_retry_state import TurnRetryState
from logicore.tasks.tools import TaskCreateTool, TaskListTool, TaskToolContext
from logicore.telemetry import pricing
from logicore.tools.base import ToolContext, child_process_env, reset_tool_context, set_tool_context
from logicore.tools.execution import _BashEngine


class DummyProvider:
    provider_name = "custom"
    model_name = "dummy-model"
    base_url = None
    api_key = None

    def get_model_name(self):
        return self.model_name


def test_approval_settings_are_child_only(monkeypatch):
    monkeypatch.setenv("LOGICORE_ALLOW_TOOLS", '["inherited"]')
    monkeypatch.setenv("LOGICORE_APPROVAL_TIMEOUT", "99")
    before = dict(os.environ)
    executor = ToolExecutor(approval_timeout=3, allow_tools={"bash"})
    executor.set_allow_tools(set())
    assert dict(os.environ) == before
    tok = set_tool_context(ToolContext(extras={"allow_tools": set(), "approval_timeout": None}))
    try:
        env = child_process_env()
        assert env["LOGICORE_ALLOW_TOOLS"] == "[]"
        assert "LOGICORE_APPROVAL_TIMEOUT" not in env
        result = _BashEngine().run(command='printf "%s" "$LOGICORE_ALLOW_TOOLS"')
        assert result.ok and "[]" in result.text
    finally:
        reset_tool_context(tok)
    assert dict(os.environ) == before


def test_standalone_executor_propagates_its_settings(monkeypatch):
    monkeypatch.setenv("LOGICORE_ALLOW_TOOLS", '["inherited"]')
    executor = ToolExecutor(approval_timeout=4, allow_tools=set())
    executor.register_custom_tool("env", child_process_env, requires_approval=False)
    async def run():
        result = await executor.execute("env", {}, session_id="standalone")
        assert result["content"]["LOGICORE_ALLOW_TOOLS"] == "[]"
        assert result["content"]["LOGICORE_APPROVAL_TIMEOUT"] == "4"
    asyncio.run(run())


def test_media_files_and_base64_are_bounded_and_confined(tmp_path, monkeypatch):
    monkeypatch.setenv("LOGICORE_MAX_MEDIA_BYTES", "4")
    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.png").write_bytes(b"1234")
    (root / "large.png").write_bytes(b"12345")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"no")
    (root / "escape.png").symlink_to(outside)
    assert media.parse_media_url("ok.png", str(root))[1] == b"1234"
    for name in ("large.png", "../outside.png", "escape.png", str(outside), "file:///etc/passwd"):
        assert media.parse_media_url(name, str(root)) == (None, None)
    assert media.parse_media_url("data:image/png;base64," + base64.b64encode(b"12345").decode()) == (None, None)
    assert media.extract_content([{"type": "image", "data": base64.b64encode(b"12345").decode()}])[1] == []
    assert media.extract_content([{"type": "image_url", "image_url": {"url": str(outside)}}], str(root))[1] == []


def test_media_dns_rebinding_and_redirects_fail_closed(monkeypatch):
    monkeypatch.setattr(media, "_validate_http_url", lambda url: (True, ""))
    attempts = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34" if host == "public.test" else "127.0.0.1", 80))
    ])
    monkeypatch.setattr(socket, "create_connection", lambda addr, *args: attempts.append(addr))

    class Response:
        status = 302
        def getheader(self, name, default=None):
            return "http://internal.test/x" if name == "Location" else default

    class Connection:
        def __init__(self, host, port, timeout):
            self.host, self.port = host, port
        def request(self, *args, **kwargs):
            self._create_connection((self.host, self.port), 20, None)
        def getresponse(self):
            return Response()
        def close(self):
            pass

    monkeypatch.setattr(media.http.client, "HTTPConnection", Connection)
    assert media.parse_media_url("http://public.test/a") == (None, None)
    assert attempts == [("93.184.216.34", 80)]


def test_media_validation_rejects_mixed_dns_and_oversized_stream(monkeypatch):
    monkeypatch.setattr(media, "_validate_http_url", lambda url: (True, ""))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
    ])
    assert media.parse_media_url("http://host.test/x") == (None, None)

    class Response:
        status = 200
        def getheader(self, name, default=None):
            return default
        def read(self, limit):
            return b"x" * limit
    class Connection:
        def __init__(self, *args, **kwargs): pass
        def request(self, *args, **kwargs): pass
        def getresponse(self): return Response()
        def close(self): pass
    monkeypatch.setenv("LOGICORE_MAX_MEDIA_BYTES", "4")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80))])
    monkeypatch.setattr(media.http.client, "HTTPConnection", Connection)
    assert media.parse_media_url("http://host.test/x") == (None, None)


def test_session_managers_logs_and_guards_are_isolated(tmp_path, monkeypatch):
    agent = (
        Agent(provider=DummyProvider(), model="dummy-model")
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
    )
    agent._task_base_dir = str(tmp_path / "tasks")
    agent._ensure_task_manager("default")
    arrived = 0
    both = asyncio.Event()

    class Runner:
        async def run(self, user_input, session_id, **kwargs):
            nonlocal arrived
            agent.get_session(session_id)
            agent.execution_log.append(session_id)
            tool = TaskCreateTool(context=agent._task_tool_contexts["default"])
            assert (await asyncio.to_thread(tool.run, subject=session_id)).ok
            arrived += 1
            if arrived == 2:
                both.set()
            await both.wait()
            result = TaskListTool(context=agent._task_tool_contexts["default"]).run()
            assert [task["subject"] for task in result["content"]["tasks"]] == [session_id]
            return session_id

    agent._chat_orchestrator = Runner()
    async def enrich(value): return value
    agent.input_enricher.enrich_async = enrich
    agent._persist_session = lambda *args: None

    async def run():
        assert await asyncio.gather(agent.chat("a", session_id="one"), agent.chat("b", session_id="two")) == ["one", "two"]
    asyncio.run(run())
    assert agent.get_task_manager("one") is not agent.get_task_manager("two")
    assert agent.get_execution_summary("one")[-1] == "one"
    assert agent.get_execution_summary("two")[-1] == "two"
    assert agent.delete_session("one")
    assert "one" not in agent._task_managers and "two" in agent._task_managers


def test_real_orchestrators_have_independent_mutable_state(tmp_path):
    agent = (
        Agent(provider=DummyProvider(), model="dummy-model")
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
    )
    a = agent._orchestrator_for_session("a")
    b = agent._orchestrator_for_session("b")
    assert a._semantic_guard is not b._semantic_guard
    assert not hasattr(a, "tool_guardrails") and not hasattr(b, "tool_guardrails")
    a._vision_rejected = True
    a._turn_number += 1
    assert not b._vision_rejected and b._turn_number == 0


def test_unregistered_hints_are_bound_to_their_message_list():
    adapter = ExperimentContextAdapter()
    a, b = [], []
    adapter.inject_hint(a, "only-a")
    adapter.inject_hint(b, "only-b")
    seen = {}
    def prepare(messages, sid, pending):
        seen[sid] = pending
        return messages
    adapter._prepare_sync = prepare
    async def run():
        await asyncio.gather(adapter.prepare_messages(a, "a"), adapter.prepare_messages(b, "b"))
    asyncio.run(run())
    assert seen == {"a": ["only-a"], "b": ["only-b"]}
    adapter.delete_session("a")
    assert adapter._session_id_for_list(a) is None


def test_capture_context_is_thread_local():
    adapter = ExperimentContextAdapter()
    barrier = threading.Barrier(2)
    seen = []
    def worker(name):
        adapter._capture_ctx = name
        barrier.wait(timeout=2)
        seen.append(adapter._capture_ctx)
    threads = [threading.Thread(target=worker, args=(name,)) for name in ("a", "b")]
    for thread in threads: thread.start()
    for thread in threads: thread.join()
    assert sorted(seen) == ["a", "b"]
    assert adapter._capture_ctx is None


def test_pricing_response_cap():
    class Response:
        headers = {"Content-Length": str(pricing._MAX_PRICING_RESPONSE_BYTES + 1)}
        def iter_content(self, **kwargs):
            raise AssertionError("oversized response should not be read")
    with pytest.raises(ValueError):
        pricing._bounded_response_json(Response())


def test_media_async_does_not_block_loop(monkeypatch):
    monkeypatch.setattr(media, "parse_media_url", lambda *args, **kwargs: (time.sleep(0.1), None))
    async def run():
        task = asyncio.create_task(media.aparse_media_url("x"))
        await asyncio.sleep(0.01)
        assert not task.done()
        await task
    asyncio.run(run())


def test_persistence_and_pricing_run_off_loop(tmp_path, monkeypatch):
    from logicore.gateway.base import NormalizedMessage

    agent = (
        Agent(provider=DummyProvider(), model="dummy-model")
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
    )
    agent._task_base_dir = str(tmp_path / "tasks")
    agent._ensure_task_manager("default")
    agent.telemetry_enabled = True
    main_thread = threading.get_ident()
    recorded = []
    original_price = pricing.CostResult(amount_usd=None, status="unknown", source="none", label="unknown")
    def estimate(*args, **kwargs):
        recorded.append(("pricing", threading.get_ident()))
        time.sleep(0.03)
        return original_price
    monkeypatch.setattr(pricing, "estimate_usage_cost", estimate)
    def persist(*args):
        recorded.append(("persistence", threading.get_ident()))
        time.sleep(0.03)
    agent._persist_session = persist

    class Gateway:
        async def chat(self, *args, **kwargs):
            return NormalizedMessage(role="assistant", content="ok", usage={"prompt_tokens": 5, "completion_tokens": 2})
    agent.gateway = Gateway()
    async def run():
        assert await agent.chat("hello", session_id="session") == "ok"
    asyncio.run(run())
    assert {name for name, _ in recorded} == {"pricing", "persistence"}
    assert all(thread_id != main_thread for _, thread_id in recorded)
    assert agent._session_usage["session"]["api_calls"] == 1


def test_ollama_stream_retry_is_offloaded():
    from logicore.gateway.ollama_gateway import OllamaGateway
    main_thread = threading.get_ident()
    calls = []
    class Client:
        def chat(self, **kwargs):
            calls.append(threading.get_ident())
            if kwargs.get("stream"):
                raise ValueError("thought_signature")
            return {"message": {"role": "assistant", "content": "retried"}}
    provider = SimpleNamespace(client=Client(), model_name="model", context_window=None)
    gateway = OllamaGateway(provider)
    async def run():
        response = await gateway.chat_stream([{"role": "user", "content": "hello"}])
        assert response.content == "retried"
    asyncio.run(run())
    assert len(calls) == 2 and all(t != main_thread for t in calls)


def test_ollama_executor_shutdown_on_callback_error(monkeypatch):
    import concurrent.futures
    from logicore.gateway.ollama_gateway import OllamaGateway

    shutdowns = []
    original = concurrent.futures.ThreadPoolExecutor.shutdown
    def shutdown(executor, *args, **kwargs):
        if executor._max_workers == 1:
            shutdowns.append(kwargs)
        return original(executor, *args, **kwargs)
    monkeypatch.setattr(concurrent.futures.ThreadPoolExecutor, "shutdown", shutdown)
    closed = threading.Event()
    release = threading.Event()
    class Client:
        def chat(self, **kwargs):
            def stream():
                try:
                    yield {"message": {"content": "token"}}
                    release.wait(2)
                    yield {"message": {"content": "later"}}
                finally:
                    closed.set()
            return stream()
    gateway = OllamaGateway(SimpleNamespace(client=Client(), model_name="model", context_window=None))
    def bad_callback(token):
        raise RuntimeError("callback failed")
    async def run():
        try:
            with pytest.raises(RuntimeError, match="callback failed"):
                await gateway.chat_stream([{"role": "user", "content": "hi"}], on_token=bad_callback)
        finally:
            release.set()
            assert await asyncio.to_thread(closed.wait, 2)
    asyncio.run(run())
    assert shutdowns and shutdowns[0].get("cancel_futures") is True


def test_cancelled_persistence_holds_session_lock(tmp_path):
    agent = (
        Agent(provider=DummyProvider(), model="dummy-model")
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
    )
    agent._task_base_dir = str(tmp_path / "tasks")
    agent._ensure_task_manager("default")
    started, release = threading.Event(), threading.Event()
    agent._persist_session = lambda *args: (started.set(), release.wait(2))
    async def run():
        async def write():
            async with agent._session_scope("s"):
                await agent._persist_session_async("s")
        task = asyncio.create_task(write())
        assert await asyncio.to_thread(started.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert agent._get_session_lock("s").locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not agent._get_session_lock("s").locked()
    asyncio.run(run())


def test_vision_and_orchestrator_state_are_isolated_per_session():
    agent = Agent(provider=DummyProvider(), model="dummy-model").configure_tools(tools=[])
    agent.vision_mode = "on"
    o1 = agent._orchestrator_for_session("one")
    o2 = agent._orchestrator_for_session("two")
    o1._vision_rejected = True
    o1._turn_number = 1
    o1._turn_retry_state = TurnRetryState()
    o2._turn_number = 2
    o2._turn_retry_state = TurnRetryState()
    assert agent._is_vision_enabled("one") is False
    assert agent._is_vision_enabled("two") is True
    adapter = ExperimentContextAdapter(agent=agent)
    assert adapter.agent_vision_enabled(session_id="one") is False
    assert adapter.agent_vision_enabled(session_id="two") is True
    assert o1._feedback_handler is not o2._feedback_handler
    assert o1._turn_retry_state is not o2._turn_retry_state


def test_clear_session_removes_orchestrator_and_adapter_session_without_lazy_adapter():
    agent = Agent(provider=DummyProvider(), model="dummy-model").configure_tools(tools=[])
    ctx = agent.context_engine
    agent.clear_session("sid")
    assert "sid" not in getattr(agent, "_session_orchestrators", {})
    assert "_experiment_adapter" not in ctx.__dict__

    ctx.bind_session_messages("sid", [])
    exp = ctx._get_experiment_adapter()
    exp._get_session("sid", None)
    assert "sid" in exp._sessions
    agent.clear_session("sid")
    assert "sid" not in exp._sessions
    assert "sid" not in agent._session_orchestrators


def test_bind_and_hint_maps_are_thread_safe():
    agent = Agent(provider=DummyProvider(), model="dummy-model").configure_tools(tools=[])
    ctx = agent.context_engine
    msgs = [[{"role": "user", "content": "a"}], [{"role": "user", "content": "b"}]]
    errors = []

    def binder(idx):
        try:
            ctx.bind_session_messages("s1", msgs[idx])
        except Exception as exc:
            errors.append(exc)

    def hint(idx, text):
        try:
            ctx.inject_hint(msgs[idx], text)
            ctx.remove_hint(msgs[idx], text)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=binder, args=(i,)) for i in range(2)] + \
              [threading.Thread(target=hint, args=(i, f"h{i}")) for i in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=3)
    assert not errors
    exp = ctx._get_experiment_adapter()
    for idx in range(2):
        entry = exp._session_id_for_list(msgs[idx])
        assert entry == "s1"


def test_no_deprecated_get_event_loop_in_logicore():
    import pathlib

    pkg = pathlib.Path(__file__).resolve().parents[2] / "logicore"
    hits = []
    for path in sorted(pkg.rglob("*.py")):
        for lineno, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if "get_event_loop(" in line:
                hits.append(f"{path.relative_to(pkg)}:{lineno}: {line.strip()}")
    assert hits == [], f"Found deprecated get_event_loop() calls: {hits}"


def test_sync_hook_and_enricher_offload_and_preserve_context(tmp_path):
    from logicore.agent.input_enricher import InputEnricher
    from logicore.runtime.hooks.system import HookSystem
    from logicore.runtime.hooks.types import HookContext, HookPoint, HookResult

    main_thread = threading.get_ident()
    seen = {}

    enricher = InputEnricher(workspace_root=str(tmp_path))
    orig_enrich = enricher.enrich

    def fake_enrich(text):
        seen["enrich_thread"] = threading.get_ident()
        return orig_enrich(text)

    enricher.enrich = fake_enrich

    hooks = HookSystem()

    import contextvars
    probe_var = contextvars.ContextVar("probe_var", default=None)

    def sync_hook(ctx):
        seen["hook_thread"] = threading.get_ident()
        seen["hook_session"] = ctx.session_id
        seen["hook_ctxvar"] = probe_var.get()
        return HookResult()

    hooks.add_hook("sync_probe", HookPoint.BEFORE_MODEL, sync_hook)

    async def run():
        out = await enricher.enrich_async("plain message")
        assert out == "plain message"
        tok = probe_var.set("propagated")
        try:
            await hooks.execute(
                HookPoint.BEFORE_MODEL,
                HookContext(hook_point=HookPoint.BEFORE_MODEL, session_id="s-ctx"),
            )
        finally:
            probe_var.reset(tok)

    asyncio.run(run())
    assert seen["enrich_thread"] != main_thread
    assert seen["hook_thread"] != main_thread
    assert seen["hook_session"] == "s-ctx"
    assert seen["hook_ctxvar"] == "propagated"


def test_task_store_context_summary_and_cleanup_offloop(tmp_path):
    agent = (
        Agent(provider=DummyProvider(), model="dummy-model")
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_tools(tools=[])
    )
    agent._task_base_dir = str(tmp_path / "tasks")
    agent._ensure_task_manager("default")
    main_thread = threading.get_ident()
    close_threads = []

    class DummyStorage:
        initialized = True

        def close(self, drain_timeout=2.0):
            close_threads.append(threading.get_ident())

    agent._storage = DummyStorage()

    async def run():
        async with agent._session_scope("alpha"):
            alpha_store = agent._task_store
            alpha_ctx = agent._task_tool_context
            agent.execution_log = ["Tool read_file SUCCEEDED on `a.py`"]
            # Assigning inside session scope must not clobber _default_task_manager
            custom_mgr = agent._task_manager
            agent._task_manager = custom_mgr
            assert agent._task_managers["alpha"] is custom_mgr
        async with agent._session_scope("beta"):
            beta_store = agent._task_store
            beta_ctx = agent._task_tool_context
            agent.execution_log = ["Tool write_file SUCCEEDED on `b.py`"]
        assert alpha_store is not beta_store
        assert alpha_ctx is not beta_ctx
        assert "a.py" in agent.print_execution_summary("alpha")
        assert "b.py" in agent.print_execution_summary("beta")
        assert agent.get_execution_summary_dict("alpha") == {"log": ["Tool read_file SUCCEEDED on `a.py`"]}
        assert "b.py" in agent.get_execution_summary_json("beta")
        assert "a.py" in agent._generate_execution_summary("alpha")
        await agent.cleanup()

    asyncio.run(run())
    assert close_threads and close_threads[0] != main_thread


