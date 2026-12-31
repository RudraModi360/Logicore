"""Logicore adapter for the imported experiment context subsystem.

Bridges the (synchronous, stateful) experiment ``ContextManager`` into
Logicore's async ``ContextEngineAdapter`` contract
(``prepare_messages`` / ``inject_hint`` / ``remove_hint`` /
``distill_tool_result`` / ``token_estimator``) without changing the
agent loop, tool executor, or providers.

Ownership model: ``session.messages`` stays canonical in Logicore. Each
per-session experiment manager holds a diverged, compacted copy that is
incrementally synced from ``session.messages``; compaction shrinks only
the manager's view, never the Logicore session. See
``experiment/DEVIATIONS.md`` and backlog B1/B3/B4 for the known-lossy
parts (vision parts, synthesized tool ``_meta``, file persistence).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
from typing import Any, Dict, List, Optional

logger = logging.getLogger("logicore.runtime.context.experiment_adapter")

from logicore.runtime.context.experiment.config import Config as _ExperimentConfig
from logicore.runtime.context.experiment.context.manager import ContextManager as _ExperimentManager
from logicore.runtime.context.experiment.context.token_counter import TokenCounter as _ExperimentTokenCounter
from logicore.runtime.context.experiment.llm.errors import LLMError as _ExperimentLLMError
from logicore.runtime.context.experiment.llm.reply import LLMReply as _ExperimentLLMReply
from logicore.runtime.context.experiment.state.file_tracker import FileTracker as _ExperimentFileTracker
from logicore.runtime.context.experiment.state.working_state import WorkingState as _ExperimentWorkingState
from logicore.runtime.context.experiment.storage.session_store import SessionStore as _ExperimentSessionStore
from logicore.runtime.context.experiment.tools.result import ToolResult as _ExperimentToolResult
from logicore.runtime.context.experiment.utilities.files import file_version as _exp_file_version
from logicore.runtime.context.experiment.utilities.files import path_key as _exp_path_key

_HARNESS_NOTES_MARKER = "== TEXT-ONLY HARNESS NOTES =="
_HARNESS_NOTES = (
    "\n\n== TEXT-ONLY HARNESS NOTES ==\n"
    "- You are a text-only agent: you cannot view images or screenshots. "
    "Verify visual output with text evidence ONCE (file exists, dimensions, exit code), then stop.\n"
    "- Do not re-read unchanged files. If nothing edited a file since you last read or verified it, "
    "rely on that result instead of reading it again.\n"
    "- Verification budget: after a change, run ONE targeted check. If it passes, finish and report. "
    "Re-checking the same thing with different commands (ls/wc/sed/cat variants) is looping, not verifying.\n"
    "- Cleared outputs are stubbed with their full copy at an absolute spill file path. "
    "To recover details, read that spill file — do not re-run the original command.\n"
)


def _content_to_text(content: Any) -> str:
    """Best-effort text rendering for the text-only experiment strategies."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                if part.get("type") in ("text", "input_text") or "text" in part:
                    parts.append(str(part.get("text") or part.get("content") or ""))
                elif part.get("type") == "image_url":
                    parts.append("[image]")
                else:
                    parts.append(str(part.get("text") or ""))
        return "\n".join(p for p in parts if p)
    return str(content)


def _normalize_calls(raw: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for call in raw or []:
        if isinstance(call, dict):
            fn = call.get("function") or {}
            if not isinstance(fn, dict):
                fn = {}
            name = fn.get("name") or call.get("name") or ""
            args = fn.get("arguments", call.get("arguments", call.get("args", {})))
            call_type = fn.get("type") or call.get("type")
            call_id = call.get("id") or fn.get("id")
        elif hasattr(call, "function"):
            fn_obj = getattr(call, "function", None)
            name = getattr(fn_obj, "name", "") if fn_obj is not None else ""
            args = getattr(fn_obj, "arguments", {}) if fn_obj is not None else {}
            call_type = "function"
            call_id = getattr(call, "id", None)
        else:
            continue
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except (ValueError, TypeError):
                args = {"__invalid_json__": args[:300]}
        if not isinstance(args, dict):
            args = {}
        normalized: Dict[str, Any] = {"function": {"name": name, "arguments": args}}
        if call_type:
            normalized["type"] = "function"
        if call_id:
            normalized["id"] = call_id
        out.append(normalized)
    return out


class _GatewaySummarizerLLM:
    """Sync LLM facade over Logicore's async gateway, for the experiment summarizer."""

    supports_streaming = False

    def __init__(self, adapter: "ExperimentContextAdapter", session_id: Optional[str] = None) -> None:
        self._adapter = adapter
        self._session_id = session_id

    @property
    def supports_vision(self) -> bool:
        return bool(self._adapter.agent_vision_enabled(session_id=self._session_id))

    def chat(self, messages, tools=None, temperature=None, num_predict=None, reasoning=None, **_kw):
        adapter = self._adapter
        loop = adapter._loop
        gateway = getattr(adapter.agent, "gateway", None) if adapter.agent is not None else None
        if loop is None or gateway is None:
            raise _ExperimentLLMError("experiment summarizer: no gateway/loop bound")
        capture: Optional[Dict[str, Any]] = None
        if adapter._capture_ctx is not None:
            capture = {
                "kind": "summarizer_call",
                "request": {
                    "messages": messages,
                    "num_predict": num_predict,
                    "temperature": temperature,
                    "reasoning": reasoning,
                },
            }
        import inspect as _inspect
        chat_kw: Dict[str, Any] = {"tools": None, "max_tokens": num_predict}
        try:
            sig = _inspect.signature(gateway.chat)
            params = sig.parameters
            accepts_var = any(p.kind == _inspect.Parameter.VAR_KEYWORD for p in params.values())
            if (accepts_var or "temperature" in params) and temperature is not None:
                chat_kw["temperature"] = temperature
            if (accepts_var or "reasoning_effort" in params) and reasoning is not None:
                chat_kw["reasoning_effort"] = reasoning
        except (TypeError, ValueError):
            logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 154, exc_info=True)
        coro = gateway.chat(messages, **chat_kw)
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            resp = future.result(timeout=adapter._summarizer_timeout)
        except Exception as exc:  # noqa: BLE001 - summarizer must degrade, not crash
            if capture is not None:
                capture["error"] = str(exc)
                adapter._write_capture(capture)
            raise _ExperimentLLMError(f"experiment summarizer gateway call failed: {exc}") from exc
        if capture is not None:
            capture["response"] = {
                "content": getattr(resp, "content", None),
                "tool_calls": getattr(resp, "tool_calls", None),
                "usage": getattr(resp, "usage", None),
                "finish_reason": getattr(resp, "finish_reason", None),
            }
            adapter._write_capture(capture)
        usage = getattr(resp, "usage", None) or {}
        if not isinstance(usage, dict):
            usage = {}
        calls = _normalize_calls(getattr(resp, "tool_calls", None) or [])
        message: Dict[str, Any] = {"role": "assistant", "content": getattr(resp, "content", "") or ""}
        if calls:
            message["tool_calls"] = calls
        return _ExperimentLLMReply(
            message=message,
            prompt_tokens=usage.get("prompt_tokens") or usage.get("input_tokens"),
            output_tokens=usage.get("completion_tokens") or usage.get("output_tokens"),
            finish_reason=getattr(resp, "finish_reason", None) or ("tool_calls" if calls else "stop"),
        )

    def chat_stream(self, messages, tools=None, on_token=None, **kw):
        return self.chat(messages, tools=tools, **kw)


