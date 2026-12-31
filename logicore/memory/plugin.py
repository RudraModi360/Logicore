"""PersistentMemory — opt-in plugin facade for Persistent Memory v2.

Mirrors ``StorageManager.attach_to(agent)`` / ``Agent.attach_storage``:

    memory = PersistentMemory(config=PersistentMemoryConfig(scope="hybrid"))
    agent = Agent(...).use(memory)          # or Agent(..., memory=memory)
    agent.unuse(memory)                      # flush + detach + stop daemon

When never attached, zero threads, hooks, tools or disk writes happen.
The ACTIVE_INDEX is loaded once at attach (session start) and frozen into
the static system prefix; mid-session attach performs a single one-time
prefix update (the context adapter recalibrates once) and is frozen after.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from typing import Any, Dict, List, Optional

from logicore.memory.config import PersistentMemoryConfig
from logicore.memory.reader import MemoryReader
from logicore.memory.salience import SalienceGate, is_trivial_text
from logicore.memory.storage import ScopedMemoryStore
from logicore.memory.tools import ReadMemoryTool, SaveMemoryTool
from logicore.memory.worker import MemoryDaemonWorker
from logicore.runtime.hooks.types import HookAction, HookPoint, HookResult

logger = logging.getLogger(__name__)

HOOK_NAME = "persistent_memory_after_turn"
READ_TOOL_NAME = "read_memory"
SAVE_TOOL_NAME = "save_memory"


class PersistentMemory:
    """Plugin facade: store + reader + daemon worker + buffer, one object."""

    _is_persistent_memory = True

    def __init__(
        self,
        config: Optional[PersistentMemoryConfig] = None,
        **config_kwargs: Any,
    ):
        if config is None:
            config = PersistentMemoryConfig(**config_kwargs)
        elif config_kwargs:
            config = replace(config, **config_kwargs)
        self.config = config
        self._store: Optional[ScopedMemoryStore] = None
        self._reader: Optional[MemoryReader] = None
        self._worker: Optional[MemoryDaemonWorker] = None
        self._gate = SalienceGate(config)
        self._agent: Any = None
        self._hook_system: Any = None
        self._attached = False
        self._frozen_index = ""
        self._buffers: Dict[str, Dict[str, Any]] = {}
        self._buffer_lock = threading.Lock()
        self._compaction_wired = False

    # ------------------------------------------------------------- properties

    @property
    def store(self) -> Optional[ScopedMemoryStore]:
        return self._store

    @property
    def worker(self) -> Optional[MemoryDaemonWorker]:
        return self._worker

    @property
    def reader(self) -> Optional[MemoryReader]:
        return self._reader

    @property
    def attached(self) -> bool:
        return self._attached

    # ------------------------------------------------------------- lifecycle

    def ensure_started(self, workspace_root: Optional[str] = None) -> ScopedMemoryStore:
        """Build store/reader/worker lazily (no disk writes until attach/start)."""
        if self._store is None:
            roots = self.config.resolve_roots(workspace_root)
            self._store = ScopedMemoryStore(
                roots,
                outbox_root=self.config.outbox_root(),
                summary_max_chars=self.config.index_summary_max_chars,
                debug=self.config.debug,
            )
            self._reader = MemoryReader(self._store, self.config, on_touch=self._on_touch)
            self._worker = MemoryDaemonWorker(self._store, self.config, on_idle=self._maybe_flush_idle)
        return self._store

    def start_worker(self) -> None:
        """Start the daemon without an agent (used by the legacy shim)."""
        if not self.config.enabled:
            return
        self.ensure_started()
        assert self._worker is not None
        self._worker.start()

    def stop_worker(self, timeout: Optional[float] = None) -> None:
        if self._worker:
            self._worker.stop(timeout=self.config.drain_timeout if timeout is None else timeout)

    def frozen_index_text(self) -> str:
        if self._attached:
            return self._frozen_index
        if self._store is None:
            return ""
        return self._store.load_active_index_text(
            self.config.read_root_names(), max_lines=self.config.max_active_index_lines
        )

    # ------------------------------------------------------------- attach/detach

    def attach_to(self, agent: Any) -> "PersistentMemory":
        if self._attached and self._agent is agent:
            return self
        if getattr(agent, "_memory", None) is not None and getattr(agent, "_memory") is not self:
            try:
                agent._memory.detach_from(agent)
            except Exception as exc:
                logger.debug("[persistent-memory] prior plugin detach failed: %s", exc)
        self._agent = agent
        if not self.config.enabled:
            self._attached = True
            return self

        self.ensure_started(getattr(agent, "workspace_root", None))
        assert self._store is not None and self._reader is not None and self._worker is not None

        # 1) Freeze the index BEFORE registering tools: add_custom_tool rebuilds
        #    the system prompt, and the rebuild re-applies this section.
        self._frozen_index = self._store.load_active_index_text(
            self.config.read_root_names(), max_lines=self.config.max_active_index_lines
        )
        agent._persistent_memory_index = self._frozen_index or None
        agent._memory = self

        # 2) Tools (dynamic registration; absent entirely when detached).
        read_tool = ReadMemoryTool(self._reader)
        self._register_tool(agent, read_tool)
        if self.config.enable_explicit_save_tool:
            self._register_tool(agent, SaveMemoryTool(self.save_memory))

        # 3) AFTER_TURN capture hook on the orchestrator's OWN HookSystem.
        #    ChatOrchestrator caches _hook_system at construction; creating a
        #    fresh one on the agent here would never fire.
        hook_system = self._find_hook_system(agent)
        hook_system.add_hook(
            name=HOOK_NAME,
            hook_point=HookPoint.AFTER_TURN,
            hook_fn=self._after_turn_hook,
            priority=150,
            description="Buffer this turn's delta for background memory extraction",
        )
        self._hook_system = hook_system

        # 3b) Compaction piggyback: flush this session's buffered delta to the
        # daemon whenever the experiment context adapter compacts it.
        self._wire_compaction_callback(agent)

        # 4) Daemon worker (recovers any crashed outbox jobs).
        self._worker.start()
        self._attached = True
        return self

    def detach_from(self, agent: Any = None) -> "PersistentMemory":
        agent = agent if agent is not None else self._agent
        if agent is None and not self._attached:
            self.stop_worker()
            return self
        # Flush buffered deltas into the crash-safe outbox first.
        try:
            self._flush_all_buffers()
        except Exception as exc:
            logger.warning("[persistent-memory] buffer flush on detach failed: %s", exc)
        if agent is not None:
            self._unwire_compaction_callback(agent)
            if self._hook_system is not None:
                try:
                    self._hook_system.remove_hook(HOOK_NAME, HookPoint.AFTER_TURN)
                except Exception as exc:
                    logger.debug("[persistent-memory] hook removal failed: %s", exc)
            self._unregister_tool(agent, READ_TOOL_NAME)
            if self.config.enable_explicit_save_tool:
                self._unregister_tool(agent, SAVE_TOOL_NAME)
            if getattr(agent, "_memory", None) is self:
                agent._memory = None
            if getattr(agent, "_persistent_memory_index", None) is not None:
                agent._persistent_memory_index = None
                try:
                    agent._rebuild_system_prompt_with_tools()
                except Exception as exc:
                    logger.debug("[persistent-memory] system prompt rebuild on detach failed: %s", exc)
        self.stop_worker()
        self._attached = False
        self._agent = None
        self._hook_system = None
        self._frozen_index = ""
        return self

    def close(self) -> None:
        """Detach (if attached) and stop the daemon. Idempotent."""
        if self._attached or self._agent is not None:
            self.detach_from(self._agent)
        else:
            self.stop_worker()

    def __enter__(self) -> "PersistentMemory":
        self.ensure_started()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------------- tool/hook plumbing

    def _register_tool(self, agent: Any, tool: Any) -> None:
        if hasattr(agent, "add_custom_tool"):
            is_ro = tool.is_read_only() if hasattr(tool, "is_read_only") else None
            agent.add_custom_tool(tool.schema, tool.run, is_read_only=is_ro)
        elif hasattr(agent, "tool_executor"):
            agent.tool_executor.register_custom_tool(
                tool.name, tool.run, description=tool.description, schema=tool.schema,
                is_read_only=tool.is_read_only() if hasattr(tool, "is_read_only") else None,
            )
            agent.internal_tools.append(tool.schema)
            agent.supports_tools = True

    def _unregister_tool(self, agent: Any, name: str) -> None:
        try:
            agent.internal_tools = [
                t for t in getattr(agent, "internal_tools", [])
                if not (isinstance(t, dict) and (t.get("function") or {}).get("name") == name)
            ]
        except Exception as exc:
            logger.debug("[persistent-memory] unregister schema %s failed: %s", name, exc)
        executor = getattr(agent, "tool_executor", None)
        if executor is not None:
            unregister = getattr(executor, "unregister_custom_tool", None)
            if callable(unregister):
                try:
                    unregister(name)
                except Exception as exc:
                    logger.debug("[persistent-memory] unregister executor %s failed: %s", name, exc)

    # ------------------------------------------------------------- compaction piggyback

    def _on_compaction(self, session_id: str) -> bool:
        """Adapter callback: compaction folded this session — flush its buffer."""
        try:
            return self._flush_session(str(session_id), reason="compaction")
        except Exception as exc:  # failure isolation: never break prepare_messages
            logger.debug("[persistent-memory] compaction flush failed: %s", exc)
            return False

    def _wire_compaction_callback(self, agent: Any) -> None:
        engine = getattr(agent, "context_engine", None)
        setter = getattr(engine, "set_compaction_callback", None)
        if callable(setter):
            try:
                setter(self._on_compaction)
                self._compaction_wired = True
                return
            except Exception as exc:
                logger.debug("[persistent-memory] set_compaction_callback failed: %s", exc)
        # Fallback: wire the experiment adapter directly if already created.
        getter = getattr(engine, "_get_experiment_adapter", None)
        if callable(getter):
            try:
                getter().on_compaction = self._on_compaction
                self._compaction_wired = True
            except Exception as exc:
                logger.debug("[persistent-memory] fallback compaction wiring failed: %s", exc)

    def _unwire_compaction_callback(self, agent: Any) -> None:
        if not getattr(self, "_compaction_wired", False):
            return
        self._compaction_wired = False
        engine = getattr(agent, "context_engine", None)
        setter = getattr(engine, "set_compaction_callback", None)
        if callable(setter):
            try:
                setter(None)
            except Exception as exc:
                logger.debug("[persistent-memory] compaction callback unwire failed: %s", exc)

    def _find_hook_system(self, agent: Any) -> Any:
        orchestrator = getattr(agent, "_chat_orchestrator", None)
        hook_system = getattr(orchestrator, "_hook_system", None) or getattr(agent, "_hook_system", None)
        if hook_system is None:
            from logicore.agent.builtin_hooks import register_builtin_hooks
            from logicore.runtime.hooks.system import HookSystem

            hook_system = HookSystem()
            register_builtin_hooks(hook_system)
            agent._hook_system = hook_system
            if orchestrator is not None:
                orchestrator._hook_system = hook_system
        return hook_system

    # ------------------------------------------------------------- delta capture

    async def _after_turn_hook(self, ctx: Any) -> HookResult:
        """<0.2ms-class in-memory append on the main thread; never does I/O."""
        try:
            self._capture_turn(ctx)
        except Exception as exc:  # failure isolation
            logger.debug("[persistent-memory] AFTER_TURN capture failed: %s", exc)
        return HookResult(action=HookAction.CONTINUE)

    def _capture_turn(self, ctx: Any) -> None:
        session_id = getattr(ctx, "session_id", None) or "default"
        messages = getattr(ctx, "messages", None) or []
        with self._buffer_lock:
            state = self._buffers.setdefault(
                session_id, {"cursor": 0, "messages": [], "salient": 0, "last_at": 0.0}
            )
            if len(messages) < state["cursor"]:
                state["cursor"] = 0
                state["messages"] = []
                state["salient"] = 0
            new_messages = messages[state["cursor"]:]
            state["cursor"] = len(messages)
            for msg in new_messages:
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role")
                if role not in ("user", "assistant"):
                    continue
                content = msg.get("content")
                if not isinstance(content, str) or not content.strip():
                    continue
                state["messages"].append({"role": role, "content": content[:4000]})
                if role == "user" and not is_trivial_text(content) and len(content.strip()) >= 10:
                    state["salient"] += 1
            state["last_at"] = time.time()
            should_flush = state["salient"] >= self.config.checkpoint_salient_turns
        if should_flush:
            self._flush_session(session_id, reason="checkpoint")

    def _flush_session(self, session_id: str, reason: str = "manual") -> bool:
        with self._buffer_lock:
            state = self._buffers.get(session_id)
            if not state or not state["messages"]:
                return False
            delta = state["messages"]
            state["messages"] = []
            state["salient"] = 0
        if not self._gate.is_salient(delta):
            return False  # dropped with 0 LLM calls; cursor already advanced
        self.enqueue_delta(delta, session_id=session_id)
        return True

    def _flush_all_buffers(self) -> None:
        with self._buffer_lock:
            session_ids = list(self._buffers.keys())
        for sid in session_ids:
            self._flush_session(sid, reason="detach")

    def _maybe_flush_idle(self) -> None:
        """Called from the worker thread on its idle tick (no extra timer thread)."""
        now = time.time()
        with self._buffer_lock:
            idle_sessions = [
                sid for sid, st in self._buffers.items()
                if st["messages"] and st["last_at"] and (now - st["last_at"]) >= self.config.idle_flush_seconds
            ]
        for sid in idle_sessions:
            self._flush_session(sid, reason="idle")

    def enqueue_delta(self, delta: List[Dict[str, Any]], session_id: str = "default") -> Optional[str]:
        """Enqueue one extraction job (crash-safe) if the gate passes. Returns job_id."""
        cleaned = [
            {"role": m.get("role"), "content": m.get("content")[:4000] if isinstance(m.get("content"), str) else str(m.get("content") or "")}
            for m in (delta or [])
            if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        ]
        if not cleaned or not self._gate.is_salient(cleaned):
            return None
        self.ensure_started(getattr(self._agent, "workspace_root", None))
        assert self._worker is not None
        if not self._worker.is_running:
            self._worker.start()
        job = self._worker.enqueue({
            "kind": "extract", "session_id": session_id, "delta": cleaned,
        })
        return str(job.get("job_id"))

    def _on_touch(self, root_name: str, path: Any) -> None:
        if self._worker is not None and self._worker.is_running:
            self._worker.enqueue({"kind": "touch", "root": root_name, "path": str(path)})
        elif self._store is not None:
            from pathlib import Path

            self._store.touch_last_accessed(Path(path), root_name=root_name)

    # ------------------------------------------------------------- public API

    def flush(self, drain: bool = True, timeout: Optional[float] = None) -> bool:
        """Flush buffered deltas and (bounded) wait for the daemon to drain."""
        self._flush_all_buffers()
        if self._worker is None or not self._worker.is_running:
            return True
        return self._worker.wait_drained(
            timeout=self.config.drain_timeout if timeout is None else timeout
        ) if drain else True

    def reset_session(self, session_id: Optional[str] = None) -> None:
        with self._buffer_lock:
            if session_id is None:
                self._buffers.clear()
            else:
                self._buffers.pop(session_id, None)

    def read_memory(self, memory_id: Optional[str] = None, query: Optional[str] = None, **kwargs: Any) -> Dict[str, Any]:
        if self._store is None:
            self.ensure_started(getattr(self._agent, "workspace_root", None))
        assert self._reader is not None
        return self._reader.read(memory_id=memory_id, query=query, **kwargs)

    def save_memory(self, title: str, body: str, domain: str = "knowledge", kind: str = "fact",
                    importance: float = 0.7, pinned: bool = False, **kwargs: Any) -> Dict[str, Any]:
        from logicore.memory.grounding import is_grounded
        from logicore.memory.types import (
            LEGACY_TYPE_MAPPING, MemoryDomain, MemoryKind, MemoryMetadata, MemoryStability, MemoryType,
        )

        if not is_grounded(body):
            raise ValueError("save_memory body has no substantive grounded content")
        self.ensure_started(getattr(self._agent, "workspace_root", None))
        assert self._store is not None
        dom = MemoryDomain(domain)
        root_name = self.config.write_root_for_domain(domain)
        try:
            legacy_type = next(t for t, (d, _k) in LEGACY_TYPE_MAPPING.items() if d == dom)
        except StopIteration:
            legacy_type = MemoryType.PROJECT
        metadata = MemoryMetadata(
            name=title,
            description=kwargs.get("index_summary") or title,
            type=legacy_type,
            domain=dom,
            kind=MemoryKind(kind),
            importance=float(importance),
            stability=MemoryStability(kwargs.get("stability", "evolving")),
            tags=list(kwargs.get("tags") or []),
            pinned=bool(pinned),
            index_summary=kwargs.get("index_summary") or title,
        )
        with self._store.locked(root_name):
            path = self._store.write_entry(root_name, metadata, body, slug=title)
            self._store.rebuild_index(root_name)
        if self._worker is not None and self._worker.is_running:
            self._worker.enqueue({"kind": "rollup_check", "roots": [root_name]})
        return {"memory_id": metadata.memory_id, "scope": root_name, "path": str(path)}

    # ------------------------------------------------------------- observability

    def health(self) -> Dict[str, Any]:
        base: Dict[str, Any] = {
            "enabled": self.config.enabled,
            "attached": self._attached,
            "running": False,
            "queue_depth": 0,
            "circuit_open": False,
            "total_extractions": 0,
            "total_rollups": 0,
            "failed_jobs": 0,
            "last_error": None,
            "active_index_lines": 0,
            "pending_jobs": 0,
        }
        if self._store is not None:
            try:
                base["active_index_lines"] = self._store.count_active_lines(self.config.read_root_names())
                base["pending_jobs"] = len(self._store.list_jobs())
            except Exception as exc:
                logger.debug("[persistent-memory] health store stats failed: %s", exc)
        if self._worker is not None:
            base.update(self._worker.health())
        return base

    def stats(self) -> Dict[str, Any]:
        result = self.health()
        result.update({
            "scope": self.config.scope,
            "roots": {k: str(v) for k, v in (self._store.roots.items() if self._store else [])},
            "buffered_sessions": len(self._buffers),
            "buffered_messages": sum(len(s["messages"]) for s in self._buffers.values()),
        })
        if self._store is not None:
            result["entries"] = {
                root: len(self._store.list_entry_paths(root)) for root in self._store.roots
            }
        return result
