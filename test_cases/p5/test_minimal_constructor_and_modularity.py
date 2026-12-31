"""Regression tests for minimal Agent/variant constructors, AgentPlugin protocol,
symmetric storage attachment, thin DatabaseBackend/MediaBackend contracts,
execution-log persistence, and extracted collaborator modularity.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Dict, List, Optional

import pytest

from logicore import (
    Agent,
    AgentPlugin,
    BasicAgent,
    CopilotAgent,
    MCPAgent,
    SmartAgent,
)
from logicore.memory import PersistentMemory
from logicore.providers.base import LLMProvider, ProviderCapability
from logicore.storage import (
    DatabaseBackend,
    LocalMediaBackend,
    MediaBackend,
    SqliteBackend,
    StorageManager,
)


class _DummyProvider(LLMProvider):
    def __init__(self):
        super().__init__(api_key="test", model_name="dummy-model")
        self.model_name = "dummy-model"

    @property
    def provider_name(self) -> str:
        return "dummy"

    def get_model_name(self) -> str:
        return self.model_name

    def supports(self, capability: ProviderCapability) -> bool:
        return capability == ProviderCapability.TOOL_CALLING

    async def chat(self, messages, tools=None, **kwargs):
        raise NotImplementedError

    async def chat_stream(self, messages, tools=None, **kwargs):
        raise NotImplementedError
        yield  # pragma: no cover


class _InMemoryCloudDB(DatabaseBackend):
    """Minimal 9-method custom DatabaseBackend simulating a cloud DB plugin.

    Deliberately does NOT override save_execution_log / load_execution_log so
    we prove the default metadata-backed hooks work automatically.
    """

    def __init__(self):
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._messages: Dict[str, List[Dict[str, Any]]] = {}
        self._telemetry: Dict[str, Dict[str, Any]] = {}

    def create_session(
        self,
        session_id: str,
        provider: str = "",
        model: str = "",
        description: str = "",
    ) -> None:
        self._sessions.setdefault(
            session_id,
            {
                "session_id": session_id,
                "provider": provider,
                "model": model,
                "description": description,
                "context": None,
            },
        )

    def session_exists(self, session_id: str) -> bool:
        return session_id in self._sessions

    def save_messages(self, session_id: str, messages: List[Dict[str, Any]]) -> None:
        self._messages[session_id] = [dict(m) for m in messages]

    def load_messages(self, session_id: str) -> Optional[List[Dict[str, Any]]]:
        msgs = self._messages.get(session_id)
        return [dict(m) for m in msgs] if msgs is not None else None

    def update_session(
        self,
        session_id: str,
        description: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        has_attachments: Optional[bool] = None,
        snapshot_path: Optional[str] = None,
        context: Optional[str] = None,
    ) -> None:
        row = self._sessions.setdefault(session_id, {"session_id": session_id})
        for key, val in (
            ("description", description),
            ("provider", provider),
            ("model", model),
            ("has_attachments", has_attachments),
            ("snapshot_path", snapshot_path),
            ("context", context),
        ):
            if val is not None:
                row[key] = val

    def list_sessions(self, limit: int = 50) -> List[Dict[str, Any]]:
        return list(self._sessions.values())[:limit]

    def delete_session(self, session_id: str) -> bool:
        existed = session_id in self._sessions
        self._sessions.pop(session_id, None)
        self._messages.pop(session_id, None)
        self._telemetry.pop(session_id, None)
        return existed

    def save_telemetry(
        self,
        session_id: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        reasoning_tokens: int = 0,
        tool_calls: int = 0,
        api_calls: int = 0,
        estimated_cost_usd: float = 0,
        cost_status: str = "unknown",
    ) -> None:
        self._telemetry[session_id] = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read_tokens,
            "cache_write_tokens": cache_write_tokens,
            "reasoning_tokens": reasoning_tokens,
            "tool_calls": tool_calls,
            "api_calls": api_calls,
            "estimated_cost_usd": estimated_cost_usd,
            "cost_status": cost_status,
        }

    def load_telemetry(self, session_id: str) -> Optional[Dict[str, Any]]:
        t = self._telemetry.get(session_id)
        return dict(t) if t is not None else None


CORE_AGENT_PARAMS = {
    "provider",
    "model",
    "api_key",
    "endpoint",
    "system_prompt",
    "max_iterations",
    "model_config",
}


class TestMinimalConstructors:
    @pytest.mark.parametrize("cls", [Agent, SmartAgent, CopilotAgent])
    def test_core_agents_have_minimal_7_arg_init(self, cls):
        params = [p for p in inspect.signature(cls.__init__).parameters if p != "self"]
        assert set(params) == CORE_AGENT_PARAMS
        assert len(params) == 7

    def test_basic_agent_has_only_core_plus_identity_args(self):
        params = [p for p in inspect.signature(BasicAgent.__init__).parameters if p != "self"]
        assert set(params) == CORE_AGENT_PARAMS | {"name", "description", "tools"}

    def test_mcp_agent_has_only_core_plus_mcp_identity_args(self):
        params = [p for p in inspect.signature(MCPAgent.__init__).parameters if p != "self"]
        expected_mcp = {
            "session_timeout",
            "mcp_config_path",
            "mcp_config",
            "deferred_tools",
            "tool_threshold",
        }
        assert set(params) == CORE_AGENT_PARAMS | expected_mcp

    @pytest.mark.parametrize("cls", [Agent, SmartAgent, CopilotAgent, MCPAgent, BasicAgent])
    def test_removed_kwargs_raise_type_error(self, cls):
        prov = _DummyProvider()
        with pytest.raises(TypeError):
            cls(provider=prov, debug=True)
        with pytest.raises(TypeError):
            cls(provider=prov, telemetry=True)
        with pytest.raises(TypeError):
            cls(provider=prov, storage=None)


class TestAgentPluginProtocol:
    def test_builtin_plugins_satisfy_runtime_protocol(self, tmp_path):
        mem = PersistentMemory()
        mgr = StorageManager.from_backends(db=SqliteBackend(str(tmp_path / "s.db")))
        assert isinstance(mem, AgentPlugin)
        assert isinstance(mgr, AgentPlugin)

    def test_custom_plugin_attach_and_detach(self):
        events: List[str] = []

        class _AuditPlugin:
            def attach_to(self, agent: Any) -> None:
                events.append(f"attach:{type(agent).__name__}")

            def detach_from(self, agent: Any) -> None:
                events.append(f"detach:{type(agent).__name__}")

        plugin = _AuditPlugin()
        assert isinstance(plugin, AgentPlugin)

        agent = Agent(provider=_DummyProvider())
        assert agent.use(plugin) is agent
        assert agent.unuse(plugin) is agent
        assert events == ["attach:Agent", "detach:Agent"]


class TestThinStorageContractsAndSymmetry:
    def test_abc_abstract_method_counts_remain_thin(self):
        assert len(DatabaseBackend.__abstractmethods__) == 9
        assert len(MediaBackend.__abstractmethods__) == 4

    def test_symmetric_use_preserves_both_tiers(self, tmp_path):
        db1 = SqliteBackend(str(tmp_path / "a.db"))
        media1 = LocalMediaBackend(str(tmp_path / "media_a"))
        a1 = Agent(provider=_DummyProvider()).use(media1).use(db1)
        assert a1._storage is not None
        assert a1._storage.media is media1
        assert a1._storage.db is db1

        db2 = SqliteBackend(str(tmp_path / "b.db"))
        media2 = LocalMediaBackend(str(tmp_path / "media_b"))
        a2 = Agent(provider=_DummyProvider()).use(db2).use(media2)
        assert a2._storage is not None
        assert a2._storage.db is db2
        assert a2._storage.media is media2

    def test_tier_scoped_unuse_preserves_other_tier(self, tmp_path):
        db = SqliteBackend(str(tmp_path / "c.db"))
        media = LocalMediaBackend(str(tmp_path / "media_c"))
        agent = Agent(provider=_DummyProvider()).use(db).use(media)

        # Detach media only -> db stays attached
        agent.unuse(media)
        assert agent._storage is not None
        assert agent._storage.media is None
        assert agent._storage.db is db

        # Detach db -> storage clears cleanly
        agent.unuse(db)
        assert agent._storage is None

    def test_execution_log_persists_on_minimal_9_method_custom_db(self):
        custom_db = _InMemoryCloudDB()
        agent1 = Agent(provider=_DummyProvider()).use(custom_db)
        session = agent1.get_session("cloud-s1")
        session.messages.append({"role": "user", "content": "check status"})
        agent1._execution_logs["cloud-s1"] = [
            "[ok] datetime(operation=now)",
            "[ok] read_file(file_path=a.py)",
        ]

        agent1._persist_session("cloud-s1")

        # Fresh agent reading from the same thin cloud DB restores execution_log
        agent2 = Agent(provider=_DummyProvider()).use(custom_db)
        restored = agent2._restore_session_from_storage("cloud-s1")
        assert restored is not None
        assert agent2._execution_logs["cloud-s1"] == [
            "[ok] datetime(operation=now)",
            "[ok] read_file(file_path=a.py)",
        ]

    def test_execution_log_persists_on_sqlite_backend(self, tmp_path):
        db_path = str(tmp_path / "exec_log.db")
        agent1 = Agent(provider=_DummyProvider()).use(SqliteBackend(db_path))
        session = agent1.get_session("sql-s1")
        session.messages.append({"role": "user", "content": "hi"})
        agent1._execution_logs["sql-s1"] = ["[ok] list_files(directory=.)"]

        agent1._persist_session("sql-s1")

        agent2 = Agent(provider=_DummyProvider()).use(SqliteBackend(db_path))
        restored = agent2._restore_session_from_storage("sql-s1")
        assert restored is not None
        assert agent2._execution_logs["sql-s1"] == ["[ok] list_files(directory=.)"]


class TestFluentConfigurationAndVariants:
    def test_basic_agent_forwards_fluent_configure_methods(self, tmp_path):
        ba = BasicAgent(
            name="Helper",
            description="Focused helper",
            provider=_DummyProvider(),
        )
        chained = (
            ba.configure_telemetry(telemetry=True, debug=False)
            .configure_permissions(workspace_root=str(tmp_path))
            .configure_context(save_transcripts=False)
            .configure_prompt(custom_instructions="Be concise.")
            .configure_tools(tools=["datetime"])
        )
        assert chained is ba
        assert ba._agent.telemetry_enabled is True
        assert "Be concise." in ba._agent.system_prompt
        tool_names = [t["function"]["name"] for t in ba._agent.internal_tools]
        assert "datetime" in tool_names

    def test_smart_agent_configure_tools_replaces_default_preset(self):
        sa = SmartAgent(provider=_DummyProvider())
        assert len(sa.internal_tools) > 1
        sa.configure_tools(tools=["datetime"], replace=True)
        tool_names = [t["function"]["name"] for t in sa.internal_tools]
        assert tool_names == ["datetime"]

    def test_configure_skills_resolves_extra_skill_roots(self, tmp_path):
        skill_root = tmp_path / "my_skills"
        sdir = skill_root / "deploy-check"
        sdir.mkdir(parents=True)
        (sdir / "SKILL.md").write_text(
            "---\nname: deploy-check\ndescription: Pre-deploy checklist\n---\n\nRun tests first.\n",
            encoding="utf-8",
        )
        agent = Agent(provider=_DummyProvider()).configure_skills(
            skill_roots=[str(skill_root)],
            skills=["deploy-check"],
        )
        assert any(s.name == "deploy-check" for s in agent.skills)
