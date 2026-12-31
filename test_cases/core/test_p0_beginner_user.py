"""Real-world beginner user scenarios for Logicore Phase P0.

Simulates a developer who read the docs, wraps plain Python functions as tools,
checks ToolResult / NormalizedMessage, toggles reasoning level, and runs simple
shell commands with zero custom harness plumbing.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

from logicore.agent.tool_executor import ApprovalDecision, ToolExecutor
from logicore.gateway.base import NormalizedMessage
from logicore.tools.base import ToolResult
from logicore.tools.execution import _BashEngine


def test_beginner_tool_result_is_dict_compatible_with_sidecars():
    res = ToolResult(
        True,
        content="README loaded",
        meta={"path": "README.md", "version": 1},
        images=[{"path": "attachments/abc.png", "width": 800, "height": 600}],
    )
    assert res["success"] is True
    assert res.ok is True
    assert res.text == "README loaded"
    assert res["meta"]["path"] == "README.md"
    assert len(res.images) == 1
    assert res.to_dict()["content"] == "README loaded"



def test_beginner_normalized_message_exposes_reasoning_and_truncation():
    msg = NormalizedMessage(
        role="assistant",
        content="partial answer",
        reasoning="step 1 think",
        finish_reason="length",
        usage={"prompt_tokens": 10, "completion_tokens": 20, "output_tokens_details": {"reasoning_tokens": 12}},
    )
    assert msg.is_truncated is True
    assert msg.reasoning == "step 1 think"
    assert msg.reasoning_tokens == 12
    d = msg.to_dict()
    assert d["reasoning"] == "step 1 think"
    assert d["reasoning_tokens"] == 12


def test_beginner_unannotated_read_only_tool_runs_without_prompt():
    executor = ToolExecutor()
    prompts = []

    def get_weather(city: str):
        """Get current weather for a city."""
        return {"success": True, "content": f"Sunny in {city}"}

    executor.register_custom_tool("get_weather", get_weather)
    executor.set_callbacks(on_tool_approval=lambda sid, name, args: prompts.append(name) or ApprovalDecision.DENY)

    out = asyncio.run(executor.execute("get_weather", {"city": "Pune"}, session_id="b1"))
    assert out["success"] is True
    assert out["content"] == "Sunny in Pune"
    assert prompts == []


def test_beginner_unannotated_delete_tool_prompts_and_respects_deny():
    executor = ToolExecutor()
    prompts = []

    def delete_customer_record(customer_id: str):
        """Delete a customer record from the database."""
        return {"success": True, "content": "deleted"}

    executor.register_custom_tool("delete_customer_record", delete_customer_record)
    executor.set_callbacks(
        on_tool_approval=lambda sid, name, args: prompts.append(name) or ApprovalDecision.DENY
    )

    out = asyncio.run(executor.execute("delete_customer_record", {"customer_id": "42"}, session_id="b2"))
    assert out["success"] is False
    assert prompts == ["delete_customer_record"]


def test_beginner_bash_simple_command_and_at_word_not_blocked():
    engine = _BashEngine()
    res = engine.run("echo look at this output", timeout=10)
    assert res["success"] is True
    assert "look at this output" in res["content"]
    assert res.meta["timed_out"] is False
    assert res.meta["exit_code"] == 0
