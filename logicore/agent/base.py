"""
Agent: Core agent class - refactored for composability.

Uses extracted components:
- ToolExecutor: Tool execution and management
- ChatOrchestrator: Chat loop and LLM interaction
- InputEnricher: Input enrichment and reference resolution
- ProviderFactory: Provider creation and management
"""

import os
import re
import json
import uuid
import inspect
import asyncio
import contextvars
import copy
from contextlib import asynccontextmanager
from typing import List, Dict, Any, Callable, Optional, Union, Tuple
from datetime import datetime
import logging

from logicore.providers.base import LLMProvider
from logicore.providers.factory import create_provider
from logicore.config import settings
from logicore.gateway.gateway import ProviderGateway, get_resilient_gateway
from logicore.tools.registry import SAFE_TOOLS, TOOL_PRESETS, ALWAYS_ON_TOOLS
from logicore.config.prompts import get_system_prompt
from logicore.skills import Skill, SkillLoader
from logicore.telemetry.tracker import TelemetryTracker
from logicore.agent.session import AgentSession
from logicore.agent.tool_executor import ToolExecutor
from logicore.agent.chat_orchestrator import ChatOrchestrator
from logicore.agent.input_enricher import InputEnricher
from logicore.agent import (
    execution_summary as _exec_summary,
    skill_manager as _skill_mgr,
    storage_bridge as _storage_bridge,
    tool_registrar as _tool_reg,
)
from logicore.stream.emitter import StreamEmitter
from logicore.stream.result import AgentRunResult
from logicore.stream.events import StreamEvent, StreamEventType

logger = logging.getLogger(__name__)


