"""Contract tests for Logicore tool consolidation, unified planning & presets."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

from logicore import Agent, BasicAgent, CopilotAgent, MCPAgent, SmartAgent
from logicore.agent.tool_registrar import verify_prompt_tools
from logicore.gateway.gateway import ProviderGateway
from logicore.tools.registry import (
    ALWAYS_ON_TOOLS,
    APPROVAL_REQUIRED_TOOLS,
    DANGEROUS_TOOLS,
    SAFE_TOOLS,
    TOOL_PRESETS,
    ToolRegistry,
    builtin_tool_names,
)

DELETED_TOOLS = {
    "notes",
    "think",
    "convert_document",
    "read_document",
    "image_search",
    "media_search",
    "merge_pdfs",
    "split_pdf",
    "verify_plan_execution",
    "enter_plan_mode",
    "submit_plan",
    "exit_plan_mode",
    "update_plan_progress",
    "view_plan",
    "task_create",
    "task_get",
    "task_update",
    "task_list",
    "task_next",
    "write_file_chunked",
}

UNIFIED_MEMORY_TOOLS = {
    "update_plan",
    "mark_milestone",
    "save_note",
    "search_history",
    "read_history",
}


def _mock_provider():
    p = MagicMock(spec=["provider_name", "model_name"])
    p.provider_name = "mock"
    p.model_name = "mock-model"
    return p


def _tool_names(agent) -> set[str]:
    target = getattr(agent, "_agent", agent)
    return {
        t.get("function", {}).get("name")
        for t in (target.internal_tools or [])
        if isinstance(t, dict) and t.get("function", {}).get("name")
    }


def _with_mock_gw():
    return (
        patch("logicore.gateway.gateway.get_gateway_for_provider", return_value=MagicMock(spec=ProviderGateway)),
        patch("logicore.runtime.token_estimation.get_model_context_window", return_value=128000),
    )


def test_no_deleted_or_legacy_tools_registered():
    names = set(builtin_tool_names())
    assert not (names & DELETED_TOOLS), f"Unexpected legacy tools still registered: {names & DELETED_TOOLS}"
    assert set(ToolRegistry(preset="full").tool_names) == names


def test_retired_presets_removed():
    assert "lightweight" not in TOOL_PRESETS
    assert "webdev" not in TOOL_PRESETS
    assert set(TOOL_PRESETS.keys()) == {"chatbot", "smart", "copilot", "mcp", "minimal", "full"}


def test_permission_tier_completeness_and_disjointness():
    names = set(builtin_tool_names())
    safe, approval, dangerous = set(SAFE_TOOLS), set(APPROVAL_REQUIRED_TOOLS), set(DANGEROUS_TOOLS)
    assert safe & approval == set()
    assert safe & dangerous == set()
    assert approval & dangerous == set()
    assert safe | approval | dangerous == names
    assert ALWAYS_ON_TOOLS == ["load_skill"]


def test_agent_base_has_zero_default_tools():
    p1, p2 = _with_mock_gw()
    with p1, p2:
        agent = Agent(provider=_mock_provider())
        assert agent.internal_tools == []
        assert agent.supports_tools is False


def test_basic_agent_default_chatbot_preset_and_prompt():
    p1, p2 = _with_mock_gw()
    with p1, p2:
        agent = BasicAgent(provider=_mock_provider())
        assert _tool_names(agent) == {"web_search", "url_fetch", "datetime"}
        prompt = agent._agent.default_system_message
        assert "You have no tools available" not in prompt
        assert "web_search" in prompt
        assert "url_fetch" in prompt
        assert "datetime" in prompt
        assert "task_create" not in prompt
        assert "enter_plan_mode" not in prompt
        assert not agent._agent.skills


def test_basic_agent_custom_tools_no_chatbot_leak():
    def my_calc(expression: str) -> str:
        """Evaluate an expression."""
        return expression

    p1, p2 = _with_mock_gw()
    with p1, p2:
        agent = BasicAgent(provider=_mock_provider(), tools=[my_calc])
        assert _tool_names(agent) == {"my_calc"}


def test_smart_copilot_mcp_preset_parity():
    p1, p2 = _with_mock_gw()
    with p1, p2:
        smart = SmartAgent(provider=_mock_provider())
        copilot = CopilotAgent(provider=_mock_provider())
        mcp = MCPAgent(provider=_mock_provider())

        smart_names = _tool_names(smart)
        copilot_names = _tool_names(copilot)
        mcp_names = _tool_names(mcp)

        assert smart_names == set(TOOL_PRESETS["smart"])
        assert len(smart_names) == 16
        assert UNIFIED_MEMORY_TOOLS.issubset(smart_names)
        assert {"search_files", "search_text"}.issubset(smart_names)

        assert copilot_names == set(TOOL_PRESETS["copilot"])
        assert copilot_names == smart_names | {"delete_file"}
        assert len(copilot_names) == 17
        assert UNIFIED_MEMORY_TOOLS.issubset(copilot_names)

        assert mcp_names == set(TOOL_PRESETS["mcp"]) == smart_names
        assert mcp.tool_threshold == 15


def test_zero_phantom_tools_in_variant_prompts():
    p1, p2 = _with_mock_gw()
    with p1, p2:
        for cls in (BasicAgent, SmartAgent, CopilotAgent, MCPAgent):
            inst = cls(provider=_mock_provider())
            target = getattr(inst, "_agent", inst)
            phantoms = verify_prompt_tools(target, target.internal_tools, target.default_system_message)
            # Filter out dynamic MCP bridge search helper reference and English prose `match(`.
            phantoms = [p for p in phantoms if p not in {"tool_search_regex", "match"}]
            assert not phantoms, f"{cls.__name__} prompt has phantom tools: {phantoms}"