class _TokenEstimatorShim:
    """``count_messages_tokens``/``count_tokens`` surface used by PromptAssembler/compressor."""

    def __init__(self, adapter: "ExperimentContextAdapter") -> None:
        self._adapter = adapter
        self._impl = None

    def _estimator(self):
        if self._impl is None:
            from logicore.runtime.context.token_estimator import TokenEstimator

            self._impl = TokenEstimator()
        return self._impl

    def count_messages_tokens(self, messages) -> int:
        return int(self._estimator().count_messages_tokens(messages or []))

    def count_tokens(self, text) -> int:
        return int(self._estimator().count_tokens(text))


class _SessionCtx:
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        self.lock = threading.Lock()
        self.manager = None
        self.cfg = None
        self.synced_count = 0
        self.synced_keys: List[Any] = []
        self.pending_hints: List[str] = []
        self.base_prompt: Optional[str] = None
        self.new_user_seen = False
        self.debug_seq = 0
        self.summarizer_seq = 0
        self.pending_ephemeral_view: List[Dict[str, Any]] = []
        self.step_in_turn = 0
        self.base_ratios = None


class ExperimentContextAdapter:
    """Default-path context engine backed by the imported experiment subsystem."""

    def __init__(self, agent=None, legacy_engine=None, policy=None, mode: str = "experiment") -> None:
        self.agent = agent
        self._legacy = legacy_engine
        self.policy = policy
        self.mode = mode or "experiment"
        self.token_estimator = _TokenEstimatorShim(self)
        self._sessions: Dict[str, _SessionCtx] = {}
        self._sessions_lock = threading.Lock()
        self._list_to_session: Dict[int, Any] = {}
        self._pending_list_hints: Dict[int, Any] = {}
        self._tool_schemas: List[Dict[str, Any]] = []
        self._tool_schemas_fp: Optional[str] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._summarizer_timeout = 180.0
        self._warned_fallback = False
        self._capture_local = threading.local()
        # Optional compaction callback: callable(session_id) fired (non-blocking,
        # from the prepare thread) whenever a session's context is compacted.
        # Wired by PersistentMemory to flush its buffered delta to the daemon.
        self.on_compaction: Optional[Any] = None

    def _notify_compaction(self, session_id: str) -> None:
        cb = self.on_compaction
        if cb is None:
            return
        try:
            cb(str(session_id))
        except Exception:
            logger.debug("[experiment_context] on_compaction callback failed", exc_info=True)

    @property
    def _capture_ctx(self):
        return getattr(self._capture_local, "context", None)

    @_capture_ctx.setter
    def _capture_ctx(self, value):
        self._capture_local.context = value

    def delete_session(self, session_id: str) -> None:
        with self._sessions_lock:
            self._sessions.pop(session_id, None)
            for key, (sid, messages) in list(self._list_to_session.items()):
                if sid == session_id:
                    self._list_to_session.pop(key, None)
                    self._pending_list_hints.pop(key, None)

    def bind_session_messages(self, session_id: str, messages) -> None:
        """Associate hints with a session even before its first prepare."""
        with self._sessions_lock:
            self._list_to_session[id(messages)] = (session_id, messages)

    # ------------------------------------------------------------------ tools
    def set_tool_schemas(self, schemas: Optional[List[Dict[str, Any]]]) -> None:
        schemas = list(schemas or [])
        try:
            fp = hashlib.sha1(json.dumps(schemas, sort_keys=True, default=str).encode()).hexdigest()
        except Exception:
            fp = None
        self._tool_schemas = schemas
        if fp == self._tool_schemas_fp:
            return
        self._tool_schemas_fp = fp
        with self._sessions_lock:
            ctxs = list(self._sessions.values())
        for sctx in ctxs:
            if sctx.manager is not None:
                counter = sctx.manager.counter
                tools_tokens = int(counter.text(json.dumps(schemas, ensure_ascii=False)) * 1.1)
                sctx.manager.tools_tokens = tools_tokens
                try:
                    sctx.manager.budget.tools_tokens = tools_tokens
                except Exception:
                    logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 304, exc_info=True)

    def distill_tool_result(self, tool_name, result, reused, session_id="default"):
        legacy = getattr(self, "_legacy", None)
        if legacy is not None and hasattr(legacy, "distill_tool_result"):
            return legacy.distill_tool_result(tool_name, result, reused, session_id=session_id)
        return str(result)

    # ------------------------------------------------------------------ hints
    def _session_id_for_list(self, messages) -> Optional[str]:
        with self._sessions_lock:
            entry = self._list_to_session.get(id(messages))
        return entry[0] if entry and entry[1] is messages else None

    def _hint_text(self, message) -> str:
        if isinstance(message, str):
            return message
        if isinstance(message, dict):
            content = message.get("content")
            return content if isinstance(content, str) else _content_to_text(content)
        return str(message)

    def inject_hint(self, messages, message):
        text = self._hint_text(message)
        if not text:
            return messages
        with self._sessions_lock:
            entry = self._list_to_session.get(id(messages))
            sid = entry[0] if entry and entry[1] is messages else None
            sctx = self._sessions.get(sid) if sid is not None else None
            is_bound = sid is not None and entry is not None and entry[1] is messages
        if sid is not None and sctx is not None:
            if text not in sctx.pending_hints:
                sctx.pending_hints.append(text)
            return messages
        with self._sessions_lock:
            entry = self._pending_list_hints.setdefault(id(messages), (messages, []))
        entry[1].append(text)
        return messages

    def remove_hint(self, messages, hint):
        text = self._hint_text(hint)
        targets = []
        with self._sessions_lock:
            entry = self._list_to_session.get(id(messages))
            sid = entry[0] if entry and entry[1] is messages else None
            sctx = self._sessions.get(sid) if sid is not None else None
            bound_entry = None
            if entry is not None and entry[1] is messages:
                bound_entry = entry
            pending_entry = None
            if id(messages) in self._pending_list_hints:
                candidate = self._pending_list_hints[id(messages)]
                if candidate[0] is messages:
                    pending_entry = candidate
        if bound_entry is not None and sctx is not None:
            targets.append(sctx.pending_hints)
        if pending_entry is not None:
            targets.append(pending_entry[1])
        for lst in targets:
            if text in lst:
                lst.remove(text)
        return messages

    # ------------------------------------------------------------------ transcripts/debug
    def _save_transcripts_enabled(self) -> bool:
        """Resolve the transcript flag: env wins when set, else Agent attr, else False."""
        env = os.environ.get("LOGICORE_SAVE_TRANSCRIPTS", "").strip().lower()
        if env:
            return env in ("1", "true", "yes", "on")
        flag = getattr(self.agent, "save_transcripts", None) if self.agent is not None else None
        return flag if isinstance(flag, bool) else False

    @staticmethod
    def _debug_dir(sctx: _SessionCtx) -> str:
        debug_dir = os.path.join(sctx.manager.store.dir, "debug")
        os.makedirs(debug_dir, exist_ok=True)
        return debug_dir

    def _write_capture(self, capture: Dict[str, Any]) -> None:
        sctx = self._capture_ctx
        if sctx is None or sctx.manager is None:
            return
        sctx.summarizer_seq += 1
        path = os.path.join(
            self._debug_dir(sctx), f"summarizer_{sctx.summarizer_seq:04d}.json"
        )
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"session_id": sctx.session_id, **capture}, fh, default=str, indent=1)
        except Exception:
            logger.debug("[experiment_context] summarizer capture write failed", exc_info=True)

    def _write_prepare_dump(self, sctx: _SessionCtx, view: List[Dict[str, Any]], ephemeral) -> None:
        sctx.debug_seq += 1
        manager = sctx.manager
        try:
            dump = {
                "kind": "prepare",
                "seq": sctx.debug_seq,
                "session_id": sctx.session_id,
                "synced_count": sctx.synced_count,
                "manager_history_len": len(manager.history),
                "tools_tokens": manager.tools_tokens,
                "limits": {
                    "prompt_limit": manager.limits().prompt_limit,
                    "trigger": manager.limits().trigger,
                    "clear_target": manager.limits().clear_target,
                    "keep": manager.limits().keep,
                },
                "pending_hints": list(sctx.pending_hints),
                "messages": view,
                "manager_history": [manager.public(m) for m in manager.history],
                "state": manager.state.to_dict(),
                "files": manager.files.to_dict(),
                "counter_scale": getattr(manager.counter, "scale", None),
            }
        except Exception:
            logger.debug("[experiment_context] prepare dump build failed", exc_info=True)
            return
        path = os.path.join(self._debug_dir(sctx), f"prepare_{sctx.debug_seq:04d}.json")
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(dump, fh, default=str, indent=1)
        except Exception:
            logger.debug("[experiment_context] prepare dump write failed", exc_info=True)

    # ------------------------------------------------------------------ config/session construction
    def _window_tokens(self) -> int:
        agent = self.agent
        profile = getattr(agent, "model_profile", None) if agent is not None else None
        window = getattr(profile, "context_length", None)
        if window:
            try:
                return max(4096, int(window))
            except (TypeError, ValueError):
                logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 440, exc_info=True)
        policy = self.policy
        window = getattr(policy, "default_window", None) if policy is not None else None
        return max(4096, int(window or 128000))

    def _workspace_root(self) -> str:
        workspace = getattr(self.agent, "workspace_root", None) if self.agent is not None else None
        return str(workspace or os.getcwd())

    def _home_dir(self) -> str:
        # Transcripts/debug live in the workspace (visible next to the code
        # being debugged), not the global storage root:
        #   <workspace>/context_experiment/sessions/<session_id>/...
        return os.path.join(self._workspace_root(), "context_experiment")

    def sync_policy(self, policy: Any) -> None:
        """Apply updated context policy live to all active session managers."""
        self.policy = policy
        with self._sessions_lock:
            ctxs = list(self._sessions.values())
        for sctx in ctxs:
            cfg = sctx.cfg
            manager = sctx.manager
            if cfg is None or manager is None or policy is None:
                continue
            try:
                cfg.safety_margin = float(policy.measure.safety_margin)
                cfg.trigger_ratio = float(policy.limits.trigger_ratio)
                cfg.clear_target_ratio = float(policy.limits.clear_target_ratio)
                cfg.keep_ratio = float(policy.limits.keep_ratio)
                if getattr(policy.compact, "summary_max_chars", None):
                    cfg.max_summary_chars = int(policy.compact.summary_max_chars)
                if getattr(policy.clear, "min_chars", None):
                    cfg.clear_min_chars = int(policy.clear.min_chars)
                if getattr(policy.clear, "arg_shrink_threshold_chars", None):
                    cfg.clear_arg_chars = int(policy.clear.arg_shrink_threshold_chars)
                    manager.clear_strategy.arg_limit = cfg.clear_arg_chars
                sctx.base_ratios = (cfg.trigger_ratio, cfg.clear_target_ratio, cfg.keep_ratio)
                self._calibrate_budget(sctx, sctx.base_prompt)
            except Exception:
                logger.debug("[experiment_context] live policy sync skipped", exc_info=True)

    def memory_snapshot(self, session_id: str = "default") -> Dict[str, Any]:
        """Return text/visual/temporal memory separation snapshot for a session."""
        sctx = self._sessions.get(str(session_id))
        if sctx is None or sctx.manager is None:
            return {}
        return sctx.manager.memory_snapshot()

    def _build_cfg(self):
        agent = self.agent
        cfg = _ExperimentConfig(
            model=str(getattr(agent, "model_name", "") or "default"),
            provider="logicore",
            num_ctx=self._window_tokens(),
            home=self._home_dir(),
            verbose=False,
            show_tools=False,
            show_context=False,
            request_timeout=self._summarizer_timeout,
            temperature=0.2,
        )
        policy = self.policy
        if policy is not None:
            try:
                cfg.safety_margin = float(policy.measure.safety_margin)
                cfg.trigger_ratio = float(policy.limits.trigger_ratio)
                cfg.clear_target_ratio = float(policy.limits.clear_target_ratio)
                cfg.keep_ratio = float(policy.limits.keep_ratio)
                if getattr(policy.compact, "summary_max_chars", None):
                    cfg.max_summary_chars = int(policy.compact.summary_max_chars)
                if getattr(policy.clear, "min_chars", None):
                    cfg.clear_min_chars = int(policy.clear.min_chars)
                if getattr(policy.clear, "arg_shrink_threshold_chars", None):
                    cfg.clear_arg_chars = int(policy.clear.arg_shrink_threshold_chars)
            except Exception:
                logger.debug("[experiment_context] policy mapping skipped", exc_info=True)
        try:
            cfg.workspace_root = self._workspace_root()  # deviation #4 hook
        except Exception:
            logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 520, exc_info=True)
        try:
            cfg.save_transcripts = self._save_transcripts_enabled()  # deviation #6
        except Exception:
            logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 524, exc_info=True)
        try:
            cfg.vision = str(getattr(agent, "vision_mode", None) or os.environ.get("AGENT_VISION", "auto") or "auto").strip().lower()
            cfg.vision_model = str(getattr(agent, "vision_model", "") or "").strip()
        except Exception:
            logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 529, exc_info=True)
        return cfg

    def _get_session(self, session_id: str, system_text: Optional[str]) -> _SessionCtx:
        with self._sessions_lock:
            existing = self._sessions.get(session_id)
            if existing is not None and existing.manager is not None:
                return existing
            sctx = _SessionCtx(session_id)
            cfg = self._build_cfg()
            sctx.cfg = cfg
            counter = _ExperimentTokenCounter()
            store = _ExperimentSessionStore(cfg)
            safe_sid = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(session_id or "default"))[:80] or "default"
            store.sid = safe_sid
            store.dir = os.path.join(store.root, safe_sid)
            # No makedirs here: session/spill directories are created
            # lazily by the writers that need them (_save_full, web spill,
            # SessionStore append_*), so a transcripts-off prepare leaves
            # no empty spill/ (or sessions/) tree behind.
            try:
                store.transcript_count()
            except Exception:
                logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 552, exc_info=True)
            if not self._save_transcripts_enabled():
                # Default (deviation #6): keep sequence numbers advancing in
                # memory (manager.add relies on them) but write nothing.
                # Spill files are still written on demand (their writers
                # create spill/ when actually spilling) — clear/emergency
                # stubs reference them mid-session.
                def _append_transcript_counter_only(record, _store=store):
                    _store._transcript_seq += 1
                    return _store._transcript_seq

                store.append_transcript = _append_transcript_counter_only  # type: ignore[method-assign]
                store.append_episodic = lambda entries: None  # type: ignore[method-assign]
                if hasattr(store, "append_context_event"):
                    store.append_context_event = lambda record: None  # type: ignore[method-assign]
            files = _ExperimentFileTracker()
            state = _ExperimentWorkingState(cfg)
            manager = _ExperimentManager(
                cfg, counter, _GatewaySummarizerLLM(self, session_id=session_id), files, state, store,
                self._tool_schemas,
                on_compact=lambda _changed, _sid=str(session_id): self._notify_compaction(_sid),
            )
            if system_text:
                manager.view.base_prompt = system_text
                sctx.base_prompt = system_text
            sctx.manager = manager
            self._calibrate_budget(sctx, system_text)
            self._sessions[session_id] = sctx
            return sctx

    def _calibrate_budget(self, sctx: _SessionCtx, system_text: Optional[str]) -> None:
        """Make budget ratios overhead-aware (black-hole run, 2026-12-13).

        Logicore's fixed overhead (system prompt with embedded tool docs
        ~45k chars + tool schemas ~10k tokens) can exceed the experiment
        trigger before any conversation: ratios are then re-expressed
        against the *working room* (prompt_limit - system_tokens) so
        trigger/clear/keep still mean "75%/62%/35% of the room you
        actually control". If even the room doesn't fit, the effective
        window is raised (with a loud warning) so overhead + 6k room fits.
        No-ops to the original ratios when overhead is experiment-sized.
        """
        manager = sctx.manager
        cfg = sctx.cfg
        if manager is None or cfg is None:
            return
        try:
            if sctx.base_ratios is None:
                sctx.base_ratios = (cfg.trigger_ratio, cfg.clear_target_ratio, cfg.keep_ratio)
            sys_tokens = manager.counter.text(system_text or manager.view.base_prompt or "")

            def _prompt_limit() -> int:
                usable = int((cfg.num_ctx - int(cfg.num_predict or 0)) * float(cfg.safety_margin or 0.92))
                return max(2000, usable - manager.tools_tokens)

            room_needed = 6000
            prompt_limit = _prompt_limit()
            if prompt_limit < sys_tokens + room_needed:
                needed = int(
                    ((sys_tokens + room_needed + manager.tools_tokens)
                     / max(float(cfg.safety_margin or 0.92), 0.1))
                    + int(cfg.num_predict or 8192)
                )
                logger.warning(
                    "[experiment_context] configured window %s too small for fixed "
                    "overhead ~%s tokens; effective num_ctx raised to %s",
                    cfg.num_ctx, sys_tokens + manager.tools_tokens, needed,
                )
                cfg.apply_context_scale(needed)
                manager.clear_strategy.arg_limit = cfg.clear_arg_chars
                prompt_limit = _prompt_limit()
            room = max(1000, prompt_limit - sys_tokens)
            trigger_frac, clear_frac, keep_frac = sctx.base_ratios
            cfg.trigger_ratio = (sys_tokens + float(trigger_frac) * room) / prompt_limit
            cfg.clear_target_ratio = (sys_tokens + float(clear_frac) * room) / prompt_limit
            cfg.keep_ratio = (sys_tokens + float(keep_frac) * room) / prompt_limit
        except Exception:
            logger.debug("[experiment_context] budget calibration skipped", exc_info=True)

    # ------------------------------------------------------------------ sync Logicore session -> manager
    def agent_vision_enabled(self, session_id: Optional[str] = None) -> bool:
        """True when vision should be attempted (honoring vision mode, vision_model, and rejection latch)."""
        agent = self.agent
        if agent is None:
            return False
        if session_id is None:
            active = getattr(agent, "_active_session_id", None)
            if active is not None:
                session_id = active.get()
        sid = session_id if session_id is not None else None
        mode = str(getattr(agent, "vision_mode", None) or os.environ.get("AGENT_VISION", "auto") or "auto").strip().lower()
        if mode == "off":
            return False
        orch = None
        if sid is not None:
            orch = getattr(agent, "_session_orchestrators", {}).get(sid) or getattr(agent, "_chat_orchestrator", None)
        else:
            orch = getattr(agent, "_chat_orchestrator", None)
        if orch is not None and getattr(orch, "_vision_rejected", False):
            return False
        if mode == "on":
            return True
        if str(getattr(agent, "vision_model", "") or "").strip():
            return True
        provider = getattr(agent, "provider", None)
        if provider is None:
            return False
        try:
            from logicore.providers.base import ProviderCapability
            return bool(provider.supports(ProviderCapability.VISION))
        except Exception:
            return False

    def get_session_context(self, session_id: str = "default") -> Dict[str, Any]:
        """Return live ContextManager handles for binding request-scoped ToolContext."""
        sctx = self._sessions.get(str(session_id))
        if sctx is None or sctx.manager is None:
            return {}
        return {
            "session_store": sctx.manager.store,
            "file_tracker": sctx.manager.files,
            "working_state": sctx.manager.state,
            "visual_memory": getattr(sctx.manager.state, "visual", None),
            "history": sctx.manager.history,
            "cfg": sctx.cfg,
            "step": int(getattr(sctx.manager.state, "step", 0) or 0),
            "turn_start_seq": getattr(sctx.manager, "active_turn_start_seq", None),
        }

    def force_compact(self, session_id: str = "default") -> bool:
        """Trigger reactive clear + compact via the session's ContextManager (413/overflow)."""
        sctx = self._sessions.get(str(session_id))
        if sctx is None or sctx.manager is None:
            return False
        manager = sctx.manager
        with sctx.lock:
            try:
                lim = manager.limits()
                before = manager.view_tokens()
                manager.repair("reactive_overflow")
                manager.clear_old_outputs(lim.clear_target, manager.cfg.keep_recent_units)
                manager.compact(lim.keep)
                if manager.view_tokens() >= before and hasattr(manager, "emergency"):
                    manager.emergency(lim)
                return manager.view_tokens() < before
            except Exception:
                logger.debug("[experiment_context] force_compact failed", exc_info=True)
                return False

    def record_usage(self, session_id: str, view_messages: List[Dict[str, Any]], actual_prompt_tokens: int) -> None:
        """Feed real provider prompt_tokens into TokenCounter delta-pair image_scale calibration."""
        if not actual_prompt_tokens or actual_prompt_tokens <= 0:
            return
        sctx = self._sessions.get(str(session_id))
        if sctx is None or sctx.manager is None:
            return
        counter = sctx.manager.counter
        try:
            text_est = 0
            raw_img_est = 0
            for m in view_messages or []:
                t_e, i_e = counter.message_breakdown(m)
                text_est += t_e
                raw_img_est += i_e
            counter.calibrate_view(text_est, raw_img_est, int(actual_prompt_tokens))
            sctx.manager.actual_prompt_tokens = int(actual_prompt_tokens)
        except Exception:
            logger.debug("[experiment_context] usage calibration skipped", exc_info=True)

    def note_vision_event(self, session_id: str, action: str, **details: Any) -> None:
        """Record a vision fallback/routing event in the session's context trace."""
        sctx = self._sessions.get(str(session_id))
        if sctx is None or sctx.manager is None:
            return
        try:
            sctx.manager.note("vision", action, **details)
        except Exception:
            logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 729, exc_info=True)

    @staticmethod
    def _extract_user_images(parts: List[Dict[str, Any]], manager: Any, step: int) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Persist user-attached local/data-URL images as SessionStore attachments.

        Returns ``(image_descriptors, passthrough_non_image_or_remote_parts)``.
        """
        import base64 as _b64
        from logicore.utilities.images import make_descriptor, process_image_bytes

        store = manager.store
        cfg = manager.cfg
        visual = getattr(manager.state, "visual", None)
        descs: List[Dict[str, Any]] = []
        passthrough: List[Dict[str, Any]] = []

        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("type") not in ("image_url", "image") and "image_url" not in part:
                continue
            raw_bytes: Optional[bytes] = None
            source_name = str(part.get("_image_name") or "").strip()
            detail = str(part.get("_image_detail") or getattr(cfg, "image_detail", "auto") or "auto").strip().lower()
            pre_desc = part.get("_image_desc") if isinstance(part.get("_image_desc"), dict) else None
            url_val = None
            if part.get("type") == "image" and part.get("data"):
                b64_or_url = part.get("data")
                if isinstance(b64_or_url, str) and b64_or_url.startswith("data:"):
                    url_val = b64_or_url
                else:
                    try:
                        raw_bytes = _b64.b64decode(b64_or_url)
                    except Exception:
                        raw_bytes = None
            else:
                img_obj = part.get("image_url")
                url_val = img_obj.get("url") if isinstance(img_obj, dict) else img_obj

            if raw_bytes is None and isinstance(url_val, str):
                if url_val.startswith("data:"):
                    m_data = re.match(r"data:([^;]+);base64,(.+)", url_val, re.DOTALL)
                    if m_data:
                        try:
                            raw_bytes = _b64.b64decode(m_data.group(2).strip())
                        except Exception:
                            raw_bytes = None
                elif url_val.startswith(("http://", "https://")):
                    passthrough.append(part)
                    continue
                elif os.path.isfile(url_val):
                    try:
                        with open(url_val, "rb") as fh:
                            raw_bytes = fh.read()
                        source_name = source_name or os.path.basename(url_val)
                    except OSError:
                        raw_bytes = None

            if not raw_bytes:
                passthrough.append(part)
                continue

            if pre_desc and pre_desc.get("sha") and pre_desc.get("mime") and pre_desc.get("width"):
                from logicore.utilities.images import EXT_BY_MIME

                ext = EXT_BY_MIME.get(str(pre_desc.get("mime")), ".png")
                rel = store.save_attachment(raw_bytes, ext)
                desc = dict(pre_desc)
                desc["path"] = rel
                desc["bytes"] = len(raw_bytes)
                if source_name:
                    desc["source_name"] = source_name
            else:
                try:
                    processed = process_image_bytes(
                        raw_bytes,
                        detail=detail,
                        edge_auto=int(getattr(cfg, "max_image_edge_auto", 1568) or 1568),
                        edge_high=int(getattr(cfg, "max_image_edge_high", 3072) or 3072),
                        jpeg_quality=int(getattr(cfg, "image_jpeg_quality", 82) or 82),
                    )
                    rel = store.save_attachment(processed.data, processed.ext)
                    desc = make_descriptor(
                        processed,
                        rel_path=rel,
                        source_name=source_name or os.path.basename(rel),
                        detail=detail,
                    )
                except Exception:
                    passthrough.append(part)
                    continue

            descs.append(desc)
            if visual is not None:
                visual.record_frame(
                    source="user_attachment",
                    step=step,
                    path=desc["path"],
                    sha=desc.get("sha", ""),
                    width=int(desc.get("width") or 0),
                    height=int(desc.get("height") or 0),
                    note=str(desc.get("source_name") or desc["path"]),
                )
        return descs, passthrough

    def _msg_key(self, m: Dict[str, Any]):
        content = m.get("content")
        if isinstance(content, str):
            raw_sig = content
        else:
            raw_sig = json.dumps(content, sort_keys=True, default=str)
        # Full content hash avoids prefix collisions on distinct base64 images / video frames.
        content_sig = hashlib.sha1(raw_sig.encode("utf-8", "replace")).hexdigest()[:16]
        return (
            str(m.get("role") or "user"),
            len(raw_sig),
            content_sig,
            str(m.get("name") or m.get("tool_name") or ""),
            str(m.get("tool_call_id") or ""),
            len(m.get("tool_calls") or []),
        )

    def _sync(self, sctx: _SessionCtx, messages: List[Dict[str, Any]]) -> None:
        manager = sctx.manager
        nonsys: List[Dict[str, Any]] = []
        system_text: Optional[str] = None
        for m in messages or []:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            if role == "system":
                if system_text is None:
                    system_text = _content_to_text(m.get("content")) or None
                continue
            if role is None and m.get("content") is None:
                continue
            nonsys.append(m)

        if system_text and system_text != sctx.base_prompt:
            sctx.base_prompt = system_text
            manager.view.base_prompt = system_text
            manager.view._workspace_snapshot_cache = None
            self._calibrate_budget(sctx, system_text)

        keys = [self._msg_key(m) for m in nonsys]
        prefix_ok = (
            len(nonsys) >= sctx.synced_count
            and keys[: sctx.synced_count] == sctx.synced_keys[: sctx.synced_count]
        )
        if not prefix_ok:
            manager.reset_all()
            sctx.synced_count = 0
            sctx.synced_keys = []

        # Args lookup for tool messages: call id -> (name, args)
        call_lookup: Dict[str, Any] = {}
        for m in nonsys:
            if str(m.get("role") or "") == "assistant":
                for call in _normalize_calls(m.get("tool_calls")):
                    cid = call.get("id")
                    if cid:
                        call_lookup[str(cid)] = (
                            call["function"]["name"],
                            call["function"]["arguments"],
                        )

        new_msgs = nonsys[sctx.synced_count:]
        for m in new_msgs:
            role = str(m.get("role") or "user")
            content = m.get("content")
            parts = content if isinstance(content, list) else None
            text = _content_to_text(content)
            extra_meta: Dict[str, Any] = {}
            if parts is not None:
                extra_meta["parts"] = parts
            if role == "user":
                msg: Dict[str, Any] = {"role": "user", "content": text}
                if parts is not None:
                    img_descs, remote_img_parts = self._extract_user_images(
                        parts, manager, int(getattr(manager.state, "step", 0) or 0) + 1
                    )
                    if img_descs:
                        # Store clean descriptors in _meta["images"] so TokenCounter,
                        # OutputClearStrategy, and ContextView._lift_images manage pixels.
                        msg["_meta"] = {"images": img_descs}
                    elif remote_img_parts:
                        msg["_meta"] = dict(extra_meta)
                manager.add(msg)
                sctx.new_user_seen = True
                sctx.step_in_turn = 0
            elif role == "assistant":
                msg = {"role": "assistant", "content": text}
                calls = _normalize_calls(m.get("tool_calls"))
                if calls:
                    msg["tool_calls"] = calls
                if m.get("gemini_content") is not None:
                    msg["gemini_content"] = m["gemini_content"]
                if m.get("tool_call_ids") is not None:
                    msg["tool_call_ids"] = m["tool_call_ids"]
                if m.get("thought_signature") is not None:
                    msg["thought_signature"] = m["thought_signature"]
                if m.get("reasoning") is not None:
                    msg["reasoning"] = m["reasoning"]
                elif m.get("reasoning_content") is not None:
                    msg["reasoning_content"] = m["reasoning_content"]
                if extra_meta:
                    msg["_meta"] = dict(extra_meta)
                manager.add(msg)
            elif role == "tool":
                name = str(m.get("name") or m.get("tool_name") or "tool")
                call_id = m.get("tool_call_id")
                _cname, args = call_lookup.get(str(call_id), (name, {})) if call_id else (name, {})
                if not isinstance(args, dict):
                    args = {}
                native_meta = m.get("_meta") if isinstance(m.get("_meta"), dict) else {}
                meta: Dict[str, Any] = dict(native_meta)
                path_arg = meta.get("path") or args.get("path") or args.get("file_path") or args.get("filename")
                if path_arg:
                    meta.setdefault("display", str(path_arg))
                    try:
                        abs_path = os.path.abspath(str(path_arg))
                        meta["path"] = _exp_path_key(abs_path)
                        if os.path.isfile(abs_path):
                            meta.setdefault("version", _exp_file_version(abs_path))
                    except Exception:
                        logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 955, exc_info=True)
                    start = args.get("offset") or args.get("start_line") or args.get("start")
                    limit = args.get("limit") or args.get("max_lines")
                    try:
                        if start is not None and limit is not None:
                            meta.setdefault("range", [int(start), int(start) + int(limit) - 1])
                    except (TypeError, ValueError):
                        logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 962, exc_info=True)
                # Support both P0 clean text + native _meta/images AND legacy JSON envelopes.
                tool_ok = bool(meta.get("ok", meta.get("success", True)))
                try:
                    envelope = json.loads(text) if text.strip().startswith("{") else None
                except (ValueError, TypeError):
                    envelope = None
                if isinstance(envelope, dict) and "success" in envelope:
                    tool_ok = bool(envelope.get("success"))
                    meta["success"] = tool_ok
                    if envelope.get("error"):
                        meta["error"] = str(envelope["error"])[:200]
                elif text.startswith(f"[ERROR: {name}]"):
                    tool_ok = False
                    meta["success"] = False
                tool_images = list(meta.pop("images", None) or m.get("images") or [])
                res = _ExperimentToolResult(text=text, ok=tool_ok, meta=meta, images=tool_images)
                manager.add_tool_result(name, args, res, call_id=str(call_id) if call_id else None)
                # Populate FileTracker so freshness detection works cleanly.
                if path_arg and meta.get("version"):
                    try:
                        files = manager.files
                        if name in ("write_file", "edit_file", "edit"):
                            files.note_write(
                                str(path_arg), str(meta["version"]), None,
                                created=(name == "write_file"),
                                edit=name.startswith("edit"),
                            )
                        elif meta.get("range"):
                            rng = meta["range"]
                            files.note_read(str(path_arg), int(rng[0]), int(rng[1]), None, str(meta["version"]))
                        else:
                            files.note_read(str(path_arg), 1, 0, None, str(meta["version"]))
                    except Exception:
                        logger.debug("[experiment_context] file tracker update skipped", exc_info=True)
            # other roles (developer/function/…) intentionally skipped in phase 1
        sctx.synced_count += len(new_msgs)
        sctx.synced_keys = keys[: sctx.synced_count]

    # ------------------------------------------------------------------ prepare
    def _prepare_sync(self, messages: List[Dict[str, Any]], session_id: str, pending_hints=()):
        system_text = None
        for m in messages or []:
            if isinstance(m, dict) and m.get("role") == "system":
                system_text = _content_to_text(m.get("content")) or None
                break
        sctx = self._get_session(session_id, system_text)
        with sctx.lock:
            if pending_hints:
                for hint in pending_hints:
                    if hint not in sctx.pending_hints:
                        sctx.pending_hints.append(hint)
            sctx.new_user_seen = False
            self._sync(sctx, messages)
            if sctx.new_user_seen:
                try:
                    sctx.manager.view.refresh_workspace()
                except Exception:
                    logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 1020, exc_info=True)
            transcripts_on = self._save_transcripts_enabled()
            prev_capture = self._capture_ctx
            self._capture_ctx = sctx if transcripts_on else None
            try:
                # Never run the reduction pipeline (clear/compact/emergency,
                # incl. LLM summarizer calls) on a tiny history: with
                # Logicore-sized fixed overhead the budget math alone can
                # put a 2-message conversation "over trigger", and folding
                # it into a summary destroys more than it saves. Repair +
                # freshness still run every prepare.
                if len(sctx.manager.units()) >= 4:
                    sctx.manager.maintain()
                else:
                    sctx.manager.repair()
                    sctx.manager.refresh_files()
            finally:
                self._capture_ctx = prev_capture
            ephemeral = "\n".join(sctx.pending_hints) or None
            view = sctx.manager.build_view(ephemeral)
            # Ephemeral synthetic messages ride along for this call only.
            if sctx.pending_ephemeral_view:
                view.extend(sctx.pending_ephemeral_view)
                sctx.pending_ephemeral_view = []
            # Wire hygiene for Logicore gateways (several don't sanitize):
            # tool results are keyed by `name` (experiment emits `tool_name`
            # for its own adapters — drop it so strict compatible servers
            # never see a nonstandard field), and `tool_call_ids` is
            # redundant with tool_calls[].id (drop it; only some gateways
            # strip it themselves). Spill aliases ("spill/<file>.txt",
            # relative to the session store) are rewritten to absolute
            # paths the model's workspace tools can actually open —
            # otherwise the model re-runs commands whose cleared output it
            # cannot recover (verification loop, black-hole run).
            spill_dir = os.path.abspath(sctx.manager.store.spill_dir)

            def _abs_spills(text: str) -> str:
                if "spill/" not in text:
                    return text

                def _repl(match):
                    candidate = os.path.join(spill_dir, match.group(1))
                    return candidate if os.path.exists(candidate) else match.group(0)

                return re.sub(r"spill/([A-Za-z0-9_.\-]+\.txt)", _repl, text)

            for m in view:
                if not isinstance(m, dict):
                    continue
                if m.get("role") == "tool" and m.get("tool_name"):
                    m.setdefault("name", m["tool_name"])
                    m.pop("tool_name", None)
                if m.get("role") == "assistant":
                    m.pop("tool_call_ids", None)
                if isinstance(m.get("content"), str):
                    m["content"] = _abs_spills(m["content"])
            # Text-only harness guidance (adapter-level; Logicore's own
            # system prompt is left untouched). Without this the model
            # cannot know it cannot view screenshots, so visual
            # verification never satisfies and it re-reads/re-runs checks
            # in a loop (black-hole run: 46 bash + 13 read_file calls).
            # Honest text-only harness notes ONLY when the active provider lacks VISION.
            # Vision-capable providers already receive inline image guidance from ContextView.
            vision_on = self.agent_vision_enabled(session_id=session_id)
            if (
                not vision_on
                and view
                and isinstance(view[0].get("content"), str)
                and _HARNESS_NOTES_MARKER not in view[0]["content"]
            ):
                view[0]["content"] = view[0]["content"] + _HARNESS_NOTES
            # WorkingState step ledger (experiment agent sets this per step;
            # Logicore prepare calls are the closest equivalent signal).
            try:
                sctx.step_in_turn += 1
                sctx.manager.state.step = sctx.step_in_turn
                sctx.manager.state.max_steps = int(
                    getattr(self.agent, "max_iterations", 0) or sctx.manager.cfg.max_steps_per_turn
                )
            except Exception:
                logger.debug("Ignored exception in logicore/runtime/context/experiment_adapter.py:%d", 1100, exc_info=True)
            if transcripts_on:
                self._write_prepare_dump(sctx, view, ephemeral)
            return view

    async def prepare_messages(self, messages, session_id="default"):
        self._loop = asyncio.get_running_loop()
        with self._sessions_lock:
            self._list_to_session[id(messages)] = (session_id, messages)
            entry = self._pending_list_hints.pop(id(messages), None)
        pending = list(entry[1]) if entry is not None and entry[0] is messages else []
        try:
            view = await asyncio.to_thread(self._prepare_sync, list(messages or []), str(session_id), pending)
            return (None, view)
        except Exception as exc:  # noqa: BLE001 - fall back to legacy, never break the turn
            if not self._warned_fallback:
                self._warned_fallback = True
                logger.warning("[experiment_context] prepare failed, falling back to legacy: %s", exc)
            legacy = getattr(self, "_legacy", None)
            if legacy is not None and hasattr(legacy, "prepare_messages"):
                return await legacy.prepare_messages(messages, session_id=session_id)
            return (None, list(messages or []))


__all__ = ["ExperimentContextAdapter"]
