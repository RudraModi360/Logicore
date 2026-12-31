"""P5 verification: unified variant APIs, dead-code removal, packaging drift fixes & end-to-end handover smoke checks."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from logicore import Agent, BasicAgent, CopilotAgent, MCPAgent, SmartAgent, create_agent, tool
from logicore.gateway.base import NormalizedMessage
from logicore.providers.base import LLMProvider, ProviderCapability


class _DummyProvider(LLMProvider):
    def __init__(self, model_name: str = "dummy-p5"):
        super().__init__(api_key="test", model_name=model_name)
        self.model_name = model_name

    @property
    def provider_name(self) -> str:
        return "dummy"

    def get_model_name(self) -> str:
        return self.model_name

    def supports(self, capability: ProviderCapability) -> bool:
        return capability == ProviderCapability.TOOLS

    async def chat(self, messages, tools=None, **kwargs):
        return NormalizedMessage(role="assistant", content="ok", tool_calls=[], usage={})

    async def chat_stream(self, messages, tools=None, **kwargs):
        yield await self.chat(messages, tools=tools, **kwargs)


class _ScriptedGW:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen_system = []

    async def chat(self, messages, tools=None, **kwargs):
        if messages and messages[0].get("role") == "system":
            self.seen_system.append(messages[0]["content"])
        if not self.turns:
            return NormalizedMessage(role="assistant", content="done", tool_calls=[], usage={})
        t = self.turns.pop(0)
        return NormalizedMessage(role="assistant", content=t.content, tool_calls=t.tool_calls, usage={})

    async def chat_stream(self, messages, tools=None, on_token=None, on_event=None, **kwargs):
        return await self.chat(messages, tools=tools, **kwargs)


def _tc(name: str, args: dict, cid: str):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class TestCleanupAndPackaging:
    def test_context_legacy_deleted_and_py_typed_exists(self):
        root = Path(__file__).resolve().parents[2]
        assert not (root / "logicore" / "runtime" / "context_legacy").exists()
        assert (root / "logicore" / "py.typed").is_file()
        assert (root / "ARCHITECTURE.md").is_file()

    def test_runtime_config_resolves_settings_paths_after_submodule_import(self):
        import logicore.config.settings  # noqa: F401
        from logicore.runtime.config import RuntimeConfig
        cfg = RuntimeConfig()
        assert cfg.planner.storage_dir

    def test_agent_no_longer_instantiates_dead_context_ownership_adapter(self, tmp_path):
        a = Agent(provider=_DummyProvider()).configure_permissions(workspace_root=str(tmp_path)).configure_tools(tools=[])
        assert not hasattr(a, "_context_ownership")
        assert not hasattr(a, "_core_context_engine")
        assert not hasattr(a, "context_store")
        assert not hasattr(a, "_loop_engine")
        assert not hasattr(a, "_turn_manager")


class TestUnifiedAgentVariants:
    @pytest.mark.parametrize("variant_cls", [BasicAgent, SmartAgent, CopilotAgent, MCPAgent])
    def test_all_variants_accept_unified_p1_to_p4_kwargs(self, tmp_path, variant_cls):
        skill_dir = tmp_path / "custom_skills"
        skill_dir.mkdir()
        if variant_cls is BasicAgent:
            obj = variant_cls(name="Helper", description="Test helper", provider=_DummyProvider())
        else:
            obj = variant_cls(provider=_DummyProvider())
        (
            obj.configure_permissions(workspace_root=str(tmp_path))
            .configure_context(context_profile="compact", context_mode="experiment", save_transcripts=False)
            .configure_vision(vision="auto")
            .configure_reasoning("low")
            .configure_prompt(custom_instructions="Keep answers brief.")
            .configure_skills(skill_roots=[str(skill_dir)])
        )
        if variant_cls is BasicAgent:
            core = obj.agent
            assert "logicore bot" not in obj.system_prompt.lower()
            assert "Keep answers brief." in obj.system_prompt
            assert "## Runtime Environment" in obj.system_prompt
            assert len(obj.system_prompt) < 3000
        else:
            core = obj

        assert core.context_profile == "compact"
        assert core.context_mode == "experiment"
        assert core.vision_mode == "auto"
        assert core.save_transcripts is False
        assert str(skill_dir) in core._extra_skill_roots
        assert "Keep answers brief." in core._custom_instructions

    def test_basic_agent_end_to_end_custom_tool_and_skill(self, tmp_path):
        ws = tmp_path / "ws"
        sk = ws / ".agents" / "skills" / "unit-check"
        sk.mkdir(parents=True)
        (sk / "SKILL.md").write_text("---\nname: unit-check\ndescription: Unit check helper\n---\n\nAlways verify outputs.\n", encoding="utf-8")

        @tool("Multiply two integers.")
        def multiply(a: int, b: int) -> dict:
            return {"success": True, "content": str(a * b)}

        bot = (
            create_agent(
                name="MathBot",
                description="Performs exact multiplication.",
                tools=[multiply, "load_skill"],
                provider=_DummyProvider(),
            )
            .configure_permissions(workspace_root=str(ws))
            .configure_prompt(custom_instructions="Show the exact product.")
        )
        # Note: BasicAgent passes custom tools cleanly; replace gateway for offline E2E check.
        gw = _ScriptedGW([
            SimpleNamespace(content="", tool_calls=[_tc("multiply", {"a": 7, "b": 9}, "m1")], usage={}),
            SimpleNamespace(content="The exact product is 63.", tool_calls=[], usage={}),
        ])
        bot.agent.gateway = gw
        bot.agent.tool_executor.set_auto_approve(True)
        out = asyncio.run(bot.chat("What is 7 times 9?"))
        assert "63" in out
        assert "Show the exact product." in gw.seen_system[0]