class Agent:
    """
    A unified, modular AI Agent that supports:
    - Internal tools (filesystem, web, etc.)
    - External MCP tools (Excel, etc.)
    - Multi-session management
    - Custom tool registration
    
    Uses composable components for extensibility.
    """
    
    def __init__(
        self,
        provider: Union[LLMProvider, str] = "ollama",
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        endpoint: Optional[str] = None,
        system_prompt: Optional[str] = None,
        max_iterations: int = 40,
        model_config: Optional[Dict[str, Any]] = None,
    ):
        # Provider setup
        if isinstance(provider, str):
            self.provider = create_provider(provider, model, api_key, endpoint, model_config=model_config)
            self.model_name = model or "Default Model"
        else:
            self.provider = provider
            self.model_name = getattr(provider, "model_name", "Custom Provider")

        self.debug = False

        # Gateway (wrapped with ResilientGateway for retries, health tracking & failover)
        self.gateway: ProviderGateway = get_resilient_gateway(self.provider)

        # Prompt & core defaults
        self._custom_instructions = ""
        self._extra_skill_roots: List[str] = []
        self.role = "general"
        self.default_system_message = system_prompt or get_system_prompt(
            self.model_name,
            self.role,
            workspace_root=None,
            custom_instructions=self._custom_instructions,
        )
        self._custom_system_message = system_prompt
        self.max_iterations = max_iterations

        # Telemetry (off by default — enable via configure_telemetry())
        self.telemetry_enabled = False
        self.telemetry_tracker = TelemetryTracker(enabled=False)

        # Canonical token counters (always initialized — DB persistence needs them)
        self.session_input_tokens = 0
        self.session_output_tokens = 0
        self.session_cache_read_tokens = 0
        self.session_cache_write_tokens = 0
        self.session_reasoning_tokens = 0
        self.session_api_calls = 0
        self.session_estimated_cost_usd = 0.0
        self.session_cost_status = "unknown"
        self.session_cost_source = "none"

        # Per-session usage tracking (prevents cross-session bleed & double-counting)
        self._session_usage: Dict[str, Dict[str, Any]] = {}
        self._persisted_file_hashes: Dict[str, Dict[str, str]] = {}

        # Optional attachments (opt-in via .use(storage_or_plugin) or .attach_storage())
        self._storage = None
        self._memory = None
        self._persistent_memory_index: Optional[str] = None
        self._plugins: List[Any] = []

        # Model profile (Plan 01): resolve active model context window & tier
        from logicore.runtime.model_profile import ModelProfile
        self.model_config = model_config
        _provider_profile = getattr(self.provider, "model_profile", None)
        if model_config is not None:
            if (_provider_profile is not None
                    and getattr(self.provider, "model_config", None) == model_config):
                self.model_profile = _provider_profile
            else:
                self.model_profile = ModelProfile.resolve(self.model_name, model_config)
                try:
                    self.provider.model_config = model_config
                    self.provider.model_profile = self.model_profile
                except Exception as e:
                    logger.debug(f"[Agent] Could not sync model_profile onto provider: {e}")
        elif _provider_profile is not None:
            self.model_profile = _provider_profile
        else:
            self.model_profile = ModelProfile.resolve(self.model_name, None)

        # Context engine
        from logicore.runtime.config import RuntimeConfig
        _rt_config = RuntimeConfig.from_settings()
        self.runtime_config = _rt_config
        _rt_config.apply_model_profile(self.model_profile)
        _env_overrides = {
            "LOGICORE_PROTECTION_TOKENS": ("context.protection_threshold_tokens", int),
            "LOGICORE_MIN_PRUNABLE_TOKENS": ("context.min_prunable_tokens", int),
            "LOGICORE_HARD_LIMIT_MARGIN": ("context.hard_limit_margin", float),
            "LOGICORE_PRESERVE_RECENT_COUNT": ("context.preserve_recent_count", int),
            "LOGICORE_DISTILLATION_THRESHOLD": ("context.distillation_threshold_tokens", int),
            "LOGICORE_RESERVED_RESPONSE_CAP": ("context.reserved_response_cap", int),
        }
        for env_name, (attr_path, cast) in _env_overrides.items():
            raw = os.environ.get(env_name)
            if raw is None:
                continue
            try:
                val = cast(raw)
            except (TypeError, ValueError):
                continue
            obj = _rt_config
            parts = attr_path.split(".")
            for part in parts[:-1]:
                obj = getattr(obj, part)
            setattr(obj, parts[-1], val)

        from logicore.runtime.context.compat import ContextEngineAdapter
        self.context_mode = "experiment"
        self.context_policy = None
        self.context_profile = None
        self.save_transcripts = False
        self.context_engine = ContextEngineAdapter(agent=self, mode=self.context_mode)

        # Vision defaults (configure via configure_vision())
        self.vision_mode = "auto"
        self.vision_model = None
        self._vision_gateway: Optional[ProviderGateway] = None
        self._vision_gateway_built_for: Optional[Any] = None
        self._init_api_key = api_key
        self._init_endpoint = endpoint

        self.configure_context()

        # Reasoning defaults (configure via configure_reasoning())
        self._reasoning_level = "medium"
        self._reasoning_controller = None
        self.configure_reasoning("medium")

        # Task Management (lazy directories — zero disk writes on init)
        from logicore.tasks import ActivityTracker, SessionProgressWriter
        from logicore.config import settings
        self._task_base_dir = str(settings.paths.tasks_dir)
        self._active_session_id = contextvars.ContextVar(f"logicore_session_{id(self)}", default=None)
        self._task_managers = {}
        self._task_stores = {}
        self._task_tool_contexts = {}
        self._execution_logs = {}
        self._session_orchestrators = {}
        self._default_task_store = None
        self._default_task_manager = None
        self._default_task_tool_context = None
        self._activity_tracker = ActivityTracker()
        self._agent_id = f"agent-{id(self)}"
        self._session_progress_writers: Dict[str, SessionProgressWriter] = {}

        # Plan Mode (opt-in via configure_planning())
        self._plan_mode_enabled = False
        self._planner = None

        # Tool Management (workspace_root is scoped per-Agent via ToolContext)
        self.internal_tools = []
        self.disabled_tools = set()
        self.workspace_root = None

        # Composable components (override via Agent.from_components())
        self.tool_executor = ToolExecutor(
            debug=False,
            approval_timeout=120.0,
            allow_tools=None,
            workspace_root=None,
        )
        self.input_enricher = InputEnricher(
            workspace_root=None,
            debug=False,
            vision_available=lambda: self._is_vision_enabled(),
        )
        self._chat_orchestrator = ChatOrchestrator(agent=self, debug=False)

        # Skills Management (opt-in via configure_skills())
        self.skills: List[Skill] = []
        self._skill_tools_registered: set = set()

        # Session Management
        self.sessions: Dict[str, AgentSession] = {}
        self._session_locks: Dict[str, "asyncio.Lock"] = {}

        # Execution Tracking
        self.execution_log: List[str] = []

        # Tool support flag (no hidden tools loaded on bare Agent())
        self.supports_tools = False
        self.tools_disabled_reason = None

        # Callbacks
        self.callbacks = {
            "on_tool_start": None,
            "on_tool_end": None,
            "on_tool_approval": None,
            "on_final_message": None,
        }

        # Tool Approval Control
        self.auto_approve_all = False

    # === Modular Configuration & Factory API ===

    @classmethod
    def from_components(
        cls,
        provider: Union[LLMProvider, str] = "ollama",
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        endpoint: Optional[str] = None,
        system_prompt: Optional[str] = None,
        max_iterations: int = 40,
        model_config: Optional[Dict[str, Any]] = None,
        *,
        tool_executor: Optional[ToolExecutor] = None,
        chat_orchestrator: Optional[ChatOrchestrator] = None,
        input_enricher: Optional[InputEnricher] = None,
    ) -> "Agent":
        """Create an Agent with custom internal component overrides."""
        agent = cls(
            provider=provider,
            model=model,
            api_key=api_key,
            endpoint=endpoint,
            system_prompt=system_prompt,
            max_iterations=max_iterations,
            model_config=model_config,
        )
        if tool_executor is not None:
            if agent.workspace_root and not getattr(tool_executor, "workspace_root", None):
                tool_executor.workspace_root = agent.workspace_root
            agent.tool_executor = tool_executor
        if input_enricher is not None:
            agent.input_enricher = input_enricher
        if chat_orchestrator is not None:
            agent._chat_orchestrator = chat_orchestrator
        return agent

    def configure_telemetry(self, *, telemetry: bool = False, debug: bool = False) -> "Agent":
        """Configure telemetry tracking and optional debug logging (returns ``self``)."""
        self.debug = bool(debug)
        if self.debug:
            from logicore.logging_setup import setup_debug_logging
            setup_debug_logging()
        try:
            setattr(self.provider, "debug", self.debug)
        except Exception as e:
            logger.debug(f"Could not set debug attribute on provider: {e}")
        self.telemetry_enabled = bool(telemetry)
        self.telemetry_tracker = TelemetryTracker(enabled=self.telemetry_enabled)
        if getattr(self, "tool_executor", None) is not None:
            self.tool_executor.debug = self.debug
        if getattr(self, "input_enricher", None) is not None:
            self.input_enricher.debug = self.debug
        if getattr(self, "_chat_orchestrator", None) is not None:
            self._chat_orchestrator.debug = self.debug
        return self

    def configure_prompt(
        self,
        *,
        role: Optional[str] = None,
        custom_instructions: Optional[str] = None,
        system_prompt: Optional[str] = None,
    ) -> "Agent":
        """Configure role, custom instructions, or explicit system prompt (returns ``self``)."""
        if role is not None:
            self.role = role
        if custom_instructions is not None:
            self._custom_instructions = custom_instructions
        if system_prompt is not None:
            self._custom_system_message = system_prompt
            self.default_system_message = system_prompt
        else:
            self.default_system_message = get_system_prompt(
                self.model_name,
                self.role,
                workspace_root=self.workspace_root,
                custom_instructions=self._custom_instructions,
            )
        return self

    def configure_permissions(
        self,
        *,
        approval_timeout: Optional[float] = 120.0,
        allow_tools: Optional[set] = None,
        workspace_root: Optional[str] = None,
    ) -> "Agent":
        """Configure workspace confinement, approval timeout, and pre-approved tools (returns ``self``)."""
        if workspace_root is not None:
            self.workspace_root = os.path.realpath(workspace_root) if workspace_root else None
            if getattr(self, "input_enricher", None) is not None:
                self.input_enricher.workspace_root = workspace_root
            if getattr(self, "tool_executor", None) is not None:
                self.tool_executor.workspace_root = self.workspace_root
            if not self._custom_system_message:
                self.default_system_message = get_system_prompt(
                    self.model_name,
                    self.role,
                    workspace_root=self.workspace_root,
                    custom_instructions=self._custom_instructions,
                )
        if approval_timeout is None:
            _env_timeout = os.environ.get("LOGICORE_APPROVAL_TIMEOUT")
            if _env_timeout is not None:
                try:
                    approval_timeout = float(_env_timeout)
                except (ValueError, TypeError):
                    approval_timeout = 120.0
        if getattr(self, "tool_executor", None) is not None:
            if approval_timeout is not None:
                self.tool_executor.approval_timeout = approval_timeout
            if allow_tools is not None:
                self.set_allow_tools(allow_tools)
        return self

    def configure_context(
        self,
        *,
        context_policy: Optional[Dict[str, Any]] = None,
        context_profile: Optional[str] = None,
        context_mode: Optional[str] = None,
        save_transcripts: Optional[bool] = None,
        agent_id: Optional[str] = None,
    ) -> "Agent":
        """Configure context policy, profile, mode, transcript saving, and agent ID (returns ``self``)."""
        from logicore.runtime.context.policy import ContextV2Policy
        from logicore.runtime.context.policy_loader import PolicyLoader
        from logicore.runtime.context.policy_resolver import PolicyResolver

        if agent_id is not None:
            self._agent_id = agent_id
        if context_policy is not None:
            self.context_policy = context_policy
        if context_profile is not None:
            self.context_profile = context_profile
        if context_mode is not None:
            self.context_mode = context_mode
        if save_transcripts is not None:
            self.save_transcripts = bool(save_transcripts)

        _v2_policy = ContextV2Policy() if self.context_policy is None else PolicyLoader.from_mapping(self.context_policy)
        self.context_resolved_policy = PolicyResolver().resolve(
            session={"context_profile": self.context_profile} if self.context_profile else None,
            provider=self.provider,
            model=self.model_name,
            model_config=self.model_config,
            policy=_v2_policy,
        )
        self._context_diagnostics = self._build_context_diagnostics(_v2_policy)
        try:
            self.context_engine.mode = self.context_mode
            self.context_engine.policy = _v2_policy
        except Exception as exc:
            logger.debug(f"[Agent] Could not sync context_engine policy/mode: {exc}")
        self._context_diagnostics_lock = False
        return self

    def configure_vision(
        self,
        *,
        vision: str = "auto",
        vision_model: Optional[Union[LLMProvider, str]] = None,
    ) -> "Agent":
        """Configure vision routing mode and optional dedicated vision model (returns ``self``)."""
        self.vision_mode = str(vision or "auto").strip().lower()
        self.vision_model = vision_model
        self._vision_gateway = None
        self._vision_gateway_built_for = None
        return self

    def configure_reasoning(self, reasoning_level: str = "medium") -> "Agent":
        """Configure reasoning level and propagate to gateways supporting ``think`` (returns ``self``)."""
        self._reasoning_level = reasoning_level
        if getattr(self, "gateway", None) is not None and (
            hasattr(self.gateway, "think")
            or getattr(self.provider, "provider_name", "").lower() == "ollama"
        ):
            _think_enabled = reasoning_level not in ("off", "none", "disabled")
            try:
                setattr(self.gateway, "think", _think_enabled)
            except Exception as exc:
                logger.debug(f"[Agent] Could not set think on gateway: {exc}")
        try:
            from logicore.runtime.reasoning import ReasoningLevel, ReasoningConfig, ReasoningController
            level_map = {
                "minimal": ReasoningLevel.MINIMAL,
                "low": ReasoningLevel.LOW,
                "medium": ReasoningLevel.MEDIUM,
                "high": ReasoningLevel.HIGH,
                "deep": ReasoningLevel.DEEP,
            }
            config = ReasoningConfig(level=level_map.get(reasoning_level, ReasoningLevel.MEDIUM))
            self._reasoning_controller = ReasoningController(config)
        except ImportError:
            logger.debug("Ignored exception in logicore/agent/base.py:%d", 451, exc_info=True)
        return self

    def configure_planning(self, *, plan_mode: bool = False, load_plan_tools: bool = False) -> "Agent":
        """Configure optional plan mode and planning tools (returns ``self``)."""
        self._plan_mode_enabled = bool(plan_mode)
        if self._plan_mode_enabled and self._planner is None:
            try:
                from logicore.runtime.planner import PlanService
                self._planner = PlanService(project_dir=None)
            except ImportError:
                logger.debug("Ignored exception in logicore/agent/base.py:%d", 462, exc_info=True)
        if load_plan_tools:
            self._load_plan_tools_only()
            self._rebuild_system_prompt_with_tools()
        return self

    def configure_skills(
        self,
        skills: Optional[list] = None,
        *,
        skill_roots: Optional[List[str]] = None,
    ) -> "Agent":
        """Configure extra skill roots and load explicit skills (returns ``self``)."""
        if skill_roots is not None:
            self._extra_skill_roots = list(skill_roots)
        if skills:
            self.load_skills(skills)
        return self

    def configure_tools(
        self,
        tools: Optional[list] = None,
        *,
        tool_preset: Optional[str] = None,
        load_plan_tools: bool = False,
        workspace_root: Optional[str] = None,
        skills: Optional[list] = None,
        include_always_on: bool = False,
        replace: bool = True,
    ) -> "Agent":
        """Configure tools or a preset explicitly (returns ``self``).

        When ``tools=[]`` and no ``tool_preset`` is set, zero hidden
        ``ALWAYS_ON_TOOLS`` are injected unless ``include_always_on=True``.
        By default ``replace=True`` replaces previously loaded tool schemas so
        variants can cleanly override their default preset via chaining.
        """
        if workspace_root is not None:
            self.configure_permissions(workspace_root=workspace_root)
        if replace:
            self.internal_tools = []
            self.supports_tools = False

        if tool_preset and tool_preset in TOOL_PRESETS and (tools is None or tools == []):
            self.load_tools_preset(tool_preset)
        elif tools is None:
            self.load_default_tools()
        elif tools == []:
            if include_always_on or load_plan_tools or (skills is not None and skills != []):
                self._load_structural_tools(
                    load_planning=load_plan_tools,
                    load_skills=(skills is not None and skills != []),
                    include_always_on=include_always_on,
                )
            else:
                self._rebuild_system_prompt_with_tools()
        elif isinstance(tools, list):
            resolved = self._resolve_tools(tools)
            for item in resolved:
                if callable(item):
                    self.register_tool_from_function(item)
                elif isinstance(item, dict):
                    self.internal_tools.append(item)
                    tool_name = item.get("function", {}).get("name")
                    if tool_name:
                        self.tool_executor.register_custom_tool(tool_name, item)
                elif isinstance(item, str):
                    self._register_tool_by_name(item)
            if len(self.internal_tools) > 0:
                self.supports_tools = True
            if load_plan_tools:
                self._load_plan_tools_only()
            self._rebuild_system_prompt_with_tools()
        elif tool_preset and tool_preset in TOOL_PRESETS:
            self.load_tools_preset(tool_preset)
        else:
            self.load_default_tools()

        if skills:
            self.load_skills(skills)
        return self

    # === Properties ===
    
    @property
    def system_prompt(self) -> str:
        return self.default_system_message

    @property
    def telemetry(self) -> dict:
        base = {
            "session_id": None,
            "model": self.model_name,
            "provider": getattr(self.provider, "provider_name", "unknown"),
            "input_tokens": self.session_input_tokens,
            "output_tokens": self.session_output_tokens,
            "cache_read_tokens": self.session_cache_read_tokens,
            "cache_write_tokens": self.session_cache_write_tokens,
            "reasoning_tokens": self.session_reasoning_tokens,
            "api_calls": self.session_api_calls,
            "total_tokens": self.session_input_tokens + self.session_output_tokens,
        }
        if not self.telemetry_enabled:
            return base
        session_ids = self.telemetry_tracker.get_session_ids()
        if len(session_ids) == 1:
            base["session_id"] = session_ids[0]
            base["tracker_summary"] = self.telemetry_tracker.get_session_summary(session_ids[0])
        elif len(session_ids) > 1:
            base["tracker_summary"] = self.telemetry_tracker.get_total_summary()
        return base

    @property
    def usage(self) -> dict:
        """Current canonical usage state for this agent session."""
        return {
            "input_tokens": self.session_input_tokens,
            "output_tokens": self.session_output_tokens,
            "cache_read_tokens": self.session_cache_read_tokens,
            "cache_write_tokens": self.session_cache_write_tokens,
            "reasoning_tokens": self.session_reasoning_tokens,
            "total_tokens": self.session_input_tokens + self.session_output_tokens,
            "api_calls": self.session_api_calls,
            "estimated_cost_usd": self.session_estimated_cost_usd,
            "cost_status": self.session_cost_status,
            "cost_source": self.session_cost_source,
        }

    # === Storage & Plugin Attachment (Unified .use() / .unuse()) ===

    def attach_storage(self, storage: Any) -> Any:
        """Attach a modular ``StorageManager``, ``DatabaseBackend``, or ``MediaBackend`` symmetrically."""
        return _storage_bridge.attach_storage(self, storage)

    def detach_storage(self) -> Any:
        """Detach and return the currently attached storage manager without closing it."""
        return _storage_bridge.detach_storage(self)

    def use(self, plugin: Any) -> "Agent":
        """Unified fluent attachment API for plugins AND storage backends (returns ``self``).

        Accepts ``StorageManager``, ``DatabaseBackend``, ``MediaBackend``, or any
        :class:`AgentPlugin` exposing ``attach_to(agent)`` (e.g. ``PersistentMemory``).
        """
        from logicore.storage import DatabaseBackend, MediaBackend, StorageManager

        if isinstance(plugin, (StorageManager, DatabaseBackend, MediaBackend)):
            self.attach_storage(plugin)
            return self
        attach = getattr(plugin, "attach_to", None)
        if not callable(attach):
            raise TypeError(f"plugin {plugin!r} does not provide attach_to(agent)")
        attach(self)
        if plugin not in self._plugins:
            self._plugins.append(plugin)
        if getattr(plugin, "_is_persistent_memory", False):
            self._memory = plugin
        return self

    def unuse(self, plugin: Any) -> "Agent":
        """Detach a plugin or storage backend tier previously attached with :meth:`use`."""
        from logicore.storage import DatabaseBackend, MediaBackend, StorageManager

        if isinstance(plugin, (StorageManager, DatabaseBackend, MediaBackend)):
            _storage_bridge.unuse_storage(self, plugin)
            return self
        detach = getattr(plugin, "detach_from", None)
        if callable(detach):
            detach(self)
        if plugin in self._plugins:
            self._plugins.remove(plugin)
        if getattr(self, "_memory", None) is plugin:
            self._memory = None
        return self

    def _persist_session(self, session_id: str, response: str = "") -> None:
        """Persist session messages, VFS files, telemetry, and execution logs (best-effort)."""
        _storage_bridge.persist_session(self, session_id, response)

    # === Reasoning Level API ===
    
    @property
    def reasoning_level(self) -> str:
        return self._reasoning_level
    
    @reasoning_level.setter
    def reasoning_level(self, level: str) -> None:
        valid_levels = ["off", "none", "disabled", "minimal", "low", "medium", "high", "deep"]
        if level not in valid_levels:
            raise ValueError(f"Invalid reasoning level '{level}'. Must be one of: {valid_levels}")
        self._reasoning_level = level
        # Propagate to gateway so Ollama `think` parameter stays accurately in sync.
        _provider_name = getattr(self.provider, "provider_name", "").lower()
        if _provider_name == "ollama":
            _think_enabled = level not in ("off", "none", "disabled")
            setattr(self.gateway, "think", _think_enabled)
        if self._reasoning_controller:
            from logicore.runtime.reasoning import ReasoningLevel
            level_map = {
                "off": ReasoningLevel.MINIMAL,
                "none": ReasoningLevel.MINIMAL,
                "disabled": ReasoningLevel.MINIMAL,
                "minimal": ReasoningLevel.MINIMAL,
                "low": ReasoningLevel.LOW,
                "medium": ReasoningLevel.MEDIUM,
                "high": ReasoningLevel.HIGH,
                "deep": ReasoningLevel.DEEP,
            }
            self._reasoning_controller.set_level(level_map[level], reason="manual_api")
        if self.debug:
            logger.info(f"[Agent] Reasoning level set to: {level}")
    
    def _is_vision_enabled(self, session_id: Optional[str] = None) -> bool:
        """True when this agent should attach/show image pixels."""
        checker = getattr(self.context_engine, "agent_vision_enabled", None)
        if callable(checker):
            if session_id is not None:
                sid = session_id
            else:
                active = getattr(self, "_active_session_id", None)
                sid = active.get() if active is not None else None
            try:
                return bool(checker(session_id=sid))
            except TypeError:
                try:
                    return bool(checker(sid))
                except TypeError:
                    logger.debug("Ignored exception in logicore/agent/base.py:%d", 689, exc_info=True)
            except Exception:
                logger.debug("Ignored exception in logicore/agent/base.py:%d", 691, exc_info=True)
        if self.vision_mode == "off":
            return False
        if self.vision_mode == "on" or self.vision_model:
            return True
        if session_id is not None:
            sid = session_id
        else:
            active = getattr(self, "_active_session_id", None)
            sid = active.get() if active is not None else None
        orch = None
        if sid is not None:
            orch = self._session_orchestrators.get(sid) or self._chat_orchestrator
        else:
            orch = self._chat_orchestrator
        if orch is not None and getattr(orch, "_vision_rejected", False):
            return False
        try:
            from logicore.providers.base import ProviderCapability
            return bool(self.provider.supports(ProviderCapability.VISION))
        except Exception:
            return False

    def get_vision_gateway(self) -> Optional[ProviderGateway]:
        """Lazily build and cache a gateway for ``self.vision_model`` (None when unset)."""
        vm = self.vision_model
        if not vm or (isinstance(vm, str) and not vm.strip()):
            return None
        key = vm.strip() if isinstance(vm, str) else id(vm)
        if self._vision_gateway is not None and self._vision_gateway_built_for == key:
            return self._vision_gateway
        try:
            if isinstance(vm, LLMProvider):
                vprovider = vm
            else:
                vname = vm.strip()
                if vname == self.model_name:
                    return None
                vprovider = create_provider(
                    getattr(self.provider, "provider_name", "ollama"),
                    vname,
                    api_key=getattr(self.provider, "api_key", None) or self._init_api_key,
                    endpoint=getattr(self.provider, "endpoint", None) or self._init_endpoint,
                )
            gw = get_resilient_gateway(vprovider)
            self._vision_gateway = gw
            self._vision_gateway_built_for = key
            return gw
        except Exception as exc:
            logger.warning("[Agent] Could not initialize vision_model %r: %s", vm, exc)
            return None

    def set_reasoning_level(self, level: str) -> None:
        self.reasoning_level = level
    
    def get_reasoning_state(self) -> dict:
        if self._reasoning_controller:
            return self._reasoning_controller.get_state_summary()
        return {"level": self._reasoning_level, "controller": "not_initialized"}
    
    # === Plan Mode API ===
    
    @property
    def planner(self):
        return self._planner
    
    @property
    def is_in_plan_mode(self) -> bool:
        if self._planner:
            return self._planner.is_in_plan_mode
        return False

    # === System Prompt Management ===
    
    def _rebuild_system_prompt_with_tools(self):
        from logicore.config.prompts import _format_tools
        
        tool_prompt_cap = 60
        visible_tools = self.internal_tools[:tool_prompt_cap]
        hidden_count = max(0, len(self.internal_tools) - len(visible_tools))
        tools_section = _format_tools(visible_tools)
        skills_section = self._build_skills_prompt_section()
        
        from logicore.runtime.context.prompt_assembler import PromptAssembler
        assembler = PromptAssembler(token_estimator=self.context_engine.token_estimator, debug=getattr(self, "debug", False))
        
        if self._custom_system_message:
            self.default_system_message = assembler.patch_custom_prompt(
                self._custom_system_message, tools_section, skills_section
            )
        else:
            base_prompt = get_system_prompt(
                model_name=self.model_name,
                role=self.role,
                tools=self.internal_tools,
                plan_mode=self._plan_mode_enabled,
                workspace_root=self.workspace_root,
                custom_instructions=getattr(self, "_custom_instructions", ""),
            )
            self.default_system_message = assembler.assemble(
                base_prompt, tools_section, skills_section, hidden_count
            )

        # Persistent Memory v2: re-apply the frozen index section on every
        # rebuild so tool/skill registration never silently drops it. Set
        # once at attach; the experiment adapter picks the change up as a
        # one-time base-prompt swap (budget recalibration), then it is frozen.
        _mem_index = getattr(self, "_persistent_memory_index", None)
        if _mem_index and _mem_index not in self.default_system_message:
            self.default_system_message = (
                self.default_system_message.rstrip() + "\n\n" + _mem_index
            )

        for session in self.sessions.values():
            if session.messages and session.messages[0].get("role") == "system":
                session.messages[0]["content"] = self.default_system_message

        # Verification gate: the system prompt is intentionally decoupled from
        # the tool registry (users may ship custom tools or disable internals
        # and edit the prompt freely), but a tool documented in the prompt that
        # has no executor is a "phantom" the model will try to call and fail on.
        # This is a soft check - it warns rather than failing - so customization
        # stays unblocked while real drift is still surfaced.
        self._verify_prompt_tools(self.internal_tools, self.default_system_message)

    def _verify_prompt_tools(self, tool_schemas: list, prompt_text: str) -> list:
        return _tool_reg.verify_prompt_tools(self, tool_schemas, prompt_text)

    # === Skill Management (delegated to skill_manager) ===

    def _get_skill_roots(self) -> List[str]:
        return _skill_mgr.get_skill_roots(self)

    def _build_skills_prompt_section(self) -> str:
        return _skill_mgr.build_skills_prompt_section(self)

    def _load_default_skills(self):
        _skill_mgr.load_default_skills(self)

    def _load_workspace_skills(self):
        _skill_mgr.load_workspace_skills(self)

    def _load_default_skills_for_preset(self, preset: str):
        _skill_mgr.load_default_skills_for_preset(self, preset)

    def load_skills(self, skills):
        _skill_mgr.load_skills(self, skills)

    def load_skill(self, skill: Skill):
        self._register_skill(skill)
        self._rebuild_system_prompt_with_tools()

    def unload_skill(self, skill_name: str) -> bool:
        return _skill_mgr.unload_skill(self, skill_name)

    def enable_skill(self, skill_name: str) -> bool:
        return _skill_mgr.enable_skill(self, skill_name)

    def disable_skill(self, skill_name: str) -> bool:
        return _skill_mgr.disable_skill(self, skill_name)

    def load_skill_from_index(self, skill_name: str) -> bool:
        return _skill_mgr.load_skill_from_index(self, skill_name)

    def list_available_skills(self) -> List[Dict[str, Any]]:
        return _skill_mgr.list_available_skills(self)

    def _register_skill(self, skill: Skill):
        _skill_mgr.register_skill(self, skill)

    def _register_skill_metadata(self, skill: Skill):
        _skill_mgr.register_skill_metadata(self, skill)

    def _register_skill_tools(self, skill: Skill):
        _skill_mgr.register_skill_tools(self, skill)

    # === Tool Management (delegated to tool_registrar) ===

    def _resolve_tools(self, tools: list) -> list:
        return _tool_reg.resolve_tools(tools)

    def _register_tool_by_name(self, tool_name: str):
        _tool_reg.register_tool_by_name(self, tool_name)

    def _load_plan_tools_only(self):
        _tool_reg.load_plan_tools_only(self)

    def _load_structural_tools(self, load_planning: bool = False, load_skills: bool = False, include_always_on: bool = False):
        _tool_reg.load_structural_tools(self, load_planning=load_planning, load_skills=load_skills, include_always_on=include_always_on)

    def load_default_tools(self):
        _tool_reg.load_default_tools(self)

    def load_tools_preset(self, preset: str):
        _tool_reg.load_tools_preset(self, preset)

    def set_system_prompt(self, system_prompt: str):
        self._custom_system_message = system_prompt
        self._rebuild_system_prompt_with_tools()

    def disable_tools(self, reason: str = None):
        self.supports_tools = False
        self.internal_tools = []
        self.tools_disabled_reason = reason or "Tools disabled"

    async def clear_mcp_servers(self):
        for manager in self.tool_executor.mcp_managers:
            await manager.cleanup()
        self.tool_executor.mcp_managers = []

    async def add_mcp_server(self, config_path: str = "mcp.json", config: Dict[str, Any] = None):
        from logicore.mcp.client import MCPClientManager
        manager = MCPClientManager(config_path, config=config)
        await manager.connect_to_servers()
        self.tool_executor.add_mcp_manager(manager)

    def add_custom_tool(
        self,
        schema: Dict[str, Any],
        executor: Callable,
        *,
        is_read_only: Optional[bool] = None,
        is_destructive: Optional[bool] = None,
        requires_approval: Optional[bool] = None,
    ):
        _tool_reg.add_custom_tool(
            self,
            schema,
            executor,
            is_read_only=is_read_only,
            is_destructive=is_destructive,
            requires_approval=requires_approval,
        )

    def register_tool_from_function(self, func: Callable):
        _tool_reg.register_tool_from_function(self, func)

    def _build_context_diagnostics(self, policy) -> Dict[str, Any]:
        resolved = getattr(self, "context_resolved_policy", None)
        return {
            "context_mode": getattr(self, "context_mode", "off"),
            "context_policy": getattr(self, "context_policy", None),
            "context_profile": getattr(self, "context_profile", None),
            "policy_version": getattr(policy, "version", 2),
            "policy_hash": getattr(resolved, "hash", "") if resolved is not None else "",
            "context_window": getattr(resolved, "window", None) if resolved is not None else None,
            "source_map": getattr(resolved, "source_map", {}) if resolved is not None else {},
        }

    def update_context_policy(self, partial: Optional[Dict[str, Any]]) -> Any:
        """Rebuild and re-resolve the context policy from a partial override."""
        from logicore.runtime.context.policy import ContextV2Policy
        from logicore.runtime.context.policy_loader import PolicyLoader
        from logicore.runtime.context.policy_resolver import PolicyResolver

        policy = ContextV2Policy() if partial is None else PolicyLoader.from_mapping(partial)
        self.context_policy = partial
        self.context_resolved_policy = PolicyResolver().resolve(
            session={"context_profile": self.context_profile} if self.context_profile else None,
            provider=self.provider,
            model=self.model_name,
            model_config=self.model_config,
            policy=policy,
        )
        self._context_diagnostics = self._build_context_diagnostics(policy)
        # Sync updated policy live into ContextEngineAdapter / active sessions.
        if hasattr(self, "context_engine") and self.context_engine is not None:
            self.context_engine.policy = policy
            if hasattr(self.context_engine, "sync_policy"):
                self.context_engine.sync_policy(policy)
        return self.context_resolved_policy

    def context_diagnostics(self) -> Dict[str, Any]:
        """Return a read-only diagnostics snapshot for the active context policy."""
        return dict(self._context_diagnostics)

    # === Session Management ===
    
    def _get_session_lock(self, session_id: str) -> "asyncio.Lock":
        if session_id not in self._session_locks:
            self._session_locks[session_id] = asyncio.Lock()
        return self._session_locks[session_id]

    def get_session(self, session_id: str = "default") -> AgentSession:
        if session_id not in self.sessions:
            # If storage is available, try to restore a previous session
            restored = self._restore_session_from_storage(session_id)
            if restored is None:
                restored = AgentSession(session_id, self.default_system_message)
            self.sessions[session_id] = restored
        bind_messages = getattr(self.context_engine, "bind_session_messages", None)
        if callable(bind_messages):
            bind_messages(session_id, self.sessions[session_id].messages)
        return self.sessions[session_id]

    def _restore_session_from_storage(self, session_id: str):
        return _storage_bridge.restore_session_from_storage(self, session_id)

    @staticmethod
    def _is_text(data: bytes) -> bool:
        return _storage_bridge.is_text_bytes(data)

    @staticmethod
    def _safe_file_id(name: str) -> str:
        return _storage_bridge.safe_file_id(name)

    @staticmethod
    def _guess_mime(name: str) -> str:
        return _storage_bridge.guess_mime(name)

    def clear_session(self, session_id: str = "default"):
        lock = self._session_locks.get(session_id) if hasattr(self, "_session_locks") else None
        if lock is not None and lock.locked():
            raise RuntimeError("Cannot clear a session while a run is active")
        if session_id in self.sessions:
            self.sessions[session_id].clear_history()
        self.tool_executor.clear_session_approvals(session_id)
        if hasattr(self, "_session_orchestrators"):
            self._session_orchestrators.pop(session_id, None)
        delete_context = getattr(self.context_engine, "delete_session", None)
        if callable(delete_context):
            delete_context(session_id)
        if session_id == "default" and self._chat_orchestrator is not None:
            self._chat_orchestrator._vision_rejected = False
            self._chat_orchestrator._vision_succeeded = False
    
    def create_session(self, session_id: str = None, tags: Dict[str, str] = None) -> str:
        if session_id is None:
            import uuid
            session_id = f"session-{uuid.uuid4().hex[:8]}"
        session = AgentSession(session_id, self.default_system_message)
        if tags:
            session.metadata["tags"] = tags
        session.metadata["created_at"] = datetime.now().isoformat()
        self.sessions[session_id] = session
        return session_id
    
    def list_sessions(self) -> List[Dict[str, Any]]:
        result = []
        for session_id, session in self.sessions.items():
            result.append({
                "session_id": session_id,
                "tags": session.metadata.get("tags", {}),
                "message_count": len(session.messages),
                "created_at": session.created_at.isoformat() if hasattr(session, 'created_at') else None,
                "last_activity": session.last_activity.isoformat() if hasattr(session, 'last_activity') else None,
            })
        return result
    
    def delete_session(self, session_id: str) -> bool:
        if session_id not in self.sessions:
            return False
        lock = self._session_locks.get(session_id)
        if lock is not None and lock.locked():
            raise RuntimeError("Cannot delete a session while a run is active")
        del self.sessions[session_id]
        self.tool_executor.clear_session_approvals(session_id)
        if session_id == "default":
            self._default_task_manager = None
            self._default_task_store = None
            self._default_task_tool_context = None
        self._task_managers.pop(session_id, None)
        self._task_stores.pop(session_id, None)
        self._task_tool_contexts.pop(session_id, None)
        self._execution_logs.pop(session_id, None)
        self._session_orchestrators.pop(session_id, None)
        clear_context = getattr(self.context_engine, "delete_session", None)
        if callable(clear_context):
            clear_context(session_id)
        if session_id in self._session_progress_writers:
            del self._session_progress_writers[session_id]
        if hasattr(self, "_session_locks"):
            self._session_locks.pop(session_id, None)
        if hasattr(self, "_prefix_cache_tracker") and isinstance(self._prefix_cache_tracker, dict):
            self._prefix_cache_tracker.pop(f"_prefix_cache_prev_{session_id}", None)
        if hasattr(self, "_session_usage"):
            self._session_usage.pop(session_id, None)
        if hasattr(self, "_persisted_file_hashes"):
            self._persisted_file_hashes.pop(session_id, None)
        if self._storage and getattr(self._storage, "initialized", False):
            try:
                if getattr(self._storage, "has_db", True):
                    self._storage.delete_session(session_id)
            except Exception as e:
                logger.warning(f"[Agent] Failed to delete session={session_id} from storage: {e}")
        return True
    
    def get_session_by_tags(self, tags: Dict[str, str]) -> Optional[str]:
        for session_id, session in self.sessions.items():
            session_tags = session.metadata.get("tags", {})
            if all(session_tags.get(k) == v for k, v in tags.items()):
                return session_id
        return None

    # === Execution ===
    
    def set_callbacks(self, **kwargs):
        self.callbacks.update(kwargs)
        self.tool_executor.set_callbacks(**{k: v for k, v in kwargs.items() if k.startswith("on_tool")})

    def _is_reminder_like_request(self, text: Any) -> bool:
        return _exec_summary.is_reminder_like_request(text)

    def _has_unverified_reminder_claim(self, content: str) -> bool:
        return _exec_summary.has_unverified_reminder_claim(content)

    def _extract_reminder_window_seconds(self, text: Any) -> Optional[int]:
        return _exec_summary.extract_reminder_window_seconds(text)

    def _build_reminder_routing_hint(self, text: Any, tool_names: List[str]) -> Optional[str]:
        return _exec_summary.build_reminder_routing_hint(text, tool_names)

    def _normalize_tool_paths(self, session: AgentSession, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        return _exec_summary.normalize_tool_paths(session, tool_name, args)

    def _update_tool_directory_context(self, session: AgentSession, tool_name: str, args: Dict[str, Any], result: Dict[str, Any]):
        _exec_summary.update_tool_directory_context(session, tool_name, args, result)

    def _serialize_tool_result_for_model(
        self, tool_name: str, result: Dict[str, Any], reused: bool = False, session_id: str = "default"
    ) -> str:
        return self.context_engine.distill_tool_result(tool_name, result, reused, session_id=session_id)

    # === Task Management ===
    
    def _ensure_task_manager(self, session_id: str = "default") -> None:
        if session_id in self._task_managers:
            return
        from logicore.tasks import TaskManager, TaskStore, SessionProgressWriter, set_task_manager, set_agent_id, TaskToolContext
        store = TaskStore(base_dir=self._task_base_dir, task_list_id=session_id)
        manager = TaskManager(store)
        # Create context for dependency injection (enables multi-agent scenarios)
        context = TaskToolContext(task_manager=manager, agent_id=self._agent_id)
        self._task_stores[session_id] = store
        self._task_managers[session_id] = manager
        self._task_tool_contexts[session_id] = context
        if session_id == "default":
            self._default_task_store = store
            self._default_task_manager = manager
            self._default_task_tool_context = context
        if session_id not in self._session_progress_writers:
            self._session_progress_writers[session_id] = SessionProgressWriter(
                workspace_root=str(settings.paths.sessions_dir),
                session_id=session_id,
            )

    def get_task_manager(self, session_id: str = "default"):
        self._ensure_task_manager(session_id)
        return self._task_managers[session_id]

    @property
    def _task_manager(self):
        sid = self._active_session_id.get()
        return self._task_managers.get(sid) if sid is not None else getattr(self, "_default_task_manager", None)

    @_task_manager.setter
    def _task_manager(self, value):
        sid = self._active_session_id.get()
        if sid is not None:
            if value is None:
                self._task_managers.pop(sid, None)
            else:
                self._task_managers[sid] = value
            if sid == "default":
                self._default_task_manager = value
        else:
            self._default_task_manager = value

    @property
    def _task_store(self):
        sid = self._active_session_id.get()
        return self._task_stores.get(sid) if sid is not None else getattr(self, "_default_task_store", None)

    @_task_store.setter
    def _task_store(self, value):
        sid = self._active_session_id.get()
        if sid is not None:
            if value is None:
                self._task_stores.pop(sid, None)
            else:
                self._task_stores[sid] = value
            if sid == "default":
                self._default_task_store = value
        else:
            self._default_task_store = value

    @property
    def _task_tool_context(self):
        sid = self._active_session_id.get()
        return self._task_tool_contexts.get(sid) if sid is not None else getattr(self, "_default_task_tool_context", None)

    @_task_tool_context.setter
    def _task_tool_context(self, value):
        sid = self._active_session_id.get()
        if sid is not None:
            if value is None:
                self._task_tool_contexts.pop(sid, None)
            else:
                self._task_tool_contexts[sid] = value
            if sid == "default":
                self._default_task_tool_context = value
        else:
            self._default_task_tool_context = value

    @property
    def execution_log(self):
        sid = self._active_session_id.get()
        return self._execution_logs.setdefault(sid or "default", [])

    @execution_log.setter
    def execution_log(self, value):
        sid = self._active_session_id.get()
        self._execution_logs[sid or "default"] = value

    def _orchestrator_for_session(self, session_id):
        if session_id not in self._session_orchestrators:
            orchestrator = copy.copy(self._chat_orchestrator)
            if isinstance(orchestrator, ChatOrchestrator):
                from logicore.agent.semantic_loop_guard import SemanticLoopGuard
                from logicore.agent.feedback_handler import FeedbackHandler
                from logicore.agent.turn_retry_state import TurnRetryState
                orchestrator._semantic_guard = SemanticLoopGuard(
                    workspace_root=self.workspace_root, tool_lookup=orchestrator._lookup_registered_tool
                )
                orchestrator._feedback_handler = FeedbackHandler()
                orchestrator._turn_retry_state = TurnRetryState()
                orchestrator._vision_rejected = False
                orchestrator._vision_succeeded = False
                orchestrator._last_response_hash = None
                orchestrator._consecutive_same_response = 0
                orchestrator._turn_number = 0
            self._session_orchestrators[session_id] = orchestrator
        return self._session_orchestrators[session_id]

    @asynccontextmanager
    async def _session_scope(self, session_id):
        from logicore.tools.base import ToolContext, set_tool_context, reset_tool_context
        async with self._get_session_lock(session_id):
            token = self._active_session_id.set(session_id)
            tool_token = None
            try:
                self._ensure_task_manager(session_id)
                tool_token = set_tool_context(ToolContext(
                    session_id=session_id, workspace_root=self.workspace_root,
                    extras={"task_manager": self._task_managers[session_id],
                            "task_tool_context": self._task_tool_contexts[session_id],
                            "approval_timeout": getattr(self.tool_executor, "approval_timeout", None),
                            "allow_tools": set(getattr(self.tool_executor, "allow_tools", set()) or ())},
                ))
                yield
            finally:
                if tool_token is not None:
                    reset_tool_context(tool_token)
                self._active_session_id.reset(token)

    async def _persist_session_async(self, session_id: str, response: str = "") -> None:
        # A worker cannot be stopped by cancelling its awaiting coroutine. Keep
        # the session lock until the write really finishes to prevent a later
        # turn from racing an abandoned write.
        task = asyncio.create_task(asyncio.to_thread(self._persist_session, session_id, response))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def get_all_tools(self) -> List[Dict[str, Any]]:
        """Aggregate all enabled internal, custom, skill, and MCP tool schemas."""
        return await self.tool_executor.get_all_tools(
            self.internal_tools, self.disabled_tools
        )

    # === Main Chat Method ===
    
    async def chat(
        self, 
        user_input: Union[str, List[Dict[str, Any]]], 
        session_id: str = None, 
        callbacks: Dict[str, Callable] = None, 
        new_session: bool = False,
        session_tags: Dict[str, str] = None,
        **kwargs
    ) -> str:
        if new_session:
            session_id = self.create_session(tags=session_tags)
        elif session_id is None:
            # Stable default session: consecutive calls without an explicit
            # id are one conversation (matches stream_sync's default).
            # Minting a fresh id per call silently discarded history and
            # split transcripts/state into a new folder every turn.
            session_id = "default"
        if session_tags and session_id not in self.sessions:
            session = self.get_session(session_id)
            session.metadata["tags"] = session_tags
        
        async with self._session_scope(session_id):
            self.execution_log = []
            self.execution_log.append(f"Agent Started Task. User Request: {str(user_input)[:200]}")

            # Enrich input
            user_input = await self.input_enricher.enrich_async(user_input)

            try:
                response = await self._orchestrator_for_session(session_id).run(
                    user_input=user_input,
                    session_id=session_id,
                    callbacks=callbacks,
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # Global guard: an unexpected error (e.g. a tool raising outside the
                # executor's own try/except) must not kill the whole process. The
                # streaming path already isolates producer errors; mirror that here.
                logger.error(f"[Agent] Chat loop terminated unexpectedly: {e}")
                response = f"Error during execution: {e}"

            # Persist session + telemetry to storage (best-effort)
            await self._persist_session_async(session_id, response)

            return response

    # === Streaming (event-based) API ===

    async def stream_run(
        self,
        user_input: Union[str, List[Dict[str, Any]]],
        session_id: str = None,
        callbacks: Dict[str, Callable] = None,
        new_session: bool = False,
        session_tags: Dict[str, str] = None,
        **kwargs,
    ) -> "AgentRunResult":
        """
        Start a streaming agent run and return an :class:`AgentRunResult`.

        The returned object is both awaitable (``final = await run``) and an
        async iterator of :class:`StreamEvent` (``async for ev in run.stream_events()``).
        The agent loop runs as a background task, so a UI that raises or stops
        early only affects its own drain loop — call ``run.cancel()`` to stop
        the run early. This is the recommended API for frontend integration.

        Example:
            run = await agent.stream_run("summarize this repo", session_id="s1")
            async for ev in run.stream_events():
                await sse_send(ev)        # ev.to_sse() built-in
            final = await run              # final text
        """
        if new_session:
            session_id = self.create_session(tags=session_tags)
        elif session_id is None:
            # Stable default session: consecutive calls without an explicit
            # id are one conversation (matches stream_sync's default).
            # Minting a fresh id per call silently discarded history and
            # split transcripts/state into a new folder every turn.
            session_id = "default"
        if session_tags and session_id not in self.sessions:
            session = self.get_session(session_id)
            session.metadata["tags"] = session_tags

        active_callbacks = self.callbacks.copy()
        if callbacks:
            active_callbacks.update(callbacks)

        emitter = StreamEmitter(session_id=session_id, run_id=uuid.uuid4().hex)

        async def _produce() -> None:
            async with self._session_scope(session_id):
                try:
                    self.execution_log = []
                    self.execution_log.append(f"Agent Started Task. User Request: {str(user_input)[:200]}")
                    enriched_input = await self.input_enricher.enrich_async(user_input)
                    final = await self._orchestrator_for_session(session_id).run(
                        user_input=enriched_input,
                        session_id=session_id,
                        callbacks=active_callbacks,
                        emitter=emitter,
                    )
                    emitter.final = final
                except asyncio.CancelledError:
                    try:
                        emitter.emit(StreamEvent.create(
                            StreamEventType.DONE, {"content": emitter.final or "", "cancelled": True}
                        ))
                    except Exception:
                        logger.debug("Ignored exception in logicore/agent/base.py:%d", 1376, exc_info=True)
                    if emitter.final is None:
                        emitter.final = ""
                except Exception as e:  # isolate unexpected producer errors
                    try:
                        emitter.emit(StreamEvent.create(
                            StreamEventType.ERROR, {"message": str(e), "recoverable": False}
                        ))
                    except Exception:
                        logger.debug("Ignored exception in logicore/agent/base.py:%d", 1385, exc_info=True)
                    emitter.final = f"Error during execution: {e}"
                finally:
                    try:
                        await self._persist_session_async(session_id)
                    except Exception as _persist_err:
                        logger.debug(f"[Agent] stream_run persistence failed: {_persist_err}")
                    finally:
                        emitter.close()

        task = asyncio.ensure_future(_produce())
        return AgentRunResult(emitter, task, self)

    async def astream(
        self,
        user_input: Union[str, List[Dict[str, Any]]],
        session_id: str = None,
        **kwargs,
    ) -> "AgentRunResult":
        """Canonical LangChain-style alias for :meth:`stream_run`."""
        return await self.stream_run(user_input, session_id=session_id, **kwargs)

    async def stream(
        self,
        user_input: Union[str, List[Dict[str, Any]]],
        session_id: str = None,
        **kwargs,
    ):
        """
        Convenience async generator that yields :class:`StreamEvent` objects for
        a single agent run. Cancels the underlying run if the consumer stops
        iterating early.

        Example:
            async for ev in agent.stream("hello", session_id="s1"):
                print(ev.type, ev.data)
        """
        run = await self.stream_run(user_input, session_id=session_id, **kwargs)
        async for ev in run.stream_events():
            yield ev

    def cancel_run(self, run: "AgentRunResult") -> None:
        """Cancel an in-flight streaming run."""
        if run is not None:
            run.cancel()

    def stream_sync(
        self,
        user_input: Union[str, List[Dict[str, Any]]],
        session_id: str = "default",
        on_event: Callable = None,
        on_token: Callable = None,
        **kwargs,
    ) -> str:
        """
        Synchronous streaming — **no server and no async framework required**.

        Runs the agent run to completion and invokes ``on_event(event)`` for
        every :class:`StreamEvent` as it arrives (e.g. print tokens, update a
        local UI). This is the simplest way to get live token streaming in a
        plain script; a web server is only needed if you want to push the same
        events to a browser, and is entirely optional.

        Args:
            user_input: User message (str or multimodal list).
            session_id: Session identifier.
            on_event: Callable invoked with each ``StreamEvent`` (optional).
            on_token: Convenience shortcut — called with each text token delta.
                Equivalent to filtering ``on_event`` for ``TOKEN`` events.
            **kwargs: forwarded to :meth:`stream_run`.

        Returns:
            The final agent response as a string.

        Example (no server):
            agent = Agent(provider="ollama", model="llama3.2:3b")
            agent.stream_sync(
                "summarize this repo",
                on_event=lambda ev: (
                    print(ev.data.get("delta", ""), end="", flush=True)
                    if ev.type == "token" else None
                ),
            )
        """
        _on_event = on_event
        if on_token and not _on_event:
            def _on_event(ev):
                if ev.type == StreamEventType.TOKEN:
                    on_token(ev.data.get("delta", ""))

        async def _drive():
            run = await self.stream_run(user_input, session_id=session_id, **kwargs)
            async for ev in run.stream_events():
                if _on_event:
                    _on_event(ev)
            return await run

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # Not inside a running loop — safe to drive one to completion.
            return asyncio.run(_drive())
        raise RuntimeError(
            "stream_sync() cannot be called from within a running event loop. "
            "Use `async for ev in agent.stream(...)` instead."
        )

    # === Approval Control ===
    
    def set_auto_approve_all(self, enabled: bool = True):
        self.auto_approve_all = enabled
        self.tool_executor.set_auto_approve(enabled)

    def set_approval_timeout(self, timeout: Optional[float]) -> None:
        """Set the maximum seconds to wait for a tool approval decision.

        Args:
            timeout: Seconds to wait before returning a structured
                ``needs_approval`` result.  ``None`` disables the timeout
                (wait forever — the original interactive behaviour).
        """
        self.tool_executor.approval_timeout = timeout

    def set_allow_tools(self, tools: set) -> None:
        """Pre-authorise specific tools so they skip the approval check.

        Instance-local only (``os.environ`` is never mutated). When the
        agent runs a child process (e.g. via ``bash``), the allow-list is
        propagated into that subprocess's scoped env dict (built from the
        active ToolContext), so the child's Agent picks up the same
        allow-list and its tools execute without prompting — solving the
        deadlock where a child script's tool calls hang waiting for
        approval that never comes.

        Args:
            tools: Set of tool names to pre-authorise (e.g.
                ``{"get_order_status", "create_support_ticket"}``).
        """
        self.tool_executor.set_allow_tools(tools)

    # === Tool Approval ===
    
    def _requires_approval(self, name: str, args: Optional[Dict[str, Any]] = None, session_id: Optional[str] = None) -> bool:
        return self.tool_executor.requires_approval(name, args=args, session_id=session_id)

    # === Execution Summary ===
    
    def get_execution_summary(self, session_id: Optional[str] = None) -> List[str]:
        return self._execution_logs.get(session_id, []) if session_id is not None else self.execution_log
    
    def print_execution_summary(self, session_id: Optional[str] = None) -> str:
        entries = self.get_execution_summary(session_id)
        if not entries:
            return "No execution logged"
        return "\n".join(entries)
    
    def get_execution_summary_dict(self, session_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        entries = self.get_execution_summary(session_id)
        if not entries:
            return None
        return {"log": entries}
    
    def get_execution_summary_json(self, session_id: Optional[str] = None) -> Optional[str]:
        entries = self.get_execution_summary(session_id)
        if not entries:
            return None
        return json.dumps({"log": entries}, indent=2)

    def _generate_execution_summary(self, session_id: Optional[str] = None) -> str:
        return _exec_summary.format_execution_summary(self.get_execution_summary(session_id))

    # === Cleanup ===
    
    async def cleanup(self):
        for manager in self.tool_executor.mcp_managers:
            await manager.cleanup()
        # Stop the snapshot worker off-loop so drain_timeout never blocks the event loop
        if self._storage and hasattr(self._storage, 'close'):
            def _close_storage():
                try:
                    self._storage.close(drain_timeout=2.0)
                except TypeError:
                    self._storage.close()
            try:
                await asyncio.to_thread(_close_storage)
            except Exception as exc:
                logger.debug(f"[Agent] Storage close failed during cleanup: {exc}")
        # Persistent memory plugins: flush buffered deltas (crash-safe outbox)
        # and stop their daemon workers. Off-loop: close() may drain briefly.
        for _plugin in list(getattr(self, "_plugins", []) or []):
            try:
                await asyncio.to_thread(_plugin.close)
            except Exception as exc:
                logger.debug(f"[Agent] Plugin close failed during cleanup: {exc}")
        self._plugins = []
        self._memory = None
