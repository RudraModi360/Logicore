"""Real-world complex end-to-end ChatOrchestrator scenarios for Logicore Phase P3.

Exercises the full wired ChatOrchestrator + ExperimentContextAdapter + ContextManager +
SemanticLoopGuard + ParallelBatcher + TurnRecoveryController + ToolExecutor + HookSystem +
StreamEmitter (mocked LLM gateway only — all runtime layers are real!).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from logicore.agent.chat_orchestrator import ChatOrchestrator
from logicore.agent.session import AgentSession
from logicore.agent.tool_executor import ApprovalDecision, ToolExecutor
from logicore.gateway.base import NormalizedMessage
from logicore.runtime.context.compat import ContextEngineAdapter
from logicore.runtime.hooks.types import HookAction, HookPoint, HookResult
from logicore.stream.emitter import StreamEmitter
from logicore.stream.events import StreamEventType


class IncompleteOutput(RuntimeError):
    def __init__(self, msg: str, *, server_capped: bool = False, effective_cap: int = 0,
                 output_tokens: int = 0, reasoning_tokens: int = 0,
                 partial_text: str = "", partial_tool_names=None):
        super().__init__(msg)
        self.server_capped = server_capped
        self.effective_cap = effective_cap
        self.output_tokens = output_tokens
        self.reasoning_tokens = reasoning_tokens
        self.partial_text = partial_text
        self.partial_tool_names = list(partial_tool_names or [])


class _ScriptedGateway:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages, tools=None, **kw):
        self.calls.append({"messages": messages, "tools": tools, **kw})
        item = self.responses.pop(0)
        if callable(item):
            item = item(messages, tools, kw)
        if isinstance(item, BaseException):
            raise item
        return item

    async def chat_stream(self, messages, tools=None, on_token=None, on_event=None, **kw):
        return await self.chat(messages, tools=tools, **kw)


class _DummyAgent:
    def __init__(self, tmp_path: Path, gateway, tool_executor: ToolExecutor, *, max_iterations: int = 12):
        self.workspace_root = str(tmp_path)
        self.gateway = gateway
        self.provider = SimpleNamespace(provider_name="fake", model_name="fake-model", supports=lambda _c: False)
        self.model_name = "fake-model"
        self.model_profile = SimpleNamespace(context_length=64000)
        self.supports_tools = True
        self.internal_tools = []
        self.disabled_tools = set()
        self.max_iterations = max_iterations
        self.callbacks = {}
        self.execution_log = []
        self.telemetry_enabled = False
        self._storage = None
        self._task_manager = None
        self._reasoning_controller = None
        self.vision_mode = "off"
        self.vision_model = ""
        self.save_transcripts = False
        self.tool_executor = tool_executor
        self.sessions = {}
        self.session_input_tokens = 0
        self.session_output_tokens = 0
        self.session_cache_read_tokens = 0
        self.session_cache_write_tokens = 0
        self.session_reasoning_tokens = 0
        self.session_api_calls = 0
        self.session_estimated_cost_usd = 0.0
        self.session_cost_status = "unknown"
        self.session_cost_source = ""
        self.context_mode = "experiment"
        self.context_engine = ContextEngineAdapter(self, mode="experiment")

    def get_session(self, session_id: str) -> AgentSession:
        if session_id not in self.sessions:
            s = AgentSession(session_id, "You are a helpful coding assistant.")
            self.sessions[session_id] = s
        return self.sessions[session_id]

    def _build_reminder_routing_hint(self, *_a):
        return ""

    def _normalize_tool_paths(self, _session, _name, args):
        return args

    def _update_tool_directory_context(self, *_a):
        return None

    def _serialize_tool_result_for_model(self, _name, result, session_id="default"):
        if isinstance(result, dict):
            return str(result.get("content") if result.get("content") is not None else result.get("error", ""))
        return str(result)

    def _is_reminder_like_request(self, _text):
        return False

    def _has_unverified_reminder_claim(self, _text):
        return False

    def _generate_execution_summary(self):
        return "Summary"


def _tool_schema(name: str):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}}


def test_orchestrator_parallel_batch_hooks_emitter_and_no_double_compress(tmp_path: Path):
    active = {"n": 0, "peak": 0}
    hook_events = []

    def _slow_read(file_path: str = ""):
        active["n"] += 1
        active["peak"] = max(active["peak"], active["n"])
        try:
            time.sleep(0.06)
            return {"success": True, "content": f"contents of {file_path}"}
        finally:
            active["n"] -= 1

    te = ToolExecutor()
    te.set_auto_approve(True)
    te.register_custom_tool("read_file", _slow_read, is_read_only=True)

    gw = _ScriptedGateway([
        NormalizedMessage(
            role="assistant",
            content="",
            reasoning="Let me read both files in parallel.",
            tool_calls=[
                {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": {"file_path": "a.py"}}},
                {"id": "c2", "type": "function", "function": {"name": "read_file", "arguments": {"file_path": "b.py"}}},
            ],
        ),
        NormalizedMessage(role="assistant", content="Both files checked."),
    ])
    agent = _DummyAgent(tmp_path, gw, te)
    agent.internal_tools = [_tool_schema("read_file")]
    orch = ChatOrchestrator(agent)
    orch._hook_system.add_hook(
        name="test_before",
        hook_point=HookPoint.BEFORE_TOOL_EXECUTION,
        hook_fn=lambda ctx: hook_events.append(("before", ctx.tool_name)) or HookResult(action=HookAction.CONTINUE),
    )
    orch._hook_system.add_hook(
        name="test_after",
        hook_point=HookPoint.AFTER_TOOL_EXECUTION,
        hook_fn=lambda ctx: hook_events.append(("after", ctx.tool_name)) or HookResult(action=HookAction.CONTINUE),
    )

    emitter = StreamEmitter()
    assert not hasattr(orch, "_progressive_compressor")  # legacy compressor retired
    out = asyncio.run(orch.run("Compare a.py and b.py", session_id="s1", emitter=emitter))

    assert out == "Both files checked."
    assert active["peak"] == 2
    tool_msgs = [m for m in agent.get_session("s1").messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"]  # order preserved!
    assert ("before", "read_file") in hook_events and ("after", "read_file") in hook_events
    # Reasoning echo attached to the progressing assistant tool turn
    asst_msgs = [m for m in agent.get_session("s1").messages if m.get("role") == "assistant"]
    assert asst_msgs[0].get("reasoning") == "Let me read both files in parallel."
    # Check emitter recorded TOOL_CALL_START/END and DONE
    ev_types = []
    while not emitter._queue.empty():
        ev_types.append(emitter._queue.get_nowait().type)
    assert StreamEventType.TOOL_CALL_START in ev_types
    assert StreamEventType.TOOL_CALL_END in ev_types
    assert StreamEventType.DONE in ev_types


def test_orchestrator_serializes_uncached_approvals_and_propagates_session_grant(tmp_path: Path):
    in_prompt = {"n": 0, "max": 0, "count": 0}

    async def _approval_cb(_sid, tool_name, _args):
        in_prompt["n"] += 1
        in_prompt["max"] = max(in_prompt["max"], in_prompt["n"])
        in_prompt["count"] += 1
        await asyncio.sleep(0.03)
        in_prompt["n"] -= 1
        return ApprovalDecision.ALLOW_SESSION

    te = ToolExecutor()
    te.set_callbacks(on_tool_approval=_approval_cb)
    te.register_custom_tool("web_search", lambda query="": {"success": True, "content": f"res:{query}"}, requires_approval=True)

    gw = _ScriptedGateway([
        NormalizedMessage(
            role="assistant",
            content="",
            tool_calls=[
                {"id": "w1", "type": "function", "function": {"name": "web_search", "arguments": {"query": "one"}}},
                {"id": "w2", "type": "function", "function": {"name": "web_search", "arguments": {"query": "two"}}},
            ],
        ),
        NormalizedMessage(role="assistant", content="Done searching."),
    ])
    agent = _DummyAgent(tmp_path, gw, te)
    agent.internal_tools = [_tool_schema("web_search")]
    orch = ChatOrchestrator(agent)

    out = asyncio.run(orch.run("Search both", session_id="s_appr"))
    assert out == "Done searching."
    assert in_prompt["max"] == 1  # never overlapped!
    assert in_prompt["count"] == 1  # ALLOW_SESSION propagated immediately to w2!


def test_orchestrator_xml_recovery_and_invalid_json_diagnostic(tmp_path: Path):
    te = ToolExecutor()
    te.set_auto_approve(True)
    te.register_custom_tool("echo_tool", lambda msg="": {"success": True, "content": f"echo:{msg}"}, is_read_only=True)

    gw = _ScriptedGateway([
        # XML tool call
        NormalizedMessage(role="assistant", content="<tool_call><function=echo_tool><parameter=msg>hi</parameter></function></tool_call>"),
        # Malformed JSON collision
        NormalizedMessage(
            role="assistant",
            content="",
            tool_calls=[{"id": "bad1", "type": "function", "function": {"name": "echo_tool", "arguments": '{"msg":"a"}{"msg":"b"}'}}],
        ),
        NormalizedMessage(role="assistant", content="Recovered cleanly."),
    ])
    agent = _DummyAgent(tmp_path, gw, te)
    agent.internal_tools = [_tool_schema("echo_tool")]
    orch = ChatOrchestrator(agent)
    out = asyncio.run(orch.run("Test recovery", session_id="s_xml"))
    assert out == "Recovered cleanly."
    tool_msgs = [m for m in agent.get_session("s_xml").messages if m.get("role") == "tool"]
    assert tool_msgs[0]["content"] == "echo:hi"
    assert "}{" in tool_msgs[1]["content"]


def test_orchestrator_server_cap_and_reasoning_only_and_narrated_retry(tmp_path: Path):
    te = ToolExecutor()
    te.set_auto_approve(True)
    te.register_custom_tool("ping", lambda: {"success": True, "content": "pong"}, is_read_only=True)

    gw = _ScriptedGateway([
        # 1. Hard server cap on write_file -> nudged with write_file_chunked
        IncompleteOutput("capped", server_capped=True, effective_cap=4096, partial_tool_names=["write_file"]),
        # 2. Reasoning-only empty reply -> retried with raised max_tokens
        NormalizedMessage(role="assistant", content="", reasoning="thinking hard...", finish_reason="length"),
        # 3. Narrated next step -> nudged to actually emit the tool call
        NormalizedMessage(role="assistant", content="Let me check with ping first."),
        # 4. Actually invokes ping
        NormalizedMessage(
            role="assistant",
            content="",
            tool_calls=[{"id": "p1", "type": "function", "function": {"name": "ping", "arguments": {}}}],
        ),
        NormalizedMessage(role="assistant", content="Pong received."),
    ])
    agent = _DummyAgent(tmp_path, gw, te)
    agent.internal_tools = [_tool_schema("ping")]
    orch = ChatOrchestrator(agent)
    out = asyncio.run(orch.run("Check ping", session_id="s_rec"))
    assert out == "Pong received."
    # Check call 2 received write_file(sections=...) chunking guidance
    c2_sys = "\n".join(str(m.get("content", "")) for m in gw.calls[1]["messages"])
    assert "write_file(" in c2_sys and "sections=" in c2_sys
    # Check call 3 got raised max_tokens after reasoning-only truncation
    assert gw.calls[2].get("max_tokens") is not None and gw.calls[2]["max_tokens"] > 8192
    # Check call 4 got narrated-next-step nudge
    c4_sys = "\n".join(str(m.get("content", "")) for m in gw.calls[3]["messages"])
    assert "described your next step" in c4_sys.lower()


def test_orchestrator_approach_pivot_reflection_and_wrap_up(tmp_path: Path):
    te = ToolExecutor()
    te.set_auto_approve(True)
    te.register_custom_tool("stuck_tool", lambda: {"success": True, "content": "same"}, is_read_only=True)
    te.register_custom_tool("alt_tool", lambda: {"success": True, "content": "solved!"}, is_read_only=True)

    # Loop stop triggers at 5 repeats -> reflection call (tools=None) -> model pivots to alt_tool!
    gw = _ScriptedGateway([
        NormalizedMessage(role="assistant", content="", tool_calls=[{"id": "1", "type": "function", "function": {"name": "stuck_tool", "arguments": {}}}]),
        NormalizedMessage(role="assistant", content="", tool_calls=[{"id": "2", "type": "function", "function": {"name": "stuck_tool", "arguments": {}}}]),
        NormalizedMessage(role="assistant", content="", tool_calls=[{"id": "3", "type": "function", "function": {"name": "stuck_tool", "arguments": {}}}]),
        NormalizedMessage(role="assistant", content="", tool_calls=[{"id": "4", "type": "function", "function": {"name": "stuck_tool", "arguments": {}}}]),
        NormalizedMessage(role="assistant", content="", reasoning="old loop thought", tool_calls=[{"id": "5", "type": "function", "function": {"name": "stuck_tool", "arguments": {}}}]),
        # Reflection step (must receive tools=None!)
        NormalizedMessage(role="assistant", content="1. Root cause: repeating stuck_tool.\n2. Different approach: use alt_tool.\n3. Immediate next action: call alt_tool."),
        # Pivoted execution!
        NormalizedMessage(role="assistant", content="", tool_calls=[{"id": "6", "type": "function", "function": {"name": "alt_tool", "arguments": {}}}]),
        NormalizedMessage(role="assistant", content="Finished via alt_tool."),
    ])
    agent = _DummyAgent(tmp_path, gw, te, max_iterations=15)
    agent.internal_tools = [_tool_schema("stuck_tool"), _tool_schema("alt_tool")]
    orch = ChatOrchestrator(agent)
    out = asyncio.run(orch.run("Solve task", session_id="s_piv"))
    assert out == "Finished via alt_tool."
    # Verify reflection call paused tools (tools=None)
    assert any(c["tools"] is None for c in gw.calls)
    # Verify [Internal recovery plan] was recorded
    assert any("[Internal recovery plan]" in str(m.get("content", "")) for m in agent.get_session("s_piv").messages)
    # Verify stale reasoning echo on the stuck turn was dropped during pivot
    assert not any(
        m.get("role") == "assistant" and m.get("reasoning") == "old loop thought"
        for m in agent.get_session("s_piv").messages
    )


def test_orchestrator_premature_finish_and_413_reactive_compact(tmp_path: Path):
    te = ToolExecutor()
    te.set_auto_approve(True)
    gw = _ScriptedGateway([
        NormalizedMessage(role="assistant", content="All done!"),
        NormalizedMessage(role="assistant", content="Checked milestone and verified done."),
    ])
    agent = _DummyAgent(tmp_path, gw, te)
    orch = ChatOrchestrator(agent)
    # Pre-initialize context session and attach an unchecked milestone
    asyncio.run(agent.context_engine.prepare_messages(agent.get_session("s_pm").messages, session_id="s_pm"))
    state = agent.context_engine.get_session_context("s_pm")["working_state"]
    state.set_goal_for_turn("Finish the report")
    state.set_plan_milestones("- [ ] Write report\n- [ ] Verify output")

    out = asyncio.run(orch.run("Finish the report", session_id="s_pm"))
    assert out == "Checked milestone and verified done."
    assert len(gw.calls) == 2
    assert "VERIFY BEFORE FINISHING" in "\n".join(str(m.get("content", "")) for m in gw.calls[1]["messages"])

    # Reactive 413 path uses ContextManager.force_compact directly
    gw2 = _ScriptedGateway([
        RuntimeError("HTTP 413 Payload Too Large"),
        NormalizedMessage(role="assistant", content="Recovered after compaction."),
    ])
    agent2 = _DummyAgent(tmp_path, gw2, te)
    orch2 = ChatOrchestrator(agent2)
    with patch.object(agent2.context_engine, "force_compact", return_value=True) as mock_fc:
        out2 = asyncio.run(orch2.run("Big prompt", session_id="s_413"))
    assert out2 == "Recovered after compaction."
    assert mock_fc.call_count == 1
