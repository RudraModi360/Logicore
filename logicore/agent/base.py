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
from logicore.tools import ALL_TOOL_SCHEMAS, SAFE_TOOLS, TOOL_PRESETS, ALWAYS_ON_TOOLS
from logicore.config.prompts import get_system_prompt
from logicore.skills import Skill, SkillLoader
from logicore.telemetry.tracker import TelemetryTracker
from logicore.agent.session import AgentSession
from logicore.agent.tool_executor import ToolExecutor
from logicore.agent.chat_orchestrator import ChatOrchestrator
from logicore.agent.input_enricher import InputEnricher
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
        model: str = None,
        api_key: str = None,
        endpoint: str = None,
        system_prompt: str = None,
        role: str = "general",
        debug: bool = False,
        tools: list = None,
        tool_preset: str = None,
        max_iterations: int = 40,
        telemetry: bool = False,
        skills: list = None,
        workspace_root: str = None,
        reasoning_level: str = "medium",
        plan_mode: bool = False,
        load_plan_tools: bool = False,
        agent_id: str = None,
        approval_timeout: float = 120.0,
        allow_tools: set = None,
        # Model profile override (Plan 01): {"context_length": int, "model_tier": str}
        model_config: Optional[Dict[str, Any]] = None,
        # Context v2 configuration (S2): global policy, session profile, services, mode
        context_policy: Optional[Dict[str, Any]] = None,
        context_profile: Optional[str] = None,
        context_services: Optional[Dict[str, Any]] = None,
        context_mode: Optional[str] = None,
        # Vision pipeline (P2): mode is "auto" | "on" | "off"; vision_model
        # optionally routes turns carrying images to a dedicated vision model.
        vision: str = "auto",
        vision_model: Optional[Union[LLMProvider, str]] = None,
        # Experiment context debugging: when True, per-prepare wire dumps,
        # summarizer captures and full transcripts are kept on disk under
        # the session's context_experiment dir. Env LOGICORE_SAVE_TRANSCRIPTS
        # (when set) overrides this.
        save_transcripts: bool = False,
        # Storage (optional — enables session persistence)
        storage=None,
        # Optional compact custom instructions appended cleanly to modular/default prompts
        custom_instructions: str = "",
        # Optional extra skill root directories searched by load_skill
        skill_roots: Optional[List[str]] = None,
        # Composable components (optional overrides)
        tool_executor: Optional[ToolExecutor] = None,
        chat_orchestrator: Optional[ChatOrchestrator] = None,
        input_enricher: Optional[InputEnricher] = None,
        # Persistent memory v2 (optional — opt-in PersistentMemory plugin;
        # zero threads/hooks/tools/disk when omitted). Keyword placed last
        # to preserve positional compatibility of existing parameters.
        memory=None,
    ):
        # Provider setup
        if isinstance(provider, str):
            self.provider = create_provider(provider, model, api_key, endpoint, model_config=model_config)
            self.model_name = model or "Default Model"
        else:
            self.provider = provider
            self.model_name = getattr(provider, "model_name", "Custom Provider")

        self.debug = debug

        # Make debug logging actually visible: the framework emits many
        # logger.debug(...) traces (gateway requests, tool calls, retries,
        # orchestration decisions) but Python's logging is unconfigured by
        # default, so debug=True appeared to do nothing.
        if debug:
            from logicore.logging_setup import setup_debug_logging
            setup_debug_logging()

        # Gateway (wrapped with ResilientGateway for retries, health tracking & failover)
        self.gateway: ProviderGateway = get_resilient_gateway(self.provider)
        
        # Propagate reasoning level to gateway so providers that support it
        # (e.g. Ollama with `think` parameter) actually generate thinking tokens.
        _provider_name = getattr(self.provider, "provider_name", "").lower()
        if _provider_name == "ollama":
            _think_enabled = reasoning_level not in ("off", "none", "disabled")
            setattr(self.gateway, "think", _think_enabled)
        
        try:
            setattr(self.provider, "debug", self.debug)
        except Exception as e:
            logger.debug(f"Could not set debug attribute on provider: {e}")

        # System prompt
        self._custom_instructions = custom_instructions or ""
        self._extra_skill_roots: List[str] = list(skill_roots) if skill_roots else []
        self.default_system_message = system_prompt or get_system_prompt(
            self.model_name,
            role,
            workspace_root=workspace_root,
            custom_instructions=self._custom_instructions,
        )
        self._custom_system_message = system_prompt
        self.max_iterations = max_iterations
        self.role = role
        
        # Telemetry
        self.telemetry_enabled = telemetry
        self.telemetry_tracker = TelemetryTracker(enabled=telemetry)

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

        # Storage (optional session persistence — accepts StorageManager,
        # DatabaseBackend, or MediaBackend; zero hidden writes when omitted)
        self._storage = None
        if storage is not None:
            self.attach_storage(storage)

        # Persistent memory v2 plugin state (opt-in via memory= or .use()).
        # Attaching is deferred to the end of __init__ (needs tool_executor,
        # orchestrator and the fully-built system prompt to exist first).
        self._memory = None
        self._persistent_memory_index: Optional[str] = None
        self._plugins: List[Any] = []

        # Model profile (Plan 01): resolve the active model's context window,
        # tier and masking/compression ratios instead of assuming 128k.
        # Providers resolve their own profile at construction (modular: the
        # LLM connection can carry its config standalone). The Agent then:
        #   1. reuses the provider's profile when no agent-level override,
        #   2. resolves a fresh one from agent model_config (and pushes it
        #      back onto the provider so both stay in sync),
        #   3. falls back to auto-resolution for providers without profiles.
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
        # Env overrides win over profile-derived defaults, so operators can
        # still force a value without editing model_config.
        import os as _os
        _env_overrides = {
            "LOGICORE_PROTECTION_TOKENS": ("context.protection_threshold_tokens", int),
            "LOGICORE_MIN_PRUNABLE_TOKENS": ("context.min_prunable_tokens", int),
            "LOGICORE_HARD_LIMIT_MARGIN": ("context.hard_limit_margin", float),
            "LOGICORE_PRESERVE_RECENT_COUNT": ("context.preserve_recent_count", int),
            "LOGICORE_DISTILLATION_THRESHOLD": ("context.distillation_threshold_tokens", int),
            "LOGICORE_RESERVED_RESPONSE_CAP": ("context.reserved_response_cap", int),
        }
        for env_name, (attr_path, cast) in _env_overrides.items():
            raw = _os.environ.get(env_name)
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
        self.context_engine = ContextEngineAdapter(
            agent=self,
            mode=context_mode or "experiment",
        )

        # Context v2 (S2): build and store the resolved policy without changing
        # the legacy context behavior.  The active mode is ``off`` during S0/S1,
        # and is switched later through ``update_context_policy``/S3+.
        from logicore.runtime.context.policy import ContextV2Policy
        from logicore.runtime.context.policy_loader import PolicyLoader
        from logicore.runtime.context.policy_resolver import PolicyResolver

        self.context_policy = context_policy
        self.context_profile = context_profile
        self.context_services = context_services
        self.context_mode = context_mode or "experiment"
        self.save_transcripts = save_transcripts
        self.vision_mode = str(vision or "auto").strip().lower()
        self.vision_model = vision_model
        self._vision_gateway: Optional[ProviderGateway] = None
        self._vision_gateway_built_for: Optional[Any] = None
        self._init_api_key = api_key
        self._init_endpoint = endpoint
        _v2_policy = ContextV2Policy() if context_policy is None else PolicyLoader.from_mapping(context_policy)
        self.context_resolved_policy = PolicyResolver().resolve(
            session={"context_profile": context_profile} if context_profile else None,
            provider=self.provider,
            model=self.model_name,
            model_config=model_config,
            policy=_v2_policy,
        )
        self._context_diagnostics = self._build_context_diagnostics(_v2_policy)

        # keep the new-engine bridge in sync with the effective policy/mode
        try:
            self.context_engine.mode = self.context_mode
            self.context_engine.policy = _v2_policy
        except Exception:
            pass

        self._context_diagnostics_lock = False

        # Reasoning level

        self._reasoning_level = reasoning_level
        self._reasoning_controller = None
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
            pass
        
        # Task Management
        from logicore.tasks import TaskManager, TaskStore, ActivityTracker, SessionProgressWriter, set_task_manager
        from logicore.config import settings
        # Task/session/plan history lives under the config-controlled root,
        # never the cwd. workspace_root (if any) stays for project-scoped use.
        self._task_base_dir = str(settings.paths.tasks_dir)
        self._active_session_id = contextvars.ContextVar(f"logicore_session_{id(self)}", default=None)
        self._task_managers = {}
        self._task_stores = {}
        self._task_tool_contexts = {}
        self._execution_logs = {}
        self._session_orchestrators = {}
        self._task_store = None
        self._task_manager = None
        self._task_tool_context = None  # Context for dependency injection
        self._activity_tracker = ActivityTracker()
        self._agent_id = agent_id or f"agent-{id(self)}"
        self._session_progress_writers: Dict[str, SessionProgressWriter] = {}
        
        # Plan Mode
        self._plan_mode_enabled = plan_mode
        self._planner = None
        if plan_mode:
            try:
                from logicore.runtime.planner import PlanService
                self._planner = PlanService(project_dir=None)
            except ImportError:
                pass

        # Tool Management (workspace_root is scoped per-Agent via ToolContext —
        # never mutate the module-global _workspace_root across concurrent agents).
        self.internal_tools = []
        self.disabled_tools = set()
        self.workspace_root = os.path.realpath(workspace_root) if workspace_root else None
        
        # Composable components
        # Fall back to env var so child subprocesses (e.g. bash tool running a
        # script that creates its own Agent) inherit the parent's timeout.
        if approval_timeout is None:
            _env_timeout = os.environ.get("LOGICORE_APPROVAL_TIMEOUT")
            if _env_timeout is not None:
                try:
                    approval_timeout = float(_env_timeout)
                except (ValueError, TypeError):
                    pass
        self.tool_executor = tool_executor or ToolExecutor(
            debug=debug,
            approval_timeout=approval_timeout,
            allow_tools=allow_tools,
            workspace_root=self.workspace_root,
        )
        if tool_executor is not None and self.workspace_root and not getattr(tool_executor, "workspace_root", None):
            tool_executor.workspace_root = self.workspace_root
        self.input_enricher = input_enricher or InputEnricher(
            workspace_root=workspace_root,
            debug=debug,
            vision_available=lambda: self._is_vision_enabled(),
        )
        self._chat_orchestrator = chat_orchestrator or ChatOrchestrator(agent=self, debug=debug)
        
        # Skills Management
        self.skills: List[Skill] = []
        self._skill_tools_registered: set = set()  # Track which skills have tools registered
        
        # Session Management
        self.sessions: Dict[str, AgentSession] = {}
        self._session_locks: Dict[str, "asyncio.Lock"] = {}
        
        # Execution Tracking
        self.execution_log: List[str] = []
        
        # Tool support flag
        self.supports_tools = False
        self.tools_disabled_reason = None
        
        # Handle tools parameter (check explicit tool_preset before empty/None defaults)
        if tool_preset and tool_preset in TOOL_PRESETS and tools is None:
            self.load_tools_preset(tool_preset)
        elif tools is None:
            # PATH A: Lazy user — load ALL internal tools + skill metadata
            self.load_default_tools()
        elif tools == []:
            if tool_preset and tool_preset in TOOL_PRESETS:
                self.load_tools_preset(tool_preset)
            else:
                # PATH B empty: structural only, respect load_plan_tools flag
                self._load_structural_tools(
                    load_planning=load_plan_tools,
                    load_skills=(skills is not None and skills != [])
                )
        elif isinstance(tools, list):
            # PATH B explicit: resolve toolset names, load ONLY specified tools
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
            # Optionally add plan tools for complex reasoning
            if load_plan_tools:
                self._load_plan_tools_only()
            # NO auto-skill loading — user passes skills=[...] explicitly
            self._rebuild_system_prompt_with_tools()
        elif tool_preset and tool_preset in TOOL_PRESETS:
            self.load_tools_preset(tool_preset)
        else:
            self.load_default_tools()
        
        if skills:
            self.load_skills(skills)
        
        # Callbacks
        self.callbacks = {
            "on_tool_start": None,
            "on_tool_end": None,
            "on_tool_approval": None,
            "on_final_message": None,
        }
        
        # Tool Approval Control
        self.auto_approve_all = False

        # Persistent memory plugin (opt-in): attach last, after tools, the
        # orchestrator (hook system) and the system prompt all exist.
        if memory is not None:
            self.use(memory)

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

    # === Storage Persistence ===

    def attach_storage(self, storage: Any) -> Any:
        """Attach a modular ``StorageManager``, ``DatabaseBackend``, or ``MediaBackend``.

        Ensures the backend is initialized and returns the active ``StorageManager``.
        """
        from logicore.storage import StorageManager, DatabaseBackend, MediaBackend

        if isinstance(storage, StorageManager):
            manager = storage
        elif isinstance(storage, DatabaseBackend):
            manager = StorageManager.from_backends(db=storage)
        elif isinstance(storage, MediaBackend):
            if isinstance(self._storage, StorageManager):
                self._storage._media = storage
                storage.initialize()
                return self._storage
            manager = StorageManager.from_backends(media=storage)
        else:
            # Allow duck-typed storage managers in tests/custom integrations
            manager = storage

        if hasattr(manager, "initialized") and not manager.initialized and hasattr(manager, "initialize"):
            manager.initialize()
        self._storage = manager
        return manager

    def detach_storage(self) -> Any:
        """Detach and return the currently attached storage manager without closing it."""
        prev = self._storage
        self._storage = None
        return prev

    # === Generic plugins (Persistent Memory v2) ===

    def use(self, plugin: Any) -> Any:
        """Attach a plugin (e.g. ``PersistentMemory``) and return ``self`` (fluent).

        Mirrors ``attach_storage``: the plugin's ``attach_to(agent)`` owns
        registration of its tools/hooks. Attaching mid-session is allowed:
        a plugin that injects a static prompt section performs one prompt
        rebuild (one-time prefix update), frozen thereafter.
        """
        attach = getattr(plugin, "attach_to", None)
        if not callable(attach):
            raise TypeError(f"plugin {plugin!r} does not provide attach_to(agent)")
        attach(self)
        if plugin not in self._plugins:
            self._plugins.append(plugin)
        if getattr(plugin, "_is_persistent_memory", False):
            self._memory = plugin
        return self

    def unuse(self, plugin: Any) -> Any:
        """Detach a plugin previously attached with :meth:`use` (returns ``self``)."""
        detach = getattr(plugin, "detach_from", None)
        if callable(detach):
            detach(self)
        if plugin in self._plugins:
            self._plugins.remove(plugin)
        if getattr(self, "_memory", None) is plugin:
            self._memory = None
        return self

    def _persist_session(self, session_id: str, response: str = "") -> None:
        """Persist session and authoritative per-session telemetry (best-effort)."""
        if not self._storage or not self._storage.initialized:
            return
        try:
            session_obj = self.sessions.get(session_id)
            if not session_obj:
                return
            provider_name = getattr(self.provider, "provider_name", "") or (
                self.provider.__class__.__name__ if hasattr(self, "provider") else ""
            )

            # Persist only new/changed VFS files when a media backend is attached
            file_refs = []
            existing_meta = session_obj.metadata or {}
            prev_refs = {
                r.get("name"): r for r in (existing_meta.get("_vfs_files") or []) if isinstance(r, dict)
            }
            if session_obj.files and getattr(self._storage, "has_media", True):
                from logicore.storage.utils import sha256_bytes

                hash_map = self._persisted_file_hashes.setdefault(session_id, {})
                for fname, content in session_obj.files.items():
                    file_id = self._safe_file_id(fname)
                    data = content.encode("utf-8") if isinstance(content, str) else content
                    digest = sha256_bytes(data)
                    if hash_map.get(fname) == digest and fname in prev_refs:
                        file_refs.append(prev_refs[fname])
                        continue
                    mime = self._guess_mime(fname)
                    info = self._storage.save_attachment(session_id, file_id, data, mime)
                    hash_map[fname] = digest
                    file_refs.append({"name": fname, "path": info.path, "mime": info.mime, "sha256": info.sha256})

            meta = dict(existing_meta)
            if file_refs:
                meta["_vfs_files"] = file_refs
                session_obj.metadata["_vfs_files"] = file_refs

            if getattr(self._storage, "has_db", True):
                self._storage.save_session(
                    session_id,
                    session_obj.messages,
                    provider=provider_name,
                    model=getattr(self, "model_name", ""),
                    metadata=meta if meta else None,
                )
                su = self._session_usage.get(session_id)
                if su is not None:
                    upsert = getattr(self._storage, "upsert_telemetry", None) or self._storage.save_telemetry
                    upsert(
                        session_id,
                        input_tokens=int(su.get("input_tokens", 0)),
                        output_tokens=int(su.get("output_tokens", 0)),
                        cache_read_tokens=int(su.get("cache_read_tokens", 0)),
                        cache_write_tokens=int(su.get("cache_write_tokens", 0)),
                        reasoning_tokens=int(su.get("reasoning_tokens", 0)),
                        tool_calls=int(su.get("tool_calls", 0)),
                        api_calls=int(su.get("api_calls", 0)),
                        estimated_cost_usd=float(su.get("estimated_cost_usd", 0.0)),
                        cost_status=str(su.get("cost_status", "unknown")),
                    )
        except Exception as e:
            logger.warning(f"[Agent] Storage persistence failed for session={session_id}: {e}")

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
                    pass
            except Exception:
                pass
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
        """Verify prompt-documented tools are actually executable.

        The prompt is built from two sources that can drift from the executor:
        the ``internal_tools`` schemas (the "Available Tools" section) and the
        hardcoded few-shot examples (e.g. ``write_file(...)``). We reconcile
        both against the live executor registry.

        Severity is split so production stays quiet:
        - Schema-level phantoms (a tool we tell the model is "available" but
          cannot execute) are authoritative wiring bugs -> always warned.
        - Example/prose-referenced names (incl. Agent API methods documented as
          if they were tools) are documentation drift -> debug-only.

        Args:
            tool_schemas: Tool schemas that were just fed into prompt construction.
            prompt_text: The fully assembled system prompt (examples included).

        Returns:
            Sorted list of phantom tool names found (empty if none).
        """
        executable = set(self.tool_executor.get_registered_tool_names())

        # 1. Every schema documented in the prompt must be executable.
        schema_phantoms: set = set()
        for t in (tool_schemas or []):
            name = t.get("function", {}).get("name") if isinstance(t, dict) else None
            if name and name not in executable:
                schema_phantoms.add(name)

        # 2. Scan few-shot examples / prose for ``name(`` call references.
        import re
        call_refs = set(re.findall(r"`([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", prompt_text or ""))
        ref_phantoms = {n for n in call_refs if n not in executable}

        if schema_phantoms:
            logger.warning(
                "[Agent] System prompt lists tools with no registered executor "
                "(phantom tools): %s", sorted(schema_phantoms)
            )
        if ref_phantoms:
            logger.debug(
                "[Agent] Prompt references tool-like names with no executor "
                "(review for drift): %s", sorted(ref_phantoms)
            )

        return sorted(schema_phantoms | ref_phantoms)

    # === Skill Management ===
    
    def _get_skill_roots(self) -> List[str]:
        """Return ordered, deduplicated skill roots (workspace, custom, home, defaults)."""
        from logicore.skills.installer import discover_skill_roots
        return discover_skill_roots(
            workspace_root=getattr(self, "workspace_root", None),
            extra_roots=getattr(self, "_extra_skill_roots", None),
            include_defaults=True,
            include_user_home=True,
        )

    def _build_skills_prompt_section(self) -> str:
        """Build a generic, prompt-injection-safe skills index for the system prompt.

        Emits JSON-quoted untrusted metadata (``id``, ``name``, ``description``) across
        all loaded/discovered skill roots without hardcoding domain-specific wording.
        """
        from logicore.skills.installer import format_skills_prompt_lines

        records: List[Dict[str, str]] = []
        seen_ids: set[str] = set()
        for skill in (self.skills or []):
            if not getattr(skill, "is_enabled", True):
                continue
            sid = getattr(skill, "name", "") or ""
            if not sid or sid in seen_ids:
                continue
            seen_ids.add(sid)
            records.append({
                "id": sid,
                "name": getattr(getattr(skill, "metadata", None), "name", sid) or sid,
                "description": getattr(skill, "description", "") or "",
            })

        if not records:
            return ""
        body = format_skills_prompt_lines(records)
        return f"\n\n## Skills\n{body}\n"

    def _load_default_skills(self):
        """Load skill metadata across registered roots. Tools are registered on-demand via load_skill."""
        if not hasattr(self, '_skill_index_entries'):
            self._skill_index_entries = {}
        for root_dir in self._get_skill_roots():
            if not os.path.isdir(root_dir):
                continue
            index_entries, direct_skills = SkillLoader.discover_with_index(root_dir)
            for skill in direct_skills:
                self._skill_index_entries.setdefault(skill.name, (root_dir, None))
                self._register_skill_metadata(skill)
            for entry in index_entries:
                self._skill_index_entries.setdefault(entry.name, (root_dir, entry))
                skill = SkillLoader.load_skill_by_index(root_dir, entry.name)
                if skill:
                    self._register_skill_metadata(skill)

    def _resolve_tools(self, tools: list) -> list:
        """Expand toolset category names (e.g. ``"filesystem"``) to individual
        tool names.  Strings that are not recognised as category names are
        passed through as-is (they may be individual tool names or custom
        tool identifiers).  Callables and dicts are also passed through.
        """
        from logicore.tools.registry import TOOL_CATEGORIES

        resolved = []
        for item in tools:
            if isinstance(item, str) and item in TOOL_CATEGORIES:
                resolved.extend(TOOL_CATEGORIES[item])
            else:
                resolved.append(item)
        return resolved

    def _register_tool_by_name(self, tool_name: str):
        """Register a single built-in tool by its name from the global registry."""
        from logicore.tools.registry import ToolRegistry
        temp = ToolRegistry(enabled_tools=[tool_name])
        if temp.schemas:
            self.internal_tools.extend(temp.schemas)
            tool = temp.get_tool(tool_name)
            if tool:
                self.tool_executor.register_custom_tool(
                    tool_name,
                    tool.run,
                    description=getattr(tool, "description", ""),
                    schema=getattr(tool, "schema", None),
                )

    def _load_plan_tools_only(self):
        """Load plan + task tools without skills or other internals."""
        from logicore.tasks import get_task_tools, get_task_tools_with_context
        from logicore.tools.registry import TOOL_CATEGORIES, ToolRegistry

        self._ensure_task_manager()
        tools = (get_task_tools_with_context(self._task_tool_context)
                 if self._task_tool_context else get_task_tools())
        for tool in tools:
            self.tool_executor.register_custom_tool(tool.name, tool.run)

        plan_names = TOOL_CATEGORIES["task"] + TOOL_CATEGORIES["plan"]
        # Avoid duplicating schemas already loaded (e.g. from a custom tool list)
        existing_names = {
            t.get("function", {}).get("name") for t in self.internal_tools
            if isinstance(t, dict)
        }
        temp = ToolRegistry(enabled_tools=[n for n in plan_names if n not in existing_names])
        self.internal_tools.extend(temp.schemas)
        if not self.supports_tools:
            self.supports_tools = True
        self._rebuild_system_prompt_with_tools()

    def _load_structural_tools(self, load_planning=False, load_skills=False):
        """Load the minimum tool set when ``tools=[]``.

        ``ALWAYS_ON_TOOLS`` (task management, planning, ``load_skill``) are
        registered unconditionally. The registry contract says these must be
        available "regardless of ``tools=[]``", and they matter for correctness:
        without them ``supports_tools`` stays False, so **no tools array is ever
        sent to the provider**. The model — which still sees tool instructions
        in the system prompt — then writes its tool call into the answer text
        instead of emitting a native one, the orchestrator sees no tool calls
        and returns that text as the final answer. Result: the run stops right
        where the model tried to act and the user is prompted for the next
        turn, identically for every provider.

        When *load_planning* is True, the full task management + plan tool set
        is loaded.  When *load_skills* is True, skill metadata (index entries)
        and workspace skills are also registered so the agent can discover and
        load skills on demand.
        """
        from logicore.tasks import get_task_tools, get_task_tools_with_context
        from logicore.tools.registry import ToolRegistry

        # Task/plan executors first — their schemas come in below. The agent
        # always needs to be able to decompose and track multi-step work.
        self._ensure_task_manager()
        task_tools = (get_task_tools_with_context(self._task_tool_context)
                      if self._task_tool_context else get_task_tools())
        for tool in task_tools:
            self.tool_executor.register_custom_tool(tool.name, tool.run)

        if load_planning:
            # Plan + task schemas + prompt rebuild.
            self._load_plan_tools_only()

        # ALWAYS_ON floor: never let ``tools=[]`` drop below the minimum set
        # (also backfills the plan path, which does not include load_skill).
        existing = {
            t.get("function", {}).get("name")
            for t in self.internal_tools
            if isinstance(t, dict)
        }
        missing = [n for n in ALWAYS_ON_TOOLS if n not in existing]
        if missing:
            temp = ToolRegistry(enabled_tools=missing)
            self.internal_tools.extend(temp.schemas)
            self.supports_tools = True

        if load_skills:
            self._load_default_skills()
            self._load_workspace_skills()

        self._rebuild_system_prompt_with_tools()

    def _load_workspace_skills(self):
        """Auto-discover skills from workspace and home directories."""
        import pathlib
        search_paths = []
        # Check workspace_root if set
        if self.workspace_root:
            ws = pathlib.Path(self.workspace_root)
            for sub in (".agents/skills", "_agents/skills", ".agent/skills", "_agent/skills"):
                search_paths.append(ws / sub)
        # Always check user home ~/.agents/skills
        home = pathlib.Path.home()
        for sub in (".agents/skills", "_agents/skills"):
            search_paths.append(home / sub)

        loaded_names = {s.name for s in self.skills}
        for skill_dir in search_paths:
            if skill_dir.exists():
                discovered = SkillLoader.discover(str(skill_dir))
                for skill in discovered:
                    if skill.name not in loaded_names:
                        self._register_skill(skill)
                        loaded_names.add(skill.name)

    def _load_default_skills_for_preset(self, preset: str):
        skip_skill_presets = {"minimal", "lightweight"}
        if preset in skip_skill_presets:
            return
        self._load_default_skills()
        
    def load_skills(self, skills):
        defaults_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "defaults")
        for item in skills:
            if isinstance(item, Skill):
                self._register_skill(item)
            elif isinstance(item, str):
                if any(s.name == item for s in self.skills):
                    continue
                skill_path = os.path.join(defaults_dir, item)
                skill = SkillLoader.load(skill_path)
                if not skill and hasattr(self, '_skill_index_entries') and item in self._skill_index_entries:
                    skill_dir, entry = self._skill_index_entries[item]
                    skill = SkillLoader.load_skill_by_index(skill_dir, item)
                if not skill and self.workspace_root:
                    ws_skills = SkillLoader.discover_workspace_skills(self.workspace_root)
                    for ws_skill in ws_skills:
                        if ws_skill.name.lower() == item.lower():
                            skill = ws_skill
                            break
                if skill:
                    self._register_skill(skill)
        if self.skills:
            self._rebuild_system_prompt_with_tools()

    def load_skill(self, skill: Skill):
        self._register_skill(skill)
        self._rebuild_system_prompt_with_tools()

    def unload_skill(self, skill_name: str) -> bool:
        skill_to_remove = None
        for skill in self.skills:
            if skill.name == skill_name:
                skill_to_remove = skill
                break
        if not skill_to_remove:
            return False
        skill_tool_names = {
            cap.name for cap in skill_to_remove.get_registered_capabilities()
            if cap.schema
        }
        self.internal_tools = [
            t for t in self.internal_tools
            if t.get("function", {}).get("name") not in skill_tool_names
        ]
        for tool_name in skill_tool_names:
            self.tool_executor.unregister_skill_tool(tool_name)
        self.skills.remove(skill_to_remove)
        self._rebuild_system_prompt_with_tools()
        return True

    def enable_skill(self, skill_name: str) -> bool:
        for skill in self.skills:
            if skill.name == skill_name:
                skill.enable()
                self._rebuild_system_prompt_with_tools()
                return True
        return False

    def disable_skill(self, skill_name: str) -> bool:
        for skill in self.skills:
            if skill.name == skill_name:
                skill.disable()
                self._rebuild_system_prompt_with_tools()
                return True
        return False

    def load_skill_from_index(self, skill_name: str) -> bool:
        if not hasattr(self, '_skill_index_entries') or skill_name not in self._skill_index_entries:
            return False
        skills_dir, entry = self._skill_index_entries[skill_name]
        skill = SkillLoader.load_skill_by_index(skills_dir, skill_name)
        if skill:
            self._register_skill(skill)
            self._rebuild_system_prompt_with_tools()
            return True
        return False

    def list_available_skills(self) -> List[Dict[str, Any]]:
        result = []
        for skill in self.skills:
            result.append({
                "name": skill.name,
                "description": skill.description,
                "status": "loaded",
                "capabilities": len(skill.capabilities),
                "examples": len(skill.examples),
                "templates": len(skill.templates),
                "validation_rules": len(skill.validation_rules),
                "enabled": skill.is_enabled
            })
        if hasattr(self, '_skill_index_entries'):
            loaded_names = {s.name for s in self.skills}
            for name, (skills_dir, entry) in self._skill_index_entries.items():
                if name not in loaded_names:
                    result.append({
                        "name": entry.name,
                        "description": entry.description,
                        "status": "indexed",
                        "trigger": entry.trigger,
                        "cost_tier": entry.cost_tier
                    })
        return result

    def _register_skill(self, skill: Skill):
        """Register a skill and its tool capabilities."""
        if any(s.name == skill.name for s in self.skills):
            return
        self.skills.append(skill)
        self._register_skill_tools(skill)

    def _register_skill_metadata(self, skill: Skill):
        """Register a skill for metadata only (no tool registration).

        Used during startup to keep skill metadata available for the index
        without bloating the system prompt with skill tool schemas.
        Tools are registered on-demand when load_skill is called.
        """
        if any(s.name == skill.name for s in self.skills):
            return
        self.skills.append(skill)

    def _register_skill_tools(self, skill: Skill):
        """Register a skill's tool capabilities with the agent."""
        if skill.name in self._skill_tools_registered:
            return
        self._skill_tools_registered.add(skill.name)
        for cap in skill.get_registered_capabilities():
            if cap.schema:
                schema = dict(cap.schema)
                func = schema.get("function", {})
                func["x-origin"] = f"skill:{skill.name}"
                func["x-capability-type"] = cap.cap_type.value
                func["x-complexity"] = cap.complexity
                if cap.alternatives:
                    func["x-alternatives"] = cap.alternatives

                tool_name = func.get("name")
                existing_names = {
                    t.get("function", {}).get("name") for t in self.internal_tools
                    if isinstance(t, dict)
                }
                if tool_name in existing_names:
                    logger.warning(f"Tool naming conflict: skill '{skill.name}' registers '{tool_name}' — skipping")
                    continue
                self.internal_tools.append(schema)
                if cap.executor:
                    self.tool_executor.register_skill_tool(tool_name, cap.executor)

        if skill.has_capabilities():
            self.supports_tools = True

    # === Tool Management ===
    
    def load_default_tools(self):
        from logicore.tasks import get_task_tools, get_task_tool_schemas, get_task_tools_with_context
        # Ensure task manager is initialized
        self._ensure_task_manager()
        # Use context-based tools if available (multi-agent safe)
        tools = get_task_tools_with_context(self._task_tool_context) if self._task_tool_context else get_task_tools()
        # Register task-tool executors unconditionally so the agent can always
        # plan and track multi-step work.
        for tool in tools:
            self.tool_executor.register_custom_tool(tool.name, tool.run)
        # The full internal tool set (ALL_TOOL_SCHEMAS) already includes the
        # task tools. Only add their schemas separately when the loaded set
        # does not already contain them, otherwise they are rendered twice in
        # the system prompt (duplicate tool definitions + token bloat).
        loaded_names = {t.get("function", {}).get("name") for t in ALL_TOOL_SCHEMAS}
        task_schemas = get_task_tool_schemas()
        if not any(s.get("function", {}).get("name") in loaded_names for s in task_schemas):
            self.internal_tools.extend(task_schemas)
        self.internal_tools.extend(ALL_TOOL_SCHEMAS)
        self.supports_tools = True
        self._load_default_skills()
        self._rebuild_system_prompt_with_tools()
    
    def load_tools_preset(self, preset: str):
        if preset == "full":
            self.load_default_tools()
            return
        if preset not in TOOL_PRESETS:
            return
        preset_tools = TOOL_PRESETS[preset]
        from logicore.tasks import get_task_tools, get_task_tool_schemas, get_task_tools_with_context
        # Ensure task manager is initialized
        self._ensure_task_manager()
        # Use context-based tools if available (multi-agent safe)
        tools = get_task_tools_with_context(self._task_tool_context) if self._task_tool_context else get_task_tools()
        # Register task-tool executors unconditionally so the agent can always
        # plan and track multi-step work.
        for tool in tools:
            self.tool_executor.register_custom_tool(tool.name, tool.run)
        from logicore.tools.registry import ToolRegistry
        temp_registry = ToolRegistry(enabled_tools=preset_tools)
        # Avoid duplicating task-tool schemas: only add them if the preset does
        # not already include them (the smart/copilot presets do, minimal/
        # lightweight/webdev do not).
        loaded_names = {t.get("function", {}).get("name") for t in temp_registry.schemas}
        task_schemas = get_task_tool_schemas()
        if not any(s.get("function", {}).get("name") in loaded_names for s in task_schemas):
            self.internal_tools.extend(task_schemas)
        self.internal_tools.extend(temp_registry.schemas)
        self.supports_tools = True
        self._load_default_skills_for_preset(preset)
        self._rebuild_system_prompt_with_tools()
    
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
        self.internal_tools.append(schema)
        fn = schema.get("function") if isinstance(schema.get("function"), dict) else {}
        tool_name = fn.get("name")
        if tool_name:
            self.tool_executor.register_custom_tool(
                tool_name,
                executor,
                description=str(fn.get("description") or getattr(executor, "__doc__", "") or ""),
                schema=schema,
                is_read_only=is_read_only,
                is_destructive=is_destructive,
                requires_approval=requires_approval,
            )
            self.supports_tools = True
            self._rebuild_system_prompt_with_tools()

    def register_tool_from_function(self, func: Callable):
        import re
        name = func.__name__
        raw_doc = func.__doc__ or "No description provided."
        
        doc_lines = raw_doc.strip().split('\n')
        description_lines = []
        param_docs = {}
        
        in_args_section = False
        for line in doc_lines:
            stripped = line.strip()
            sphinx_match = re.match(r':param\s+(\w+)\s*:(.*)', stripped)
            if sphinx_match:
                param_docs[sphinx_match.group(1)] = sphinx_match.group(2).strip()
                continue
            if stripped.lower() in ('args:', 'arguments:', 'parameters:', 'params:'):
                in_args_section = True
                continue
            if stripped.lower().rstrip(':') in ('returns', 'raises', 'yields', 'examples', 'note', 'notes'):
                in_args_section = False
                continue
            if in_args_section and stripped:
                arg_match = re.match(r'(\w+)\s*(?:\([^)]*\))?\s*:(.*)', stripped)
                if arg_match:
                    param_docs[arg_match.group(1)] = arg_match.group(2).strip()
                continue
            if not in_args_section and stripped:
                description_lines.append(stripped)
        
        description = ' '.join(description_lines) if description_lines else raw_doc.strip()
        
        sig = inspect.signature(func)
        from typing import get_type_hints
        type_hints = get_type_hints(func)
        
        parameters = {"type": "object", "properties": {}, "required": []}
        for param_name, param in sig.parameters.items():
            if param_name == 'self': continue
            py_type = type_hints.get(param_name, str)
            json_type = "string"
            if py_type == int: json_type = "integer"
            elif py_type == float: json_type = "number"
            elif py_type == bool: json_type = "boolean"
            elif py_type == list: json_type = "array"
            elif py_type == dict: json_type = "object"
            pdesc = param_docs.get(param_name, f"The {param_name.replace('_', ' ')} value")
            parameters["properties"][param_name] = {"type": json_type, "description": pdesc}
            if param.default == inspect.Parameter.empty:
                parameters["required"].append(param_name)
                
        schema = {
            "type": "function",
            "function": {"name": name, "description": description.strip(), "parameters": parameters}
        }
        self.add_custom_tool(schema, func)

    def _build_context_diagnostics(self, policy) -> Dict[str, Any]:
        resolved = getattr(self, "context_resolved_policy", None)
        return {
            "context_mode": getattr(self, "context_mode", "off"),
            "context_policy": getattr(self, "context_policy", None),
            "context_profile": getattr(self, "context_profile", None),
            "context_services": getattr(self, "context_services", None),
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
        """Load a previous session from storage and reconstruct the in-memory state.

        Returns ``None`` when no prior data exists or storage is not configured.
        The current agent's system prompt is always used (not the stored one),
        so prompt updates are automatically picked up.
        """
        if not self._storage or not self._storage.initialized:
            return None
        try:
            stored = self._storage.load_session(session_id)
            if not stored:
                return None
            logger.debug(
                "[Agent] restoring session %s from storage | messages=%d",
                session_id, len(stored),
            )
            # Reconstruct: use current system prompt, restore conversation history
            session = AgentSession(session_id, self.default_system_message)
            # Strip old system message(s) but preserve compression summaries
            history = []
            for m in stored:
                if m.get("role") == "system":
                    content = m.get("content", "")
                    # Keep compression summaries (they contain vital context)
                    if "Previous Conversation Summary" in content:
                        history.append(m)
                else:
                    history.append(m)
            # Rebuild messages list: current system prompt + old conversation
            session.messages = [{"role": "system", "content": self.default_system_message}] + history
            # Restore metadata (tags, last_tool_directory, etc.)
            saved_meta = self._storage.load_session_metadata(session_id)
            if saved_meta:
                # Rehydrate VFS files from Tier-3 assets folder using the stored refs
                refs = saved_meta.pop("_vfs_files", None)
                if refs:
                    for ref in refs:
                        try:
                            data = self._storage.load_attachment(ref["path"])
                            if data is None:
                                continue
                            content = data.decode("utf-8") if ref.get("mime", "").startswith("text/") or self._is_text(data) else data.decode("utf-8", "replace")
                            session.files[ref["name"]] = content
                        except Exception as fe:
                            if self.debug:
                                logger.warning("[Agent] failed to restore file %s: %s", ref.get("name"), fe)
                session.metadata.update(saved_meta)
            return session
        except Exception as e:
            if self.debug:
                logger.warning("[Agent] failed to restore session %s: %s", session_id, e)
            return None

    @staticmethod
    def _is_text(data: bytes) -> bool:
        """Heuristic: treat content as text if it decodes cleanly as UTF-8."""
        try:
            data.decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False

    @staticmethod
    def _safe_file_id(name: str) -> str:
        """Turn a VFS filename into a filesystem-safe, unique-per-session id."""
        import re
        base = re.sub(r"[^A-Za-z0-9._-]", "_", name)
        if not base:
            base = "file"
        return base

    @staticmethod
    def _guess_mime(name: str) -> str:
        """Best-effort MIME guess from a filename extension."""
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        return {
            "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
            "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml",
            "pdf": "application/pdf", "txt": "text/plain", "csv": "text/csv",
            "json": "application/json", "md": "text/markdown", "html": "text/html",
            "htm": "text/html", "css": "text/css", "js": "text/javascript",
            "zip": "application/zip",
        }.get(ext, "application/octet-stream")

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
            self._task_manager = None
            self._task_store = None
            self._task_tool_context = None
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
        request = str(text or "").lower()
        return bool(re.search(r"\b(remind|reminder|notify|notification|ping me|in next \d+\s*(sec|second|seconds|min|minute|minutes))\b", request))

    def _has_unverified_reminder_claim(self, content: str) -> bool:
        response = (content or "").lower()
        claim_patterns = [
            r"\b(i('| wi)?ll|i can|got it)\b.*\b(remind|reminder|ping|notify)\b",
            r"\b(pop|ping)\b.*\b(in\s+\d+\s*(sec|second|seconds|min|minute|minutes))\b",
            r"\bi('| wi)?ll\s+.*\b(in\s+\d+\s*(sec|second|seconds|min|minute|minutes))\b",
        ]
        return any(re.search(pattern, response) for pattern in claim_patterns)

    def _extract_reminder_window_seconds(self, text: Any) -> Optional[int]:
        request = str(text or "").lower()
        m = re.search(r"(\d+)\s*(sec|second|seconds|min|minute|minutes|hr|hour|hours)", request)
        if not m:
            return None
        value = int(m.group(1))
        unit = m.group(2)
        if unit.startswith("sec"): return value
        if unit.startswith("min"): return value * 60
        if unit.startswith("hr") or unit.startswith("hour"): return value * 3600
        return None

    def _build_reminder_routing_hint(self, text: Any, tool_names: List[str]) -> Optional[str]:
        if not self._is_reminder_like_request(text):
            return None
        seconds = self._extract_reminder_window_seconds(text)
        has_cron = "add_cron_job" in tool_names
        if seconds is not None and seconds < 60:
            return (
                "<reminder_routing_hint>\n"
                "User requested a sub-minute reminder. Cron tools are minute-granularity and cannot satisfy seconds-level reminders. "
                "Do not call add_cron_job for this request.\n"
                "</reminder_routing_hint>"
            )
        if has_cron:
            return (
                "<reminder_routing_hint>\n"
                "For reminder/scheduling requests that are minute-level or greater, prefer cron tools first.\n"
                "</reminder_routing_hint>"
            )
        return None

    def _normalize_tool_paths(self, session: AgentSession, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(args, dict):
            return args
        file_tools = {"read_file", "edit_file", "write_file", "delete_file"}
        if tool_name not in file_tools:
            return args
        file_path = args.get("file_path")
        if not isinstance(file_path, str) or not file_path.strip():
            return args
        path_str = file_path.strip()
        if os.path.isabs(path_str):
            return args
        if any(sep in path_str for sep in ("/", "\\")):
            return args
        last_dir = session.metadata.get("last_tool_directory")
        if not isinstance(last_dir, str) or not last_dir:
            return args
        candidate = os.path.join(last_dir, path_str)
        if tool_name == "write_file" or os.path.exists(candidate):
            normalized = args.copy()
            normalized["file_path"] = candidate
            return normalized
        return args

    def _update_tool_directory_context(self, session: AgentSession, tool_name: str, args: Dict[str, Any], result: Dict[str, Any]):
        if not isinstance(result, dict) or not bool(result.get("success")):
            return
        if tool_name == "list_files":
            directory = args.get("directory") if isinstance(args, dict) else None
            if isinstance(directory, str) and directory.strip() and directory.strip() != ".":
                session.metadata["last_tool_directory"] = os.path.normpath(directory.strip())
            return
        if tool_name in {"write_file", "read_file", "edit_file", "delete_file"} and isinstance(args, dict):
            file_path = args.get("file_path")
            if not isinstance(file_path, str) or not file_path.strip():
                return
            normalized = os.path.normpath(file_path.strip())
            if os.path.isdir(normalized):
                session.metadata["last_tool_directory"] = normalized
            else:
                parent = os.path.dirname(normalized)
                if parent:
                    session.metadata["last_tool_directory"] = parent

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
            self._task_store, self._task_manager, self._task_tool_context = store, manager, context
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
        self._default_task_manager = value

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
                        pass
                    if emitter.final is None:
                        emitter.final = ""
                except Exception as e:  # isolate unexpected producer errors
                    try:
                        emitter.emit(StreamEvent.create(
                            StreamEventType.ERROR, {"message": str(e), "recoverable": False}
                        ))
                    except Exception:
                        pass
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
    
    def print_execution_summary(self) -> str:
        if not self.execution_log:
            return "No execution logged"
        return "\n".join(self.execution_log)
    
    def get_execution_summary_dict(self) -> Optional[Dict[str, Any]]:
        if not self.execution_log:
            return None
        return {"log": self.execution_log}
    
    def get_execution_summary_json(self) -> Optional[str]:
        if not self.execution_log:
            return None
        return json.dumps({"log": self.execution_log}, indent=2)

    def _generate_execution_summary(self) -> str:
        if not self.execution_log:
            return "No execution steps were recorded."
        summary_parts = ["## Execution Summary", "", f"I completed **{len(self.execution_log)} execution steps**.", ""]

        # Extract tool calls with success/failure status
        tool_calls = [log for log in self.execution_log if "SUCCEEDED" in log or "FAILED" in log]
        if tool_calls:
            summary_parts.append("### Tools Used")
            summary_parts.append("```")
            for entry in tool_calls[-20:]:
                summary_parts.append(entry)
            summary_parts.append("```")

        # Extract file operations
        files_created = set()
        files_modified = set()
        for log in self.execution_log:
            log_lower = log.lower()
            if "write_file" in log_lower or "created file" in log_lower:
                # Try to extract file path
                for part in log.split():
                    if part.endswith(('.py', '.js', '.ts', '.txt', '.md', '.json', '.html', '.css')):
                        files_created.add(part.rstrip(','))
            elif "edit_file" in log_lower or "edited file" in log_lower or "modified" in log_lower:
                for part in log.split():
                    if part.endswith(('.py', '.js', '.ts', '.txt', '.md', '.json', '.html', '.css')):
                        files_modified.add(part.rstrip(','))

        if files_created or files_modified:
            summary_parts.append("### Files Affected")
            if files_created:
                summary_parts.append("**Created:**")
                for f in sorted(files_created):
                    summary_parts.append(f"- `{f}`")
            if files_modified:
                summary_parts.append("**Modified:**")
                for f in sorted(files_modified):
                    summary_parts.append(f"- `{f}`")
            summary_parts.append("")

        # Extract test results
        test_results = [log for log in self.execution_log if "test" in log.lower() and ("pass" in log.lower() or "fail" in log.lower() or "error" in log.lower())]
        if test_results:
            summary_parts.append("### Test Results")
            summary_parts.append("```")
            for entry in test_results[-10:]:
                summary_parts.append(entry)
            summary_parts.append("```")

        return "\n".join(summary_parts)

    # === Cleanup ===
    
    async def cleanup(self):
        for manager in self.tool_executor.mcp_managers:
            await manager.cleanup()
        # Stop the snapshot worker so its thread doesn't block process exit
        if self._storage and hasattr(self._storage, 'close'):
            try:
                self._storage.close(drain_timeout=2.0)
            except Exception:
                pass
        # Persistent memory plugins: flush buffered deltas (crash-safe outbox)
        # and stop their daemon workers. Off-loop: close() may drain briefly.
        for _plugin in list(getattr(self, "_plugins", []) or []):
            try:
                await asyncio.to_thread(_plugin.close)
            except Exception:
                pass
        self._plugins = []
        self._memory = None
