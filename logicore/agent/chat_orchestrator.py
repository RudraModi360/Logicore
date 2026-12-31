"""
ChatOrchestrator: Extracted chat loop from Agent god class.

Handles the main chat loop, LLM interaction, tool execution orchestration,
error handling, and response processing.

Planning and task tracking are driven by the LLM itself through the system
prompt (the task tools are always available). There is no separate routing
"brain" making plan/act decisions out-of-band - the model decides when to
create and work through tasks, exactly like production agent systems.
"""

import os
import time
import json
import re
import inspect
import asyncio
from typing import Dict, Any, Callable, List, Optional, Union
import logging

from logicore.gateway.gateway import NormalizedMessage, extract_tool_calls_from_text
from logicore.security.input_sanitizer import InputSanitizer, InjectionAction
from logicore.stream.events import StreamEvent, StreamEventType
from logicore.stream.emitter import StreamEmitter
from logicore.stream.events import set_current_emitter, reset_current_emitter
from logicore.agent.turn_retry_state import TurnRetryState, TransitionReason
from logicore.agent.feedback_handler import FeedbackHandler
from logicore.runtime.hooks.system import HookSystem
from logicore.runtime.hooks.types import HookPoint, HookAction, HookContext, HookResult
from logicore.agent.builtin_hooks import register_builtin_hooks
from logicore.agent.parallel_batcher import (
    compute_tool_caps,
    execute_batch_parallel,
    partition_call_batches,
)
from logicore.agent.semantic_loop_guard import (
    BOOKKEEPING_TOOLS,
    SemanticLoopGuard,
    UI_MUTATION_TOOLS,
    WORKSPACE_WRITE_TOOLS,
)
from logicore.agent.shell_classifier import BASH_TOOLS, bash_command, is_read_only_bash
from logicore.agent.tool_call_parser import (
    format_invalid_json_error,
    is_invalid_json_args,
    normalize_tool_calls,
    recover_text_tool_calls,
    strip_stray_tool_markup,
    strip_truncated_tool_call_tail,
)
from logicore.agent.turn_recovery import (
    MAX_NARRATED_RETRIES,
    TurnRecoveryController,
    announces_next_step,
    approach_pivot_blocked_nudge,
    build_pivot_execute_prompt,
    build_pivot_summary_lines,
    build_reflection_prompt,
    build_wrap_up_prompt,
    capped_retry_budget,
    empty_reply_nudge,
    is_reasoning_only_reply,
    is_truncated_reply,
    mechanical_wrap_up,
    narrated_next_step_nudge,
    premature_finish_prompt,
    premature_finish_reason,
    record_turn_outcome,
    sanitize_reflection_text,
    should_echo_reasoning,
    truncated_content_nudge,
    truncated_nudge,
)
from logicore.runtime.context.experiment.utilities.text import extract_think

logger = logging.getLogger(__name__)


class ChatOrchestrator:
    """
    Manages the chat loop between user, LLM, and tools.

    Extracted from Agent to reduce god class size and improve testability.
    """

    def __init__(
        self,
        agent: Any,
        debug: bool = False,
        input_sanitizer: Optional[InputSanitizer] = None,
    ):
        """
        Args:
            agent: Parent Agent instance (for accessing provider, gateway, context, etc.)
            debug: Enable debug logging
            input_sanitizer: Optional sanitizer for prompt injection protection
        """
        self.agent = agent
        self.debug = debug
        self.input_sanitizer = input_sanitizer or InputSanitizer(action=InjectionAction.WARN)
        
        # Vision routing / fallback state (P2)
        self._vision_rejected: bool = False
        self._vision_succeeded: bool = False
        
        # Initialize turn retry state (one-shot recovery guards)
        self._turn_retry_state = TurnRetryState()

        # Consecutive same-response detection: if the LLM returns the same
        # text response N times in a row without calling tools, break the loop.
        self._last_response_hash: Optional[str] = None
        self._consecutive_same_response: int = 0
        self._max_consecutive_same_response: int = 3
        
        # Initialize feedback handler for user corrections
        self._feedback_handler = FeedbackHandler()
        
        # Initialize hook system (use agent's hook system if available, otherwise create new one)
        self._hook_system = getattr(agent, "_hook_system", None)
        if self._hook_system is None:
            self._hook_system = HookSystem()
            # Register built-in hooks only if we created a new hook system
            register_builtin_hooks(self._hook_system)
        
        self._semantic_guard = SemanticLoopGuard(
            workspace_root=getattr(agent, "workspace_root", None),
            tool_lookup=self._lookup_registered_tool,
        )

        # Track turn number for hooks
        self._turn_number = 0

    def _lookup_registered_tool(self, name: str) -> Any:
        try:
            te = getattr(self.agent, "tool_executor", None)
            if te is not None and hasattr(te, "_lookup_tool_object"):
                return te._lookup_tool_object(name)
        except Exception:
            logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 140, exc_info=True)
        return None

    def _bind_semantic_guard_context(self, session_id: str) -> Dict[str, Any]:
        """Bind live WorkingState, FileTracker, SessionStore, history & cfg onto SemanticLoopGuard."""
        getter = getattr(self.agent.context_engine, "get_session_context", None)
        handles = getter(session_id) if callable(getter) else {}
        if not isinstance(handles, dict):
            handles = {}
        cfg = handles.get("cfg")
        read_default = getattr(cfg, "read_default_lines", None) if cfg is not None else None
        self._semantic_guard.bind_context(
            workspace_root=getattr(self.agent, "workspace_root", None),
            file_tracker=handles.get("file_tracker"),
            working_state=handles.get("working_state"),
            session_store=handles.get("session_store"),
            history=handles.get("history"),
            read_default_lines=read_default,
        )
        if cfg is not None:
            self._semantic_guard.warn_at = max(2, int(getattr(cfg, "loop_warn", 3) or 3))
            self._semantic_guard.stop_at = max(
                self._semantic_guard.warn_at, int(getattr(cfg, "loop_stop", 5) or 5)
            )
        return handles

    def _build_turn_recovery(self, session_id: str) -> TurnRecoveryController:
        handles = self._bind_semantic_guard_context(session_id)
        cfg = handles.get("cfg")
        max_steps = int(getattr(self.agent, "max_iterations", 25) or 25)
        if cfg is not None:
            return TurnRecoveryController(
                max_steps=max_steps,
                soft_steps=int(getattr(cfg, "soft_steps_per_turn", 25) or 25),
                goal_checkpoint_interval=int(getattr(cfg, "goal_checkpoint_interval", 8) or 8),
                goal_stall_steps=int(getattr(cfg, "goal_stall_steps", 8) or 8),
                enable_goal_loop=bool(getattr(cfg, "enable_goal_loop", True)),
                step_failure_nudge_threshold=int(getattr(cfg, "step_failure_nudge_threshold", 2) or 2),
                max_premature_finish_checks=int(getattr(cfg, "max_premature_finish_checks", 1)),
                max_loop_pivots=int(getattr(cfg, "max_loop_pivots", 2)),
                loop_pivot_reflection=bool(getattr(cfg, "loop_pivot_reflection", True)),
                reasoning_retry_max=int(getattr(cfg, "reasoning_retry_max", 2)),
                reasoning_retry_multiplier=int(getattr(cfg, "reasoning_retry_multiplier", 4)),
                reasoning_retry_effort=str(getattr(cfg, "reasoning_retry_effort", "minimal") or ""),
                default_num_predict=int(getattr(cfg, "num_predict", 8192) or 8192),
                num_ctx=int(getattr(cfg, "num_ctx", 128000) or 128000),
                max_consecutive_same_response=self._max_consecutive_same_response,
            )
        return TurnRecoveryController(
            max_steps=max_steps,
            num_ctx=int(self._tool_context_window() or 128000),
            max_consecutive_same_response=self._max_consecutive_same_response,
        )

    def _approval_needed_for_call(self, session_id: str, name: str, args: Dict[str, Any]) -> bool:
        """True when a tool call requires an uncached approval prompt (forces sequential run)."""
        te = getattr(self.agent, "tool_executor", None)
        if te is None or not hasattr(te, "requires_approval"):
            return False
        if not te.requires_approval(name, args=args, session_id=session_id):
            return False
        group = te._approval_group(name) if hasattr(te, "_approval_group") else None
        cache_key = group if group is not None else f"tool:{name}"
        session_cache = getattr(te, "_approval_cache", {}).get(session_id) or {}
        return cache_key not in session_cache

    def _drop_last_assistant_reasoning(self, session, session_id: str) -> None:
        """Drop stale reasoning echo after a loop/parrot trigger."""
        for msg in reversed(session.messages or []):
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                msg.pop("reasoning", None)
                msg.pop("reasoning_content", None)
                break
        handles = self._bind_semantic_guard_context(session_id)
        hist = handles.get("history")
        if isinstance(hist, list):
            for msg in reversed(hist):
                if isinstance(msg, dict) and msg.get("role") == "assistant":
                    msg.pop("reasoning", None)
                    msg.pop("reasoning_content", None)
                    break

    async def _run_approach_pivot(
        self,
        *,
        session,
        session_id: str,
        reason: str,
        attempts: List[str],
        recovery: TurnRecoveryController,
        state: Any,
        use_reflection: bool,
    ) -> str:
        """Reset loop guard counters and run a single ``tools=None`` reflection step."""
        self._semantic_guard.reset_for_pivot()
        self._drop_last_assistant_reasoning(session, session_id)
        summary_lines = build_pivot_summary_lines(
            reason, attempts, recovery.pivots_used, recovery.max_loop_pivots, state=state
        )
        pivot_plan = ""
        if use_reflection:
            reflect_prompt = build_reflection_prompt(summary_lines)
            try:
                self.agent.context_engine.inject_hint(session.messages, reflect_prompt)
                try:
                    _ctx, _msgs = await self.agent.context_engine.prepare_messages(
                        session.messages, session_id=session_id
                    )
                finally:
                    self.agent.context_engine.remove_hint(session.messages, reflect_prompt)
                reply = await self._call_gateway_with_vision_fallback(
                    llm_messages=_msgs,
                    all_tools=None,
                    use_stream=False,
                    on_token=None,
                    on_event=None,
                    session_id=session_id,
                )
                raw_text = getattr(reply, "content", "") or ""
                pivot_plan = sanitize_reflection_text(raw_text)
                if pivot_plan:
                    session.add_message({
                        "role": "assistant",
                        "content": "[Internal recovery plan]\n" + pivot_plan,
                    })
            except Exception as exc:
                if self.debug:
                    logger.warning(f"[ChatOrchestrator] Approach-pivot reflection failed: {exc}")
                pivot_plan = ""
        note_fn = getattr(self.agent.context_engine, "note_vision_event", None)
        if callable(note_fn):
            note_fn(
                session_id,
                "approach_pivot",
                pivot=recovery.pivots_used,
                max_pivots=recovery.max_loop_pivots,
                reason=reason[:120],
                reflected=bool(pivot_plan),
            )
        return build_pivot_execute_prompt(
            summary_lines, recovery.pivots_used, recovery.max_loop_pivots, pivot_plan
        )

    async def _wrap_up(
        self,
        *,
        reason: str,
        session,
        session_id: str,
        emitter: Optional["StreamEmitter"],
        state: Any,
        files: Any,
        attempts: Optional[List[str]] = None,
    ) -> str:
        """Graceful ``tools=None`` summary with mechanical fallback when exhausted."""
        note = build_wrap_up_prompt(reason, state=state, attempts=attempts)
        text = ""
        try:
            self.agent.context_engine.inject_hint(session.messages, note)
            try:
                _ctx, _msgs = await self.agent.context_engine.prepare_messages(
                    session.messages, session_id=session_id
                )
            finally:
                self.agent.context_engine.remove_hint(session.messages, note)
            reply = await self._call_gateway_with_vision_fallback(
                llm_messages=_msgs,
                all_tools=None,
                use_stream=False,
                on_token=None,
                on_event=None,
                session_id=session_id,
            )
            raw_text = getattr(reply, "content", "") or ""
            _clean, _think = extract_think(raw_text)
            text = strip_stray_tool_markup(_clean)
        except Exception:
            text = ""
        if text:
            text = f"{text}\n\n(Stopped early: {reason}. Say 'continue' to resume.)"
        else:
            text = mechanical_wrap_up(reason, files=files, state=state)
        session.add_message({"role": "assistant", "content": text})
        if emitter:
            emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": text}))
        return text

    def _tool_context_window(self) -> Optional[int]:
        """Resolve the active model's context window for budget gating.

        Falls back gracefully to None (budget module then uses its fixed
        fallback ceiling) so a missing provider never breaks tool assembly.
        """
        try:
            provider = getattr(self.agent, "provider", None)
            model = getattr(self.agent, "model", None) or getattr(self.agent, "model_name", None)
            if provider and hasattr(provider, "get_context_window"):
                ctx = provider.get_context_window()
                if ctx and ctx > 0:
                    return int(ctx)
            from logicore.runtime.context.token_estimator import get_model_context_window
            if model:
                return get_model_context_window(model, provider)
        except Exception:
            logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 344, exc_info=True)
        return None

    def _tool_budget_config(self) -> Any:
        """Build a ``ToolBudgetConfig`` from env-driven settings, if enabled.

        Opt-in via environment variables (no config-schema change required,
        so existing deployments are unaffected — ``get_all_tools`` becomes a
        passthrough when unset):

          LOGICORE_TOOL_BUDGET_MODE   "off" | "on" | "auto"   (default: off)
          LOGICORE_TOOL_BUDGET_MAX_TOKENS  hard schema-token ceiling (optional)
          LOGICORE_TOOL_BUDGET_PCT    % of context window (default 25)

        Returns None when budget enforcement is not configured.
        """
        try:
            from logicore.config.env import _raw
            raw_mode = _raw("LOGICORE_TOOL_BUDGET_MODE")
            if not raw_mode:
                return None
            raw = {
                "mode": raw_mode,
                "max_schema_tokens": _raw("LOGICORE_TOOL_BUDGET_MAX_TOKENS"),
                "threshold_pct": _raw("LOGICORE_TOOL_BUDGET_PCT", "25"),
            }
            from logicore.tools.tool_budget import ToolBudgetConfig
            return ToolBudgetConfig.from_raw(raw)
        except Exception:
            return None

    def _sanitize_user_input(self, user_input: Union[str, List[Dict[str, Any]]]):
        """
        Sanitize user input for prompt injection.

        Returns a tuple (sanitized_input, blocked). For list/multimodal content
        every string part is scanned individually so injection fences inside
        non-text payloads are not bypassed.
        """
        if isinstance(user_input, str):
            result = self.input_sanitizer.sanitize(user_input)
            if self.debug and result.was_modified:
                logger.debug(f"[ChatOrchestrator] Input sanitized: {result.detected_patterns}")
            return result.sanitized, result.was_blocked

        if isinstance(user_input, list):
            blocked = False
            for part in user_input:
                if isinstance(part, dict):
                    for key in ("text", "content"):
                        val = part.get(key)
                        if isinstance(val, str):
                            r = self.input_sanitizer.sanitize(val)
                            if r.was_blocked:
                                blocked = True
                            else:
                                part[key] = r.sanitized
            return user_input, blocked

        return user_input, False

    def _clear_injected_hints(self, session, injected_hints: List[str]) -> None:
        """Remove transient hints injected during this turn from session history."""
        for hint in injected_hints:
            try:
                self.agent.context_engine.remove_hint(session.messages, hint)
            except Exception:
                logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 411, exc_info=True)

    def _has_open_tasks(self) -> bool:
        """Check if there are OPEN (not completed) tasks in the current task store."""
        if not hasattr(self.agent, '_task_manager') or not self.agent._task_manager:
            return False
        try:
            tasks = self.agent._task_manager.store.list_all()
            return any(t.status.value != "completed" for t in tasks)
        except Exception:
            return False

    def _count_completed_tasks(self) -> int:
        """Count completed tasks in the current task store."""
        if not hasattr(self.agent, '_task_manager') or not self.agent._task_manager:
            return 0
        try:
            return len(self.agent._task_manager.store.list_by_status("completed"))
        except Exception:
            return 0

    def _get_orphaned_tasks(self, session_id: str) -> List[str]:
        """Return IDs of tasks still in_progress OR pending at end of turn (potential orphans)."""
        if not hasattr(self.agent, '_task_manager') or not self.agent._task_manager:
            return []
        try:
            in_progress = self.agent._task_manager.store.list_by_status("in_progress")
            pending = self.agent._task_manager.store.list_by_status("pending")
            return [t.id for t in in_progress] + [t.id for t in pending]
        except Exception:
            return []

    def _agent_summary_implies_completion(self, content: str) -> bool:
        """Heuristic: does the final answer imply the tracked work was finished?

        Guards against negated claims (e.g. "I have NOT completed") which the
        previous naive substring match treated as completion.
        """
        if not content:
            return False
        text = content.lower()
        done_signals = (
            "completed", "done", "finished", "all tasks", "successfully",
            "fixed", "implemented", "created", "verified", "all done",
        )
        negation_markers = (
            "not ", "n't ", "never ", "no ", "haven't", "hasn't", "didn't",
            "won't", "isn't", "aren't", "without",
        )
        for signal in done_signals:
            idx = text.find(signal)
            if idx == -1:
                continue
            preceding = text[max(0, idx - 15):idx]
            if any(neg in preceding for neg in negation_markers):
                continue
            return True
        return False

    async def run(
        self,
        user_input: Union[str, List[Dict[str, Any]]],
        session_id: str = "default",
        callbacks: Optional[Dict[str, Callable]] = None,
        emitter: Optional["StreamEmitter"] = None,
        **kwargs,
    ) -> str:
        """
        Main chat loop.

        Args:
            user_input: User message (string or multimodal content)
            session_id: Session identifier
            callbacks: Optional callback overrides
            emitter: Optional StreamEmitter for unified async streaming

        Returns:
            Agent response as string
        """
        # Sanitize user input for prompt injection protection.
        # Handles both plain strings and multimodal (list) content so that
        # injection fences smuggled inside image/part payloads are not skipped.
        user_input, blocked = self._sanitize_user_input(user_input)
        if blocked:
            logger.warning(f"[ChatOrchestrator] Blocked potentially malicious input")
            return "I cannot process this request. It contains patterns that may be attempting to manipulate my behavior."

        # Track transient hints so they can be removed from session history
        # at end of turn (prevents permanent context bloat across turns).
        injected_hints: List[str] = []

        # Merge callbacks
        active_callbacks = self.agent.callbacks.copy()
        if callbacks:
            active_callbacks.update(callbacks)

        session = self.agent.get_session(session_id)

        tools_used_this_chat: List[str] = []
        last_tool_name: Optional[str] = None

        # Feedback detection: check for user corrections before processing
        feedback_result = None
        if isinstance(user_input, str) and user_input.strip():
            # M8: Pass LLM callable for semantic correction detection fallback
            llm_call = None
            if hasattr(self.agent, 'gateway') and self.agent.gateway:
                async def _feedback_llm_call(prompt: str) -> str:
                    msgs = [{"role": "user", "content": prompt}]
                    resp = await self.agent.gateway.chat(msgs)
                    if hasattr(resp, "content"):
                        return resp.content or ""
                    return resp.get("content", "") if isinstance(resp, dict) else str(resp)
                llm_call = _feedback_llm_call
            feedback_result = await self._feedback_handler.handle_user_message(user_input, session, llm_call=llm_call)
            if feedback_result.has_injections:
                for injection in feedback_result.injected_hints:
                    self.agent.context_engine.inject_hint(session.messages, injection.message)
                    injected_hints.append(injection.message)
                if self.debug:
                    logger.debug(f"[FeedbackHandler] Detected {feedback_result.corrections_tracked} correction(s)")

        # Streaming event bus. ``emitter`` is None for the legacy
        # (callback-based) path; when set, we publish semantic events. Token /
        # reasoning / tool-call-chunk events are forwarded from the gateway via
        # ``on_event`` (see the LLM call below).
        on_event = emitter.emit if emitter else None
        if emitter:
            emitter.emit(StreamEvent.create(StreamEventType.RUN_START, {}))

        # Bind the emitter to the current context so tools (e.g. bash)
        # can emit intermediate TOOL_OUTPUT events without receiving the emitter
        # explicitly through their argument schema.
        _emitter_token = set_current_emitter(emitter) if emitter is not None else None

        # Extract text for reminder routing and reasoning (needed early)
        text_for_reminder = user_input
        if isinstance(user_input, list):
            text_for_reminder = " ".join(
                str(part.get("text", "")) for part in user_input
                if isinstance(part, dict) and part.get("type") == "text"
            )

        # Wire up reasoning controller (dynamically adjusts reasoning depth
        # based on the query - this is a prompt/context concern, not a routing
        # brain that decides plan vs act).
        if self.agent._reasoning_controller:
            try:
                query_text = text_for_reminder if isinstance(text_for_reminder, str) else str(text_for_reminder)
                self.agent._reasoning_controller.adjust_for_query(query_text)
                reasoning_addon = self.agent._reasoning_controller.get_system_prompt_addon()
                if reasoning_addon:
                    self.agent.context_engine.inject_hint(session.messages, reasoning_addon)
                    injected_hints.append(reasoning_addon)
            except Exception as e:
                if self.debug:
                    logger.warning(f"[ChatOrchestrator] ReasoningController adjustment failed: {e}")

        # Inject cumulative correction awareness so LLM adjusts behavior
        correction_prompt = self._feedback_handler.format_corrections_for_prompt(session)
        if correction_prompt:
            self.agent.context_engine.inject_hint(session.messages, correction_prompt)
            injected_hints.append(correction_prompt)

        start_time = time.time()
        # Add messages to session — handle single string, multimodal content-part
        # list ([{"type": "text", ...}, {"type": "image_url", ...}]), or a list
        # of full message dicts ([{"role": ..., "content": ...}]).
        if isinstance(user_input, list):
            if user_input and all(isinstance(item, dict) and "role" in item for item in user_input):
                for msg in user_input:
                    session.add_message(msg)
            else:
                session.add_message({"role": "user", "content": user_input})
        else:
            session.add_message({"role": "user", "content": user_input})

        # Get tools
        all_tools = None
        tool_names: List[str] = []
        successful_tools_this_chat = 0
        if self.agent.supports_tools:
            all_tools = await self.agent.tool_executor.get_all_tools(
                self.agent.internal_tools, self.agent.disabled_tools,
                context_length=self._tool_context_window(),
                budget_config=self._tool_budget_config(),
            )
            tool_names = [
                t.get("function", {}).get("name", "")
                for t in all_tools
                if isinstance(t, dict)
            ]
            # Experiment context engine budgets tool-schema tokens from the
            # live schema set; other engines ignore this hook.
            _set_schemas = getattr(self.agent.context_engine, "set_tool_schemas", None)
            if callable(_set_schemas):
                try:
                    _set_schemas(all_tools or [])
                except Exception:
                    logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 610, exc_info=True)

        # Reminder routing hint
        reminder_hint = self.agent._build_reminder_routing_hint(text_for_reminder, tool_names)
        if reminder_hint:
            self.agent.context_engine.inject_hint(session.messages, reminder_hint)
            injected_hints.append(reminder_hint)

        # Local result cache for semantic dedup within this chat
        local_result_cache: Dict[str, Dict[str, Any]] = {}
        
        # Debug: Save messages (safe serialization)
        if self.debug:
            try:
                def _safe_serializer(obj):
                    """Handle non-JSON-serializable objects in messages."""
                    if hasattr(obj, 'to_dict'):
                        return obj.to_dict()
                    elif hasattr(obj, '__dict__'):
                        return obj.__dict__
                    return str(obj)
                
                
            except Exception as e:
                logger.debug(f"[ChatOrchestrator] Debug message save failed: {e}")
        
        self._semantic_guard.reset_for_turn()
        recovery = self._build_turn_recovery(session_id)
        _goal_bound = False
        pending_ephemeral: Optional[str] = None
        _pre_handles = self._bind_semantic_guard_context(session_id)
        _pre_state = _pre_handles.get("working_state")
        if _pre_state is not None and isinstance(text_for_reminder, str) and text_for_reminder.strip():
            try:
                _pre_state.set_goal_for_turn(text_for_reminder)
                _goal_bound = True
            except Exception:
                logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 647, exc_info=True)

        try:
            while recovery.steps < recovery.max_steps:
                recovery.steps += 1
                i = recovery.steps - 1
                # Reset retry state per iteration so each LLM call gets fresh retry budget
                self._turn_retry_state = TurnRetryState()
                if self.debug:
                    logger.debug(f"\n[ChatOrchestrator] ITERATION {recovery.steps}/{recovery.max_steps}")

                llm_start_time = time.time()

                if emitter:
                    emitter.emit(StreamEvent.create(
                        StreamEventType.RUN_STEP,
                        {"iteration": recovery.steps, "max_iterations": recovery.max_steps},
                    ))

                # Increment turn number for hooks
                self._turn_number += 1

                # Reset session recovery state for this turn
                session.recovery_state.reset_for_turn()

                _step_handles = self._bind_semantic_guard_context(session_id)
                _step_state = _step_handles.get("working_state")
                _step_files = _step_handles.get("file_tracker")
                _step_cfg = _step_handles.get("cfg")
                if _step_state is not None:
                    _step_state.step = recovery.steps
                    _step_state.max_steps = recovery.max_steps
                    _step_state.soft_steps = recovery.soft_steps
                    _step_state.steps_since_progress = recovery.stalled

                # P3 pre-step health / goal-check / plan nudges (one-shot ephemeral)
                _allowed_set = {
                    (t.get("function") or {}).get("name")
                    for t in (all_tools or [])
                    if isinstance(t, dict) and (t.get("function") or {}).get("name")
                } or set(tool_names)
                if pending_ephemeral is None:
                    pending_ephemeral = recovery.maybe_pre_step_ephemeral(
                        _step_state, available_tools=_allowed_set
                    )

                # 1. Get LLM response
                response = None
                _prompt_est = 0
                try:
                    llm_messages = session.messages
                    _ephem_now = pending_ephemeral
                    pending_ephemeral = None
                    if _ephem_now:
                        self.agent.context_engine.inject_hint(session.messages, _ephem_now)
                    try:
                        _ctx_result, llm_messages = await self.agent.context_engine.prepare_messages(
                            llm_messages, session_id=session_id
                        )
                    finally:
                        if _ephem_now:
                            self.agent.context_engine.remove_hint(session.messages, _ephem_now)

                    # Re-bind after prepare_messages (initializes ContextManager on turn 1 step 1)
                    _step_handles = self._bind_semantic_guard_context(session_id)
                    _step_state = _step_handles.get("working_state")
                    _step_files = _step_handles.get("file_tracker")
                    _step_cfg = _step_handles.get("cfg")
                    if _step_state is not None:
                        if not _goal_bound and isinstance(text_for_reminder, str) and text_for_reminder.strip():
                            try:
                                _step_state.set_goal_for_turn(text_for_reminder)
                                _goal_bound = True
                            except Exception:
                                logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 721, exc_info=True)
                        _step_state.step = recovery.steps
                        _step_state.max_steps = recovery.max_steps
                        _step_state.soft_steps = recovery.soft_steps
                        _step_state.steps_since_progress = recovery.stalled
                    if _step_cfg is not None:
                        recovery.num_ctx = int(getattr(_step_cfg, "num_ctx", recovery.num_ctx) or recovery.num_ctx)

                    try:
                        _prompt_est = int(
                            self.agent.context_engine.token_estimator.count_messages_tokens(llm_messages)
                        )
                    except Exception:
                        _prompt_est = 0

                    # Execute BEFORE_MODEL hooks
                    before_model_ctx = HookContext(
                        hook_point=HookPoint.BEFORE_MODEL,
                        messages=llm_messages,
                        tools=all_tools or [],
                        session_id=session_id,
                        turn_number=self._turn_number,
                        metadata={"iteration": recovery.steps}
                    )
                    before_model_result = await self._hook_system.execute(
                        HookPoint.BEFORE_MODEL, before_model_ctx
                    )

                    if before_model_result.action == HookAction.ABORT:
                        abort_msg = before_model_result.metadata.get("reason", "Hook aborted execution")
                        self._clear_injected_hints(session, injected_hints)
                        if emitter:
                            emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": abort_msg}))
                        return abort_msg
                    elif before_model_result.action == HookAction.SYNTHESIZE:
                        response = before_model_result.synthesized_response
                    elif before_model_result.action == HookAction.MODIFY:
                        if before_model_result.modified_messages is not None:
                            llm_messages = before_model_result.modified_messages
                        if before_model_result.modified_tools is not None:
                            all_tools = before_model_result.modified_tools

                    has_stream = hasattr(self.agent.gateway, 'chat_stream')
                    use_stream = bool(has_stream and emitter is not None)

                    if emitter:
                        emitter.emit(StreamEvent.create(StreamEventType.MESSAGE_START, {"iteration": recovery.steps}))

                    if response is None:
                        response = await self._call_gateway_with_vision_fallback(
                            llm_messages=llm_messages,
                            all_tools=all_tools,
                            use_stream=use_stream,
                            on_token=None,
                            on_event=on_event,
                            session_id=session_id,
                            max_tokens=recovery.retry_budget,
                            reasoning_effort=recovery.retry_effort,
                        )

                except Exception as e:
                    # P3: handle IncompleteOutput / server_capped recovery before generic error handling
                    inc_action, inc_payload = recovery.handle_incomplete_exception(e, _prompt_est)
                    if inc_action == "retry" and inc_payload:
                        note_fn = getattr(self.agent.context_engine, "note_vision_event", None)
                        if callable(note_fn):
                            note_fn(
                                session_id,
                                "server_output_cap_recovery"
                                if getattr(e, "server_capped", False)
                                else "incomplete_output_recovery",
                                cap=recovery.server_output_cap,
                                num_predict=recovery.retry_budget,
                                reasoning_effort=recovery.retry_effort,
                            )
                        pending_ephemeral = inc_payload
                        continue
                    if inc_action == "salvage" and inc_payload:
                        self._clear_injected_hints(session, injected_hints)
                        session.add_message({"role": "assistant", "content": inc_payload})
                        if emitter:
                            emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": inc_payload}))
                        return inc_payload

                    response = await self._handle_llm_error(
                        e, session, all_tools, session_id, active_callbacks
                    )
                    if response is not None:
                        if isinstance(response, str):
                            if emitter:
                                emitter.emit(StreamEvent.create(StreamEventType.ERROR, {"message": str(e), "recoverable": False}))
                                emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": response}))
                            self._clear_injected_hints(session, injected_hints)
                            return response
                    else:
                        continue

                recovery.clear_one_shot_overrides()
                if response is None:
                    continue

                # 2. Parse response (extract inline <think> + reasoning metadata + truncation flags)
                raw_content, tool_calls, gemini_content = self._parse_response(response)
                content, inline_think = extract_think(raw_content or "")
                raw_reasoning = getattr(response, "reasoning", None)
                effective_reasoning = (
                    raw_reasoning.strip() if isinstance(raw_reasoning, str) and raw_reasoning.strip()
                    else (inline_think or None)
                )
                finish_reason = getattr(response, "finish_reason", None)
                server_capped = bool(getattr(response, "server_capped", False))
                truncated = is_truncated_reply(finish_reason, server_capped)
                thought_sig = getattr(response, "thought_signature", None)

                # Normalize tool calls (backfills ids, preserves extra_content/thought_signature,
                # turns invalid JSON argument strings into structured __invalid_json__ payloads).
                tool_calls = normalize_tool_calls(tool_calls or [])

                # Fallback: recover tool calls rendered as XML/Hermes <tool_call> or fenced/bare JSON.
                if not tool_calls and content:
                    _allowed = [
                        t.get("function", {}).get("name")
                        for t in (all_tools if all_tools is not None else [])
                        if isinstance(t, dict) and t.get("function", {}).get("name")
                    ] or tool_names
                    cleaned_content, recovered_calls = recover_text_tool_calls(content, _allowed)
                    if recovered_calls:
                        content = cleaned_content
                        tool_calls = normalize_tool_calls(recovered_calls)
                        if self.debug:
                            logger.debug(
                                "[ChatOrchestrator] Recovered %d text-embedded tool call(s): %s",
                                len(tool_calls),
                                [tc.get("function", {}).get("name") for tc in tool_calls],
                            )
                if not tool_calls and truncated and "<tool_call>" in (content or "").lower():
                    content = strip_truncated_tool_call_tail(content)

                # Execute AFTER_MODEL hooks
                after_model_ctx = HookContext(
                    hook_point=HookPoint.AFTER_MODEL,
                    messages=session.messages,
                    tools=all_tools or [],
                    model_response=response,
                    tool_calls=tool_calls or [],
                    session_id=session_id,
                    turn_number=self._turn_number,
                    metadata={"iteration": recovery.steps, "content": content}
                )
                after_model_result = await self._hook_system.execute(
                    HookPoint.AFTER_MODEL, after_model_ctx
                )

                if after_model_result.action == HookAction.ABORT:
                    abort_msg = after_model_result.metadata.get("reason", "Hook aborted execution")
                    self._clear_injected_hints(session, injected_hints)
                    if emitter:
                        emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": abort_msg}))
                    return abort_msg
                elif after_model_result.action == HookAction.MODIFY:
                    if after_model_result.modified_tool_calls is not None:
                        tool_calls = normalize_tool_calls(after_model_result.modified_tool_calls)
                    if after_model_result.modified_messages is not None:
                        session.messages = after_model_result.modified_messages

                # Empty response / reasoning-only truncation recovery
                if not tool_calls and not (content or "").strip():
                    recovery.empties += 1
                    if (
                        is_reasoning_only_reply(content, tool_calls, effective_reasoning)
                        or truncated
                    ) and recovery.thinking_retries < recovery.reasoning_retry_max and recovery.steps < recovery.max_steps:
                        recovery.thinking_retries += 1
                        recovery.retry_budget = capped_retry_budget(
                            recovery.thinking_retries,
                            _prompt_est,
                            num_ctx=recovery.num_ctx,
                            default_num_predict=recovery.default_num_predict,
                            multiplier=recovery.reasoning_retry_multiplier,
                        )
                        if recovery.thinking_retries > 1:
                            recovery.retry_effort = recovery.reasoning_retry_effort or None
                        pending_ephemeral = truncated_nudge(recovery.retry_budget, recovery.retry_effort)
                        continue
                    if recovery.empties <= 2 and recovery.steps < recovery.max_steps:
                        if i > 0 and self.agent.execution_log:
                            content, tool_calls = await self._handle_empty_response(
                                session, all_tools, session_id
                            )
                            tool_calls = normalize_tool_calls(tool_calls or [])
                            if not (content or "").strip() and not tool_calls:
                                continue
                        else:
                            pending_ephemeral = empty_reply_nudge()
                            continue
                    elif i > 0 and self.agent.execution_log:
                        content, tool_calls = await self._handle_empty_response(
                            session, all_tools, session_id
                        )
                        tool_calls = normalize_tool_calls(tool_calls or [])

                # Truncated non-empty prose retry (before accepting as final answer)
                if (
                    not tool_calls
                    and (content or "").strip()
                    and truncated
                ):
                    if recovery.thinking_retries < recovery.reasoning_retry_max and recovery.steps < recovery.max_steps:
                        recovery.thinking_retries += 1
                        recovery.retry_budget = capped_retry_budget(
                            recovery.thinking_retries,
                            _prompt_est,
                            num_ctx=recovery.num_ctx,
                            default_num_predict=recovery.default_num_predict,
                            multiplier=recovery.reasoning_retry_multiplier,
                        )
                        if recovery.thinking_retries > 1:
                            recovery.retry_effort = recovery.reasoning_retry_effort or None
                        pending_ephemeral = truncated_content_nudge()
                        continue
                    content = f"{content}\n\n[Note: response reached the output token limit before completing.]"

                # Telemetry — always record (DB persistence), visibility gated by telemetry_enabled
                await self._record_telemetry(
                    session_id, llm_start_time, response, tool_calls, emitter
                )

                # Same-response parrot detection (no tool calls)
                parrot_hit = False
                if content and not tool_calls:
                    parrot_hit = recovery.check_same_response_parrot(content)
                    self._last_response_hash = recovery.last_response_hash
                    self._consecutive_same_response = recovery.consecutive_same_response

                # Record assistant message in session; echo reasoning only while progressing cleanly
                msg_dict: Dict[str, Any] = {"role": "assistant", "content": content}
                if tool_calls:
                    msg_dict["tool_call_ids"] = [tc.get("id") for tc in tool_calls if isinstance(tc, dict)]
                    msg_dict["tool_calls"] = tool_calls
                if gemini_content:
                    msg_dict["gemini_content"] = gemini_content
                if thought_sig is not None:
                    msg_dict["thought_signature"] = thought_sig
                if effective_reasoning and should_echo_reasoning(
                    loop_triggered=self._semantic_guard.loop_stop,
                    parrot_detected=parrot_hit,
                ):
                    msg_dict["reasoning"] = effective_reasoning
                session.add_message(msg_dict)

                if parrot_hit:
                    logger.warning(
                        f"[ChatOrchestrator] Same response repeated "
                        f"{recovery.consecutive_same_response} times — breaking loop"
                    )
                    self._drop_last_assistant_reasoning(session, session_id)
                    stop_msg = (
                        "I notice I keep repeating the same response. "
                        "Let me stop here. Please let me know if you have a "
                        "specific question or task I can help with."
                    )
                    self._clear_injected_hints(session, injected_hints)
                    session.messages.append({"role": "assistant", "content": stop_msg})
                    if emitter:
                        emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": stop_msg}))
                    return stop_msg

                # 3. No tool calls = candidate final response
                if not tool_calls:
                    if last_tool_name == "enter_plan_mode":
                        hint = (
                            "You entered plan mode but did not create a plan. "
                            "Use submit_plan to define the execution steps, then wait for approval."
                        )
                        pending_ephemeral = hint
                        if self.debug:
                            logger.debug("[ChatOrchestrator] Injected plan continuation hint after enter_plan_mode")
                        continue

                    if recovery.steps < recovery.max_steps:
                        # Premature-finish guard (unchecked milestones / blocked repeat / unresolved failures / soft cap)
                        open_tasks_n = len(self._get_orphaned_tasks(session_id)) if self._has_open_tasks() else 0
                        if (
                            recovery.premature_retries < recovery.max_premature_finish_checks
                            and premature_finish_reason(
                                _step_state,
                                recovery.steps,
                                recovery.soft_steps,
                                recovery.last_newly_blocked,
                                enable_goal_loop=recovery.enable_goal_loop,
                                step_failure_nudge_threshold=recovery.step_failure_nudge_threshold,
                                open_tasks_count=open_tasks_n,
                            )
                        ):
                            recovery.premature_retries += 1
                            pending_ephemeral = premature_finish_prompt(
                                _step_state,
                                _step_files,
                                recovery.steps,
                                recovery.soft_steps,
                                recovery.last_newly_blocked,
                                enable_goal_loop=recovery.enable_goal_loop,
                                step_failure_nudge_threshold=recovery.step_failure_nudge_threshold,
                                open_tasks_count=open_tasks_n,
                            )
                            continue

                        # Narrated-next-step retry ("Let me check..." without calling a tool)
                        if (
                            recovery.narrated < MAX_NARRATED_RETRIES
                            and announces_next_step(content)
                        ):
                            recovery.narrated += 1
                            pending_ephemeral = narrated_next_step_nudge()
                            continue

                    self._clear_injected_hints(session, injected_hints)

                    # M9: Hallucination check — compare claims vs execution reality
                    hallucination_warning = self._check_response_hallucination(
                        content, self.agent.execution_log, successful_tools_this_chat
                    )
                    if hallucination_warning:
                        pending_ephemeral = hallucination_warning
                        continue

                    health_end = (
                        _step_state.recent_step_health()
                        if (_step_state is not None and hasattr(_step_state, "recent_step_health"))
                        else {}
                    )
                    if health_end.get("all_milestones_completed"):
                        recovery.last_outcome = record_turn_outcome(
                            _step_state, "goal_completed", "all milestones completed", recovery.steps
                        )
                    elif ((getattr(_step_state, "goal", None) or {}).get("status") == "blocked"):
                        recovery.last_outcome = record_turn_outcome(
                            _step_state, "blocked", "one or more milestones marked blocked/failed", recovery.steps
                        )
                    else:
                        recovery.last_outcome = record_turn_outcome(
                            _step_state, "completed", "final response delivered", recovery.steps
                        )

                    final = await self._finalize_response(
                        content, session, session_id, active_callbacks,
                        text_for_reminder, successful_tools_this_chat,
                        emitter=emitter
                    )
                    _final_after_turn = await self._fire_after_turn_hooks(
                        session, session_id,
                        recovery=recovery,
                        tools=all_tools,
                        successful_tools=successful_tools_this_chat,
                        tools_used=tools_used_this_chat,
                    )
                    if emitter:
                        emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": final}))
                    return final

                # 4. Execute tool calls (P3: SemanticLoopGuard + ParallelBatcher; or legacy sequential)
                # P3 unified path: SemanticLoopGuard + ParallelBatcher
                turn_id = self._semantic_guard.begin_batch()
                _max_tool_chars = int(getattr(_step_cfg, "max_tool_chars", 24000) or 24000)
                _prompt_lim = max(8000, int(recovery.num_ctx * 0.8))
                _max_unit_ratio = float(getattr(_step_cfg, "max_unit_ratio", 0.18) or 0.18)
                _max_workers = max(1, int(getattr(_step_cfg, "parallel_read_workers", 4) or 4))
                cap, read_cap = compute_tool_caps(
                    len(tool_calls),
                    prompt_limit=_prompt_lim,
                    max_tool_chars=_max_tool_chars,
                    max_unit_ratio=_max_unit_ratio,
                )

                valid_calls: List[Dict[str, Any]] = []
                ran_calls = 0
                newly_blocked = 0
                batch_mutations = 0
                all_bookkeeping = True

                for tc in tool_calls:
                    name, args, tc_id = self._extract_tool_call_details(tc)
                    if not name:
                        malformed = self.agent.tool_executor.normalize_tool_result(
                            "unknown_tool",
                            {
                                "success": False,
                                "error": (
                                    "Malformed tool call: no tool name could be read from "
                                    "the request. Re-issue it in the standard shape "
                                    '{"name": "...", "arguments": {...}}.'
                                ),
                            },
                        )
                        tool_msg = {
                            "role": "tool",
                            "name": "unknown_tool",
                            "content": self.agent._serialize_tool_result_for_model("unknown_tool", malformed, session_id=session_id),
                            "_meta": {"ok": False},
                        }
                        if tc_id:
                            tool_msg["tool_call_id"] = tc_id
                        session.add_message(tool_msg)
                        all_bookkeeping = False
                        continue

                    if is_invalid_json_args(args):
                        bad_args = self.agent.tool_executor.normalize_tool_result(
                            name, {"success": False, "error": format_invalid_json_error(name, args)}
                        )
                        tool_msg = {
                            "role": "tool",
                            "name": name,
                            "content": self.agent._serialize_tool_result_for_model(name, bad_args, session_id=session_id),
                            "_meta": {"ok": False},
                        }
                        if tc_id:
                            tool_msg["tool_call_id"] = tc_id
                        session.add_message(tool_msg)
                        all_bookkeeping = False
                        continue

                    args, _arg_parse_error = self.agent.tool_executor.parse_tool_arguments(name, args)
                    if _arg_parse_error:
                        bad_args = self.agent.tool_executor.normalize_tool_result(
                            name, {"success": False, "error": _arg_parse_error}
                        )
                        tool_msg = {
                            "role": "tool",
                            "name": name,
                            "content": self.agent._serialize_tool_result_for_model(name, bad_args, session_id=session_id),
                            "_meta": {"ok": False},
                        }
                        if tc_id:
                            tool_msg["tool_call_id"] = tc_id
                        session.add_message(tool_msg)
                        all_bookkeeping = False
                        continue

                    valid_calls.append({
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": name, "arguments": args},
                    })

                batches = partition_call_batches(
                    valid_calls,
                    tool_lookup=self._lookup_registered_tool,
                    approval_checker=lambda n, a: self._approval_needed_for_call(session_id, n, a),
                )

                for is_parallel, batch in batches:
                    prepared = [
                        self._semantic_guard.prescreen_call(
                            c, cap=cap, read_cap=read_cap, total_calls=len(tool_calls)
                        )
                        for c in batch
                    ]

                    # Run BEFORE_TOOL_EXECUTION hooks sequentially on event loop before dispatch
                    hook_skipped: Dict[int, Dict[str, Any]] = {}
                    for idx, item in enumerate(prepared):
                        tc_id = item.call.get("id")
                        if item.name not in BOOKKEEPING_TOOLS:
                            all_bookkeeping = False
                        if item.name in WORKSPACE_WRITE_TOOLS or item.name in UI_MUTATION_TOOLS or (
                            item.name in BASH_TOOLS and not is_read_only_bash(bash_command(item.name, item.args))
                        ):
                            batch_mutations += 1
                        if item.pre_blocked:
                            continue
                        before_tool_ctx = HookContext(
                            hook_point=HookPoint.BEFORE_TOOL_EXECUTION,
                            messages=session.messages,
                            tools=all_tools or [],
                            tool_name=item.name,
                            tool_args=item.args,
                            session_id=session_id,
                            turn_number=self._turn_number,
                            metadata={"iteration": recovery.steps, "call_id": tc_id},
                        )
                        before_tool_result = await self._hook_system.execute(
                            HookPoint.BEFORE_TOOL_EXECUTION, before_tool_ctx
                        )
                        if before_tool_result.action == HookAction.SKIP:
                            skip_reason = before_tool_result.skip_reason or "Tool execution skipped by hook"
                            hook_skipped[idx] = self.agent.tool_executor.normalize_tool_result(
                                item.name, {"success": False, "error": skip_reason}
                            )
                            continue
                        elif before_tool_result.action == HookAction.ABORT:
                            abort_msg = before_tool_result.metadata.get("reason", "Hook aborted tool execution")
                            self._clear_injected_hints(session, injected_hints)
                            if emitter:
                                emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": abort_msg}))
                            return abort_msg
                        elif before_tool_result.action == HookAction.MODIFY and before_tool_result.modified_tool_args is not None:
                            item.args = before_tool_result.modified_tool_args

                        if emitter:
                            emitter.emit(StreamEvent.create(
                                StreamEventType.TOOL_CALL_START,
                                {
                                    "name": item.name,
                                    "call_id": tc_id,
                                    "args": item.args if isinstance(item.args, dict) else {},
                                    "iteration": recovery.steps,
                                },
                            ))

                    async def _run_item(it, _handles=_step_handles):
                        return await self._invoke_tool_with_context(
                            it.name,
                            it.args,
                            session,
                            session_id,
                            active_callbacks,
                            local_result_cache,
                            handles=_handles,
                            cap=it.cap,
                        )

                    runnable_pred = lambda it, _idx_map={id(prepared[k]): k for k in hook_skipped}: (
                        not it.pre_blocked and id(it) not in _idx_map
                    )
                    if is_parallel and len(batch) > 1:
                        results_by_idx = await execute_batch_parallel(
                            prepared,
                            _run_item,
                            max_workers=_max_workers,
                            is_runnable=runnable_pred,
                        )
                    else:
                        results_by_idx = {}
                        for idx, it in enumerate(prepared):
                            if runnable_pred(it):
                                try:
                                    results_by_idx[idx] = await _run_item(it)
                                except Exception as exc:
                                    results_by_idx[idx] = {
                                        "success": False,
                                        "error": f"Tool execution failed: {type(exc).__name__}: {exc}",
                                    }

                    # Finalize EVERY item in original call order
                    for idx, item in enumerate(prepared):
                        tc_id = item.call.get("id")
                        if idx in hook_skipped:
                            result = hook_skipped[idx]
                            tool_msg = {
                                "role": "tool",
                                "name": item.name,
                                "content": self.agent._serialize_tool_result_for_model(item.name, result, session_id=session_id),
                                "_meta": {"ok": False},
                            }
                            if tc_id:
                                tool_msg["tool_call_id"] = tc_id
                            session.add_message(tool_msg)
                            continue

                        raw_result = results_by_idx.get(idx)
                        if raw_result is not None:
                            after_tool_ctx = HookContext(
                                hook_point=HookPoint.AFTER_TOOL_EXECUTION,
                                messages=session.messages,
                                tools=all_tools or [],
                                tool_name=item.name,
                                tool_args=item.args,
                                tool_result=raw_result,
                                session_id=session_id,
                                turn_number=self._turn_number,
                                metadata={"iteration": recovery.steps, "call_id": tc_id},
                            )
                            after_tool_result = await self._hook_system.execute(
                                HookPoint.AFTER_TOOL_EXECUTION, after_tool_ctx
                            )
                            if after_tool_result.action == HookAction.MODIFY and after_tool_result.tool_result is not None:
                                raw_result = after_tool_result.tool_result

                        outcome = self._semantic_guard.finalize_call_outcome(
                            item,
                            raw_result,
                            turn_id=turn_id,
                            step_number=recovery.steps,
                        )
                        ran_calls += 1
                        if outcome.blocked:
                            newly_blocked += 1
                        if outcome.real_file_mutated:
                            local_result_cache.clear()

                        final_result: Dict[str, Any] = {
                            "success": outcome.ok,
                            "content" if outcome.ok else "error": outcome.text,
                        }
                        if outcome.meta:
                            final_result["meta"] = dict(outcome.meta)
                        if outcome.images:
                            final_result["images"] = list(outcome.images)
                        if isinstance(raw_result, dict) and "_classification" in raw_result:
                            final_result["_classification"] = raw_result["_classification"]

                        if not item.pre_blocked and active_callbacks.get("on_tool_end"):
                            await self._fire_callback(active_callbacks["on_tool_end"], session_id, item.name, final_result)
                        if not item.pre_blocked:
                            self.agent._update_tool_directory_context(session, item.name, item.args, final_result)

                        tool_msg = {
                            "role": "tool",
                            "name": item.name,
                            "content": self.agent._serialize_tool_result_for_model(
                                item.name, final_result, session_id=session_id
                            ),
                        }
                        if tc_id:
                            tool_msg["tool_call_id"] = tc_id
                        meta_copy = dict(outcome.meta) if outcome.meta else {}
                        if outcome.images:
                            meta_copy["images"] = list(outcome.images)
                        meta_copy["ok"] = outcome.ok
                        tool_msg["_meta"] = meta_copy
                        session.add_message(tool_msg)

                        # Transient recovery signal (injected via hint system so history stays clean)
                        if not outcome.ok and not outcome.blocked and isinstance(raw_result, dict) and "_classification" in raw_result:
                            classification = raw_result["_classification"]
                            rec_action = classification.get("recovery_action", "")
                            if rec_action == "inject_signal":
                                err_detail = classification.get("error", "")
                                sig = (
                                    f"The tool '{item.name}' failed with a deterministic error. "
                                    f"Error: {err_detail}. Try a different approach — do NOT retry the same call."
                                )
                                self.agent.context_engine.inject_hint(session.messages, sig)
                                injected_hints.append(sig)
                            elif rec_action == "compress_context":
                                sig = (
                                    f"The tool '{item.name}' failed because the request was too large. "
                                    f"Break the request into smaller pieces or reduce the data processed."
                                )
                                self.agent.context_engine.inject_hint(session.messages, sig)
                                injected_hints.append(sig)

                        # Execution log & feedback context
                        if not outcome.ok:
                            self.agent.execution_log.append(f"Tool {item.name} FAILED: {outcome.text[:200]}")
                        else:
                            log_entry = f"Tool {item.name} SUCCEEDED"
                            if item.name in ("write_file", "read_file", "edit_file", "delete_file"):
                                fp = item.args.get("file_path") or item.args.get("path") or ""
                                if fp:
                                    log_entry += f" on `{fp}`"
                            self.agent.execution_log.append(log_entry)
                            successful_tools_this_chat += 1
                            tools_used_this_chat.append(item.name)
                            last_tool_name = item.name

                        self._feedback_handler.set_previous_action(
                            f"Called tool '{item.name}' with args: {str(item.args)[:100]}"
                        )

                        # After load_skill, dynamically register the skill's tools WITHOUT
                        # rebuilding the system prompt mid-turn (preserves KV/prefix cache
                        # and context-budget calibration).
                        if item.name == "load_skill" and outcome.ok:
                            skill_name = item.args.get("skill_name")
                            if skill_name and hasattr(self.agent, '_skill_index_entries'):
                                if skill_name in self.agent._skill_index_entries:
                                    skills_dir, _entry = self.agent._skill_index_entries[skill_name]
                                    from logicore.skills.loader import SkillLoader
                                    skill = SkillLoader.load_skill_by_index(skills_dir, skill_name)
                                    if skill:
                                        before_tools = set(self.agent.tool_executor.get_registered_tool_names())
                                        self.agent._register_skill_tools(skill)
                                        added_tools = sorted(
                                            set(self.agent.tool_executor.get_registered_tool_names()) - before_tools
                                        )
                                        if added_tools:
                                            note = f"\n\n[Skill tools now active: {', '.join(added_tools)}]"
                                            pending_ephemeral = ((pending_ephemeral + "\n") if pending_ephemeral else "") + note.strip()

                        if emitter:
                            emitter.emit(StreamEvent.create(
                                StreamEventType.TOOL_CALL_END,
                                {
                                    "name": item.name,
                                    "call_id": tc_id,
                                    "success": outcome.ok,
                                    "preview": outcome.text[:280],
                                    "iteration": recovery.steps,
                                    "blocked": outcome.blocked,
                                },
                            ))

                        args_hash = str(hash(json.dumps(item.args, sort_keys=True, default=str)))[:16] if item.args else None
                        session.add_tool_result(
                            tool_name=item.name,
                            success=outcome.ok,
                            result_summary=outcome.text[:200],
                            args_hash=args_hash,
                        )

                # Check terminal ledger / hard loop stop -> approach pivot or wrap-up
                trig_kind, trig_reason, trig_attempts = self._semantic_guard.terminal_trigger()
                if trig_kind:
                    if recovery.pivots_used < recovery.max_loop_pivots and recovery.steps + 2 <= recovery.max_steps:
                        recovery.pivots_used += 1
                        pending_ephemeral = await self._run_approach_pivot(
                            session=session,
                            session_id=session_id,
                            reason=trig_reason,
                            attempts=trig_attempts,
                            recovery=recovery,
                            state=_step_state,
                            use_reflection=recovery.loop_pivot_reflection,
                        )
                        recovery.stalled = 0
                        recovery.last_newly_blocked = 0
                        continue
                    recovery.last_outcome = record_turn_outcome(
                        _step_state, trig_kind, trig_reason, recovery.steps
                    )
                    self._clear_injected_hints(session, injected_hints)
                    return await self._wrap_up(
                        reason=trig_reason,
                        session=session,
                        session_id=session_id,
                        emitter=emitter,
                        state=_step_state,
                        files=_step_files,
                        attempts=trig_attempts,
                    )

                recovery.note_progress_after_batch(
                    ran_calls=ran_calls,
                    newly_blocked=newly_blocked,
                    progress_made=bool(self._semantic_guard.tracker.get("progress_made")),
                    batch_mutations=batch_mutations,
                    all_bookkeeping=all_bookkeeping,
                )
                if newly_blocked > 0 and pending_ephemeral is None:
                    pending_ephemeral = approach_pivot_blocked_nudge()

                # Execute AFTER_TURN hooks (end of iteration)
                after_turn_result = await self._fire_after_turn_hooks(
                    session, session_id,
                    recovery=recovery,
                    tools=all_tools,
                    successful_tools=successful_tools_this_chat,
                    tools_used=tools_used_this_chat,
                )

                if after_turn_result.action == HookAction.ABORT:
                    abort_msg = after_turn_result.metadata.get("reason", "Hook aborted turn")
                    self._clear_injected_hints(session, injected_hints)
                    if emitter:
                        emitter.emit(StreamEvent.create(StreamEventType.DONE, {"content": abort_msg}))
                    return abort_msg
                elif after_turn_result.action == HookAction.MODIFY:
                    if after_turn_result.modified_messages is not None:
                        session.messages = after_turn_result.modified_messages


            # Hard step cap exhausted -> graceful wrap-up instead of bare string
            _end_handles = self._bind_semantic_guard_context(session_id)
            _end_state = _end_handles.get("working_state")
            _end_files = _end_handles.get("file_tracker")
            recovery.last_outcome = record_turn_outcome(
                _end_state, "step_limit", "step limit reached", recovery.steps
            )
            self._clear_injected_hints(session, injected_hints)
            return await self._wrap_up(
                reason="step limit reached",
                session=session,
                session_id=session_id,
                emitter=emitter,
                state=_end_state,
                files=_end_files,
            )
        finally:
            if _emitter_token is not None:
                reset_current_emitter(_emitter_token)



    @staticmethod
    def _view_has_images(messages: List[Dict[str, Any]]) -> bool:
        """Return True if any outbound message carries image content parts."""
        for m in messages or []:
            if not isinstance(m, dict):
                continue
            content = m.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and (
                        part.get("type") in ("image_url", "image") or "image_url" in part
                    ):
                        return True
        return False

    @staticmethod
    def _strip_view_images(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Replace image parts with explicit unavailable placeholders."""
        out: List[Dict[str, Any]] = []
        for m in messages or []:
            if not isinstance(m, dict):
                out.append(m)
                continue
            msg = dict(m)
            msg.pop("_meta", None)
            content = msg.get("content")
            if isinstance(content, list):
                texts: List[str] = []
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        texts.append(part["text"])
                    elif isinstance(part, dict) and (
                        part.get("type") in ("image_url", "image") or "image_url" in part
                    ):
                        name = part.get("_image_name") or "image"
                        texts.append(
                            f"[image unavailable: {name} — "
                            "the configured model rejected vision input]"
                        )
                    elif isinstance(part, str):
                        texts.append(part)
                msg["content"] = "\n".join(texts)
            out.append(msg)
        return out

    def _active_gateway(self, messages: List[Dict[str, Any]]):
        """Route image-bearing turns to ``agent.vision_model`` when configured."""
        if not self._vision_rejected and self._view_has_images(messages):
            getter = getattr(self.agent, "get_vision_gateway", None)
            if callable(getter):
                vgw = getter()
                if vgw is not None and vgw is not self.agent.gateway:
                    return vgw
        return self.agent.gateway

    async def _call_gateway_with_vision_fallback(
        self,
        *,
        llm_messages: List[Dict[str, Any]],
        all_tools: Optional[List[Dict[str, Any]]],
        use_stream: bool,
        on_token: Any,
        on_event: Any,
        session_id: str,
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ):
        """Invoke the active gateway with capability-vs-safety 400 strip-and-retry."""
        from logicore.gateway.errors import is_image_capability_error, is_safety_error

        sent_images = self._view_has_images(llm_messages)
        gateway = self._active_gateway(llm_messages)
        emitted = {"n": 0}

        def _wrap_on_token(tok_cb):
            if tok_cb is None:
                return None

            async def _wrapped(tok: str):
                emitted["n"] += 1
                res = tok_cb(tok)
                if asyncio.iscoroutine(res):
                    await res

            return _wrapped

        async def _invoke(gw, msgs):
            fn = gw.chat_stream if use_stream else gw.chat
            extra_kw: Dict[str, Any] = {}
            if max_tokens is not None or reasoning_effort is not None:
                try:
                    sig = inspect.signature(fn)
                    params = sig.parameters
                    has_var = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                    if max_tokens is not None and (has_var or "max_tokens" in params):
                        extra_kw["max_tokens"] = max_tokens
                    if reasoning_effort is not None and (has_var or "reasoning_effort" in params):
                        extra_kw["reasoning_effort"] = reasoning_effort
                except (TypeError, ValueError):
                    logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 1605, exc_info=True)
            if use_stream:
                return await gw.chat_stream(
                    msgs, tools=all_tools, on_token=_wrap_on_token(on_token), on_event=on_event, **extra_kw
                )
            return await gw.chat(msgs, tools=all_tools, **extra_kw)

        try:
            resp = await _invoke(gateway, llm_messages)
            if sent_images and not self._vision_rejected:
                self._vision_succeeded = True
            self._record_prompt_usage(session_id, llm_messages, resp)
            return resp
        except Exception as exc:
            err_l = str(exc).lower()
            safety_hit = is_safety_error(exc) or any(
                k in err_l
                for k in ("safety screening", "content safety", "content filter", "content_filter", "policy")
            )
            capability_hit = (not safety_hit) and (
                is_image_capability_error(exc)
                or any(
                    k in err_l
                    for k in (
                        "does not support image",
                        "does not support vision",
                        "not support vision",
                        "not a multimodal",
                        "vision is not supported",
                        "images are not supported",
                        "unsupported content type",
                        "unknown content type",
                    )
                )
            )
            # Never strip after streaming tokens, never strip without images, and
            # never silently bypass a safety refusal before vision has succeeded.
            if self._vision_rejected or emitted["n"] or not sent_images:
                raise
            if not capability_hit and not (safety_hit and self._vision_succeeded):
                raise

            note_fn = getattr(self.agent.context_engine, "note_vision_event", None)
            if capability_hit:
                self._vision_rejected = True
                if callable(note_fn):
                    note_fn(session_id, "rejected_stripped", reason=err_l[:140])
                logger.warning(
                    "[ChatOrchestrator] Active endpoint rejected image input (%s); "
                    "stripping images and retrying as text-only for this session.",
                    str(exc)[:160],
                )
            else:
                if callable(note_fn):
                    note_fn(session_id, "single_request_image_stripped", reason=err_l[:140])
                logger.warning(
                    "[ChatOrchestrator] Safety filter rejected image on this request (%s); "
                    "retrying once without images without disabling vision.",
                    str(exc)[:160],
                )
            stripped = self._strip_view_images(llm_messages)
            resp = await _invoke(self.agent.gateway, stripped)
            self._record_prompt_usage(session_id, stripped, resp)
            return resp

    def _record_prompt_usage(self, session_id: str, view_messages: List[Dict[str, Any]], response: Any) -> None:
        recorder = getattr(self.agent.context_engine, "record_usage", None)
        if not callable(recorder):
            return
        usage = getattr(response, "usage", None)
        if not isinstance(usage, dict):
            return
        prompt_tokens = usage.get("prompt_tokens") or usage.get("input_tokens")
        if prompt_tokens:
            try:
                recorder(session_id, view_messages, int(prompt_tokens))
            except Exception:
                logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 1682, exc_info=True)

    def _parse_response(self, response) -> tuple[str, list, list]:
        """Parse NormalizedMessage into content, tool_calls, and provider-specific parts."""
        if isinstance(response, NormalizedMessage):
            gemini_content = response.extra.get("gemini_content") if response.extra else None
            return response.content, response.tool_calls, gemini_content
        content = getattr(response, 'content', str(response))
        tool_calls = getattr(response, 'tool_calls', [])
        return content, tool_calls, None

    async def _handle_llm_error(self, error, session, all_tools, session_id, active_callbacks):
        """Handle LLM errors with structured classification and retry logic.
        
        Uses the error classifier to determine the right recovery strategy
        for each error type, mirroring the hermes-agent's structured approach.
        """
        from logicore.tools.error_classifier import classify_tool_error, RecoveryAction
        
        classified = classify_tool_error(error, tool_name="llm_gateway")
        
        if self.debug:
            logger.warning(
                f"[ChatOrchestrator] LLM error classified: {classified.reason.value} "
                f"(recovery={classified.recovery_action.value}, retryable={classified.retryable}) "
                f"Actual error: {type(error).__name__}: {error}"
            )
        
        # Non-retryable errors: surface immediately
        if not classified.retryable or classified.recovery_action == RecoveryAction.ABORT_WITH_MESSAGE:
            error_msg = f"Error during execution: {str(error)}"
            return error_msg
        
        # Compress context errors: try to compress and retry (once per turn)
        if classified.recovery_action == RecoveryAction.COMPRESS_CONTEXT:
            if self._turn_retry_state.context_compression_attempted:
                if self.debug:
                    logger.warning("[ChatOrchestrator] Context compression already attempted this turn, aborting.")
                return f"Error during execution: {str(error)}"
            
            self._turn_retry_state.mark_context_compression()
            self._turn_retry_state.record_transition(
                TransitionReason.CONTEXT_COMPRESSED,
                detail="Context too large, attempting reactive compression"
            )
            
            if self.debug:
                logger.warning("[ChatOrchestrator] Context too large, attempting reactive compression...")
            
            try:
                compacted = False
                force_fn = getattr(self.agent.context_engine, "force_compact", None)
                if callable(force_fn):
                    compacted = bool(force_fn(session_id))
                if not compacted:
                    return f"Error during execution: {str(error)}"

                # Retry with compacted messages
                _ctx, _msgs = await self.agent.context_engine.prepare_messages(
                    session.messages, session_id=session_id
                )
                return await self.agent.gateway.chat(_msgs, tools=all_tools)
            except Exception as compress_err:
                if self.debug:
                    logger.warning(f"[ChatOrchestrator] Reactive compression retry failed: {compress_err}")
                return f"Error during execution: {str(compress_err)}"
        
        # Rate limit errors: check BACKOFF_AND_RETRY (and RETRY_SAME for compatibility)
        if classified.recovery_action in (RecoveryAction.BACKOFF_AND_RETRY, RecoveryAction.RETRY_SAME):
            if self._turn_retry_state.rate_limit_retry_attempted:
                if self.debug:
                    logger.warning("[ChatOrchestrator] Rate limit retry already attempted this turn, aborting.")
                return f"Error during execution: {str(error)}"
            
            self._turn_retry_state.mark_rate_limit_retry()
            self._turn_retry_state.record_transition(
                TransitionReason.RATE_LIMITED,
                detail="Rate limited, retrying with backoff"
            )
        
        # Transient errors: retry with exponential backoff (respecting retry budget)
        _base_delay = 1.0

        while self._turn_retry_state.can_retry():
            attempt = self._turn_retry_state.retry_count
            delay = _base_delay * (2 ** attempt)
            
            if self.debug:
                logger.warning(
                    f"[ChatOrchestrator] Transient error (attempt {attempt + 1}/{self._turn_retry_state.max_retries}). "
                    f"Retrying in {delay:.1f}s..."
                )
            
            await asyncio.sleep(delay)
            self._turn_retry_state.increment_retry()
            
            try:
                _ctx, _msgs = await self.agent.context_engine.prepare_messages(
                    session.messages, session_id=session_id
                )
                return await self.agent.gateway.chat(_msgs, tools=all_tools)
            except Exception as retry_err:
                # Check if the retry error is different (e.g., escalation to terminal)
                retry_classified = classify_tool_error(retry_err, tool_name="llm_gateway")
                if not retry_classified.retryable:
                    self._turn_retry_state.record_transition(
                        TransitionReason.INITIAL,
                        detail=f"Retry failed with non-retryable error: {retry_err}"
                    )
                    break
                if "does not support tools" in str(retry_err).lower():
                    self._turn_retry_state.record_transition(
                        TransitionReason.INITIAL,
                        detail=f"Retry failed: model does not support tools"
                    )
                    break

        return f"Error during execution: {str(error)}"

    async def _handle_empty_response(self, session, all_tools, session_id):
        """Handle empty LLM responses with continuation prompt."""
        if self.debug:
            logger.debug(f"[ChatOrchestrator] Empty response. Injecting continuation prompt...")

        # Build context-aware continuation: include last tool result if available
        last_tool_result = ""
        if self.agent.execution_log:
            last_entry = self.agent.execution_log[-1]
            last_tool_result = f"\n\nLast tool result: {last_entry}"

        continuation_prompt = (
            "The previous response was empty. You MUST take exactly one action:\n"
            "1. If the user's task is incomplete, call the next appropriate tool to continue.\n"
            "2. If all tool work is done, provide a brief summary of what was accomplished.\n"
            f"{last_tool_result}\n\n"
            "Do NOT describe what you would do — actually do it with a tool call, or provide the final summary."
        )
        session.add_message({"role": "system", "content": continuation_prompt})

        try:
            _ctx, _msgs = await self.agent.context_engine.prepare_messages(
                session.messages, session_id=session_id
            )
            continuation_response = await self.agent.gateway.chat(_msgs, tools=all_tools)
            c, tc, _ = self._parse_response(continuation_response)
            return c, tc
        except Exception as e:
            if self.debug:
                logger.warning(f"[ChatOrchestrator] Continuation failed: {e}")
            return "", []

    # === Loop detection / recovery helpers ===




    def _extract_tool_call_details(self, tc) -> tuple[str, dict, str]:
        """Extract name, args, id from a tool call.

        Accepts the nested OpenAI shape (``{"function": {...}}``) as well as
        the flat shape some providers/tools emit (``{"name": ..., "arguments":
        ...}``), so a parseable call is never dropped just because the envelope
        differs between providers.
        """
        try:
            if isinstance(tc, dict):
                func = tc.get('function')
                if isinstance(func, dict):
                    args = func.get('arguments')
                    if args is None:
                        args = tc.get('arguments', {})
                    return func.get('name') or tc.get('name'), args, tc.get('id')
                # Flat shape: {"name": ..., "arguments"/"args"/"params": {...}}
                name = tc.get('name') or tc.get('tool_name') or tc.get('tool')
                if name:
                    args = tc.get('arguments')
                    if args is None:
                        args = tc.get('args', tc.get('params', {}))
                    return name, args, tc.get('id')
                # Unreadable name — still surface the id so the caller can
                # post a matching tool reply (otherwise history dangles).
                return None, None, tc.get('id')
            else:
                func = getattr(tc, 'function', None)
                return (
                    getattr(func, 'name', None) if func else None,
                    getattr(func, 'arguments', {}) if func else {},
                    getattr(tc, 'id', None)
                )
        except Exception as e:
            logger.error(f"Failed to parse tool call: {e}")
            return None, None, getattr(tc, "id", None)

    def _build_chunk_llm_factory(self):
        """Return a thread-safe sync LLM factory bridging into ``self.agent.gateway``."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        gateway = getattr(self.agent, "gateway", None)
        if gateway is None:
            return None

        class _SyncChunkLLM:
            supports_streaming = False

            def chat(self, messages, tools=None, **kwargs):
                coro = gateway.chat(messages=messages, tools=tools)
                fut = asyncio.run_coroutine_threadsafe(coro, loop)
                resp = fut.result(timeout=180)
                if isinstance(resp, dict):
                    msg = resp.get("message") if isinstance(resp.get("message"), dict) else {}
                    content = resp.get("content") or msg.get("content") or ""
                    finish = resp.get("finish_reason")
                else:
                    msg = getattr(resp, "message", None)
                    content = (
                        msg.get("content") if isinstance(msg, dict) else getattr(resp, "content", "")
                    ) or ""
                    finish = getattr(resp, "finish_reason", None)
                return type("_ChunkReply", (), {"message": {"content": content}, "finish_reason": finish})()

        return lambda: (_SyncChunkLLM(), False)

    def _build_tool_context(
        self,
        session_id: str,
        sctx_handles: Dict[str, Any],
        *,
        cap: Optional[int] = None,
    ):
        from logicore.tools.base import ToolContext

        vision_checker = getattr(self.agent, "_is_vision_enabled", None)
        roots_getter = getattr(self.agent, "_get_skill_roots", None)
        skill_roots = roots_getter() if callable(roots_getter) else []
        return ToolContext(
            session_id=session_id,
            workspace_root=getattr(self.agent, "workspace_root", None),
            session_store=sctx_handles.get("session_store"),
            file_tracker=sctx_handles.get("file_tracker"),
            visual_memory=sctx_handles.get("visual_memory"),
            cap=cap,
            llm_factory=self._build_chunk_llm_factory(),
            extras={
                "cfg": sctx_handles.get("cfg"),
                "working_state": sctx_handles.get("working_state"),
                "step": sctx_handles.get("step", 0),
                "turn_start_seq": sctx_handles.get("turn_start_seq"),
                "skill_roots": skill_roots,
                "vision_available": (
                    (lambda _sid=session_id: bool(self.agent._is_vision_enabled(_sid)))
                    if callable(vision_checker) else (lambda: False)
                ),
                # Subprocess-scoped propagation (S-07): read by
                # tools.base.child_process_env() at spawn time; os.environ
                # itself is never mutated per-agent.
                "approval_timeout": getattr(self.agent.tool_executor, "approval_timeout", None),
                "allow_tools": set(getattr(self.agent.tool_executor, "allow_tools", set()) or set()),
                # Per-session task resolution for task tools (R-06).
                "task_manager": (
                    self.agent.get_task_manager(session_id)
                    if hasattr(self.agent, "get_task_manager") else None
                ),
                "task_tool_context": (
                    self.agent._task_tool_contexts.get(session_id)
                    if hasattr(self.agent, "_task_tool_contexts") else None
                ),
            },
        )

    async def _invoke_tool_with_context(
        self,
        name: str,
        args: Dict[str, Any],
        session,
        session_id: str,
        callbacks: Dict[str, Callable],
        local_result_cache: Dict[str, Dict[str, Any]],
        *,
        handles: Optional[Dict[str, Any]] = None,
        cap: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Execute a tool under an isolated per-call ``ToolContext`` (safe for parallel batches)."""
        norm_args = self.agent._normalize_tool_paths(session, name, args)
        if callbacks.get("on_tool_start"):
            await self._fire_callback(callbacks["on_tool_start"], session_id, name, norm_args)

        from logicore.tools.base import reset_tool_context, set_tool_context

        sctx_handles = handles
        if sctx_handles is None:
            ctx_getter = getattr(self.agent.context_engine, "get_session_context", None)
            sctx_handles = ctx_getter(session_id) if callable(ctx_getter) else {}
        tool_ctx = self._build_tool_context(session_id, sctx_handles, cap=cap)
        ctx_token = set_tool_context(tool_ctx)
        try:
            return await self.agent.tool_executor.execute(
                name, norm_args, session_id, local_result_cache
            )
        finally:
            reset_tool_context(ctx_token)

    async def _execute_single_tool(self, name, args, tc_id, session, session_id, callbacks, local_result_cache):
        """Execute a single tool call and return result."""
        # Parse arguments
        args, parse_error = self.agent.tool_executor.parse_tool_arguments(name, args)
        args = self.agent._normalize_tool_paths(session, name, args)

        if parse_error:
            result = self.agent.tool_executor.normalize_tool_result(name, {"success": False, "error": parse_error})
            if callbacks.get("on_tool_end"):
                await self._fire_callback(callbacks["on_tool_end"], session_id, name, result)

            tool_msg = {"role": "tool", "name": name, "content": self.agent._serialize_tool_result_for_model(name, result, session_id=session_id)}
            if tc_id:
                tool_msg["tool_call_id"] = tc_id
            session.add_message(tool_msg)
            return result

        # Fire on_tool_start
        if callbacks.get("on_tool_start"):
            await self._fire_callback(callbacks["on_tool_start"], session_id, name, args)

        # Execute with request-scoped ToolContext bound (async + daemon-thread safe)
        from logicore.tools.base import reset_tool_context, set_tool_context

        _ctx_getter = getattr(self.agent.context_engine, "get_session_context", None)
        _sctx_handles = _ctx_getter(session_id) if callable(_ctx_getter) else {}
        _tool_ctx = self._build_tool_context(session_id, _sctx_handles)
        _ctx_token = set_tool_context(_tool_ctx)
        try:
            result = await self.agent.tool_executor.execute(
                name, args, session_id, local_result_cache
            )
        finally:
            reset_tool_context(_ctx_token)

        # Fire on_tool_end
        if callbacks.get("on_tool_end"):
            await self._fire_callback(callbacks["on_tool_end"], session_id, name, result)

        # Update directory context
        self.agent._update_tool_directory_context(session, name, args, result)

        # Add to session (preserve structured meta/images sidecars for P1/P2 context & vision)
        tool_msg = {
            "role": "tool",
            "name": name,
            "content": self.agent._serialize_tool_result_for_model(name, result, session_id=session_id)
        }
        if tc_id:
            tool_msg["tool_call_id"] = tc_id
        if isinstance(result, dict):
            _meta_copy = dict(result["meta"]) if isinstance(result.get("meta"), dict) else {}
            if result.get("images"):
                _meta_copy["images"] = list(result["images"])
            if "success" in result:
                _meta_copy.setdefault("ok", bool(result.get("success")))
            if _meta_copy:
                tool_msg["_meta"] = _meta_copy
        session.add_message(tool_msg)

        is_error = not bool(result.get("success", True))

        # Inject recovery signals based on error classification.
        # When a tool fails with a specific recovery action, inject a message
        # that helps the LLM understand what went wrong and how to self-correct.
        if is_error and "_classification" in result:
            classification = result["_classification"]
            recovery_action = classification.get("recovery_action", "")
            
            if recovery_action == "inject_signal":
                # Tool/validation errors: inject a signal telling the LLM to change approach
                error_msg = classification.get("error", "")
                signal = (
                    f"The tool '{name}' failed with a deterministic error. "
                    f"Error: {error_msg}. "
                    f"Try a different approach — do NOT retry the same call."
                )
                session.add_message({"role": "system", "content": signal})
            
            elif recovery_action == "compress_context":
                # Context/payload too large: signal that context needs compression
                signal = (
                    f"The tool '{name}' failed because the request was too large. "
                    f"Consider breaking the request into smaller pieces or "
                    f"reducing the amount of data being processed."
                )
                session.add_message({"role": "system", "content": signal})

        # Log with details for better execution summary
        if is_error:
            error_msg = result.get('error', 'Unknown error')
            self.agent.execution_log.append(f"Tool {name} FAILED: {error_msg}")
        else:
            # Capture key details from tool call for execution summary
            log_entry = f"Tool {name} SUCCEEDED"
            # Add file paths for file operations
            if name in ("write_file", "read_file", "edit_file", "delete_file"):
                file_path = args.get("file_path", "")
                if file_path:
                    log_entry += f" on `{file_path}`"
            elif name == "bash":
                purpose = args.get("purpose", "")
                if purpose:
                    log_entry += f": {purpose}"
            self.agent.execution_log.append(log_entry)

        # After load_skill, dynamically register the skill's tools WITHOUT rebuilding
        # the system prompt mid-turn (preserves KV/prefix cache & budget calibration).
        if name == "load_skill" and not is_error:
            skill_name = args.get("skill_name")
            if skill_name and hasattr(self.agent, '_skill_index_entries'):
                if skill_name in self.agent._skill_index_entries:
                    skills_dir, entry = self.agent._skill_index_entries[skill_name]
                    from logicore.skills.loader import SkillLoader
                    skill = SkillLoader.load_skill_by_index(skills_dir, skill_name)
                    if skill:
                        before_tools = set(self.agent.tool_executor.get_registered_tool_names())
                        self.agent._register_skill_tools(skill)
                        added_tools = sorted(
                            set(self.agent.tool_executor.get_registered_tool_names()) - before_tools
                        )
                        if added_tools:
                            session.add_message({
                                "role": "system",
                                "content": f"[Skill tools now active: {', '.join(added_tools)}]",
                            })

        return result

    async def _fire_callback(self, callback, *args):
        """Fire a callback (sync or async)."""
        if inspect.iscoroutinefunction(callback):
            await callback(*args)
        else:
            callback(*args)

    # =========================================================================
    # M9: HALLUCINATION CHECK — dynamic, not rule-based
    # =========================================================================
    _COMPLETION_CLAIMS = re.compile(
        r"\b(completed?|fixed?|resolved?|created?|updated?|deleted?|installed?|configured?|set up|deployed?|migrated?|done|success|finished|saved|written|applied)\b",
        re.IGNORECASE,
    )
    # Matches actual execution log format: "Tool X SUCCEEDED" / "Tool X FAILED: ..."
    _TOOL_SUCCEEDED_RE = re.compile(r"^Tool (\S+) SUCCEEDED$")
    _TOOL_FAILED_RE = re.compile(r"^Tool (\S+) FAILED:")

    def _check_response_hallucination(
        self, response: str, execution_log: list, successful_tools_this_chat: int
    ) -> Optional[str]:
        """Compare response claims against actual tool execution results.

        Returns a warning string if the response claims success but tools
        actually failed, or claims work was done but no tools were called.
        This is *dynamic* — it checks real execution history, not static rules.
        """
        if not response or not response.strip():
            return None

        claims = self._COMPLETION_CLAIMS.findall(response)
        if not claims:
            return None

        # Collect tool execution outcomes from the log
        tool_outcomes: Dict[str, str] = {}
        for entry in execution_log:
            if not isinstance(entry, str):
                continue
            # Match actual log format: "Tool X SUCCEEDED" / "Tool X FAILED: ..."
            m_suc = self._TOOL_SUCCEEDED_RE.match(entry)
            m_fail = self._TOOL_FAILED_RE.match(entry)
            if m_suc:
                tool_outcomes[m_suc.group(1)] = "succeeded"
            elif m_fail:
                tool_outcomes[m_fail.group(1)] = "failed"

        failed_tools = [t for t, s in tool_outcomes.items() if s.upper() in ("ERROR", "FAILED")]
        succeeded_tools = [t for t, s in tool_outcomes.items() if s.upper() in ("COMPLETED", "SUCCEEDED")]

        # Case 1: Response claims success but ALL tools failed
        if failed_tools and not succeeded_tools and successful_tools_this_chat == 0:
            return (
                f"Your response claims work was done, but every tool call "
                f"failed ({', '.join(failed_tools[:3])}). "
                f"Either retry with a different approach or explain what went wrong."
            )

        # Case 2: Response claims specific tool success but that tool actually failed
        mentioned_tool_claims = re.findall(
            r"(?:used|called|executed|ran)\s+(\w+)", response, re.IGNORECASE
        )
        for tool_name in mentioned_tool_claims:
            if tool_name.lower() in {t.lower() for t in failed_tools}:
                return (
                    f"Your response mentions successfully using '{tool_name}', "
                    f"but that tool actually failed. Correct your response or retry."
                )

        # Case 3: No tools called but response claims completion
        if successful_tools_this_chat == 0 and len(claims) >= 2:
            return (
                "You are claiming multiple things were completed, but no tools "
                "were executed this turn. Either run the tools or remove the claims."
            )

        return None

    async def _fire_after_turn_hooks(self, session, session_id, *, recovery=None, tools=None,
                                     successful_tools=0, tools_used=None):
        """Execute AFTER_TURN hooks once for the current turn.

        Shared by the per-iteration loop-end path and the no-tool final
        response path (which returns before the loop reaches its own
        AFTER_TURN block). Hook failures are isolated by HookSystem itself
        (fail_fast=False), so this never breaks the turn.
        """
        task_summary = {}
        if hasattr(self.agent, '_task_manager') and self.agent._task_manager:
            try:
                task_summary = self.agent._task_manager.get_task_summary()
            except Exception:
                logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 2206, exc_info=True)

        after_turn_ctx = HookContext(
            hook_point=HookPoint.AFTER_TURN,
            messages=session.messages,
            tools=tools or [],
            session_id=session_id,
            turn_number=self._turn_number,
            metadata={
                "iteration": getattr(recovery, "steps", 0),
                "successful_tools": successful_tools,
                "tools_used": tools_used or [],
                "task_summary": task_summary,
            }
        )
        return await self._hook_system.execute(HookPoint.AFTER_TURN, after_turn_ctx)

    async def _finalize_response(self, content, session, session_id, active_callbacks, text_for_reminder, successful_tools_this_chat, emitter=None):
        """Handle final response (no tool calls)."""
        # === AUTO-COMPLETION SAFETY NET ===
        # Passive cleanup, NOT a routing decision. If there are still tasks left
        # in_progress when the agent finishes and its summary clearly states the
        # work is done, auto-complete them so nothing is stuck forever. This does
        # not force planning - the LLM decides that via the system prompt.
        if self._has_open_tasks():
            orphaned = self._get_orphaned_tasks(session_id)
            if orphaned:
                if self._agent_summary_implies_completion(content):
                    for tid in orphaned:
                        try:
                            self.agent._task_manager.complete_task(tid)
                            if self.debug:
                                logger.debug(f"[ChatOrchestrator] Auto-completed orphaned task {tid}")
                        except Exception:
                            logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 2240, exc_info=True)
                else:
                    # Summary does NOT imply completion — auto-fail abandoned tasks
                    # so they don't stay stuck in_progress forever.
                    for tid in orphaned:
                        try:
                            self.agent._task_manager.fail_task(tid, reason="Session ended without completing task")
                            if self.debug:
                                logger.debug(f"[ChatOrchestrator] Auto-failed abandoned task {tid}")
                        except Exception:
                            logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 2250, exc_info=True)
                    logger.warning(
                        f"[ChatOrchestrator] {len(orphaned)} task(s) abandoned at finalize (auto-failed): {orphaned}"
                    )

        # Reminder verification
        if (
            self.agent._is_reminder_like_request(text_for_reminder)
            and successful_tools_this_chat == 0
            and self.agent._has_unverified_reminder_claim(content)
        ):
            content = (
                "I can't trigger a real timed reminder inside this chat unless an approved tool runs successfully. "
                "If you want, I can help set one up using an approved scheduler command or provide a local reminder script."
            )

        # Empty response synthesis
        if (not content or content.strip() == "") and self.agent.execution_log and len(self.agent.execution_log) > 3:
            content = await self._synthesize_findings(session, session_id)

        if not content or content.strip() == "":
            content = self.agent._generate_execution_summary()

        self.agent.execution_log.append(f"Task completed. Final response: {content[:200]}...")

        if active_callbacks.get("on_final_message"):
            active_callbacks["on_final_message"](session_id, content)

        return content

    async def _synthesize_findings(self, session, session_id):
        """Synthesize findings from execution log when LLM gives empty response."""
        try:
            synthesis_prompt = (
                "You have completed exploring the codebase. Based on your execution history below, "
                "provide a comprehensive summary of your findings.\n\n"
                f"Execution History:\n" + "\n".join(self.agent.execution_log[-30:])
            )
            session.add_message({"role": "user", "content": synthesis_prompt})
            _ctx, _msgs = await self.agent.context_engine.prepare_messages(
                session.messages, session_id=session_id
            )
            response = await self.agent.gateway.chat(_msgs, tools=None)
            content, _, _ = self._parse_response(response)
            return content
        except Exception as e:
            if self.debug:
                logger.error(f"[ChatOrchestrator] Synthesis failed: {e}")
            return self.agent._generate_execution_summary()

    async def _record_telemetry(self, session_id, llm_start_time, response, tool_calls, emitter):
        """Record telemetry from a single LLM call.

        Always accumulates in memory. DB persistence only if session row exists
        (final _persist_session handles the definitive write). The pricing
        lookup is offloaded via asyncio.to_thread: cold-cache endpoint
        fetches in pricing.py must never block the event loop (R-15).
        """
        try:
            from logicore.telemetry.canonical import normalize_usage
            from logicore.telemetry.pricing import estimate_usage_cost

            llm_end_time = time.time()
            duration_ms = (llm_end_time - llm_start_time) * 1000

            raw_usage = getattr(response, "usage", None)
            provider_name = getattr(self.agent.provider, "provider_name", "unknown")

            api_mode = getattr(response, "api_mode", None) or getattr(self.agent.provider, "api_mode", None)
            canonical = normalize_usage(raw_usage, provider=provider_name, api_mode=api_mode)

            # Auto-prefix-cache estimation for Ollama and Gemini:
            # Both providers do transparent prefix caching.
            #
            # Ollama: prompt_tokens INCREASES between turns (reports total
            # prompt including cached prefix). Estimated cache = previous turn.
            #
            # Gemini: prompt_tokens DECREASES between turns (reports only
            # uncached portion). Estimated cache = previous - current.
            if provider_name in ("ollama", "gemini") and raw_usage:
                prompt_tokens = 0
                if isinstance(raw_usage, dict):
                    prompt_tokens = raw_usage.get("prompt_tokens", 0)
                else:
                    prompt_tokens = getattr(raw_usage, "prompt_tokens", 0) or 0

                if prompt_tokens > 0:
                    prev_key = f"_prefix_cache_prev_{session_id}"
                    prev_prompt = getattr(self.agent, "_prefix_cache_tracker", {}).get(prev_key, 0)

                    if prev_prompt > 0:
                        from logicore.telemetry.canonical import CanonicalUsage
                        if provider_name == "ollama" and prompt_tokens > prev_prompt:
                            # Ollama: total grew → new = current - prev, cached = prev
                            canonical = CanonicalUsage(
                                input_tokens=prompt_tokens - prev_prompt,
                                output_tokens=canonical.output_tokens,
                                cache_read_tokens=prev_prompt,
                                cache_write_tokens=canonical.cache_write_tokens,
                                reasoning_tokens=canonical.reasoning_tokens,
                            )
                        elif provider_name == "gemini" and prompt_tokens < prev_prompt:
                            # Gemini: total shrank → only uncached portion shown
                            canonical = CanonicalUsage(
                                input_tokens=prompt_tokens,
                                output_tokens=canonical.output_tokens,
                                cache_read_tokens=prev_prompt - prompt_tokens,
                                cache_write_tokens=canonical.cache_write_tokens,
                                reasoning_tokens=canonical.reasoning_tokens,
                            )

                    # Store for next turn
                    if not hasattr(self.agent, "_prefix_cache_tracker"):
                        self.agent._prefix_cache_tracker = {}
                    self.agent._prefix_cache_tracker[prev_key] = prompt_tokens

            self.agent.session_input_tokens += canonical.input_tokens
            self.agent.session_output_tokens += canonical.output_tokens
            self.agent.session_cache_read_tokens += canonical.cache_read_tokens
            self.agent.session_cache_write_tokens += canonical.cache_write_tokens
            self.agent.session_reasoning_tokens += canonical.reasoning_tokens
            self.agent.session_api_calls += 1

            base_url = getattr(self.agent.provider, "base_url", None)
            api_key = getattr(self.agent.provider, "api_key", None)
            cost = None
            if self.agent.telemetry_enabled or self.debug:
                cost = await asyncio.to_thread(
                    estimate_usage_cost,
                    self.agent.model_name, canonical,
                    provider=provider_name, base_url=base_url, api_key=api_key,
                )
            else:
                from logicore.telemetry.pricing import CostResult
                cost = CostResult(amount_usd=None, status="unknown", source="none", label="unknown")

            cost_amount = float(cost.amount_usd or 0)
            self.agent.session_estimated_cost_usd += cost_amount
            self.agent.session_cost_status = cost.status
            self.agent.session_cost_source = cost.source

            # Track authoritative per-session totals (persisted via upsert_telemetry
            # in Agent._persist_session to eliminate quadratic double-counting).
            if not hasattr(self.agent, "_session_usage") or self.agent._session_usage is None:
                self.agent._session_usage = {}
            su = self.agent._session_usage.setdefault(session_id, {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "reasoning_tokens": 0,
                "tool_calls": 0,
                "api_calls": 0,
                "estimated_cost_usd": 0.0,
                "cost_status": "unknown",
            })
            su["input_tokens"] += canonical.input_tokens
            su["output_tokens"] += canonical.output_tokens
            su["cache_read_tokens"] += canonical.cache_read_tokens
            su["cache_write_tokens"] += canonical.cache_write_tokens
            su["reasoning_tokens"] += canonical.reasoning_tokens
            su["tool_calls"] += len(tool_calls) if tool_calls else 0
            su["api_calls"] += 1
            su["estimated_cost_usd"] += cost_amount
            if cost.status == "actual" or (cost.status == "estimated" and su["cost_status"] != "actual"):
                su["cost_status"] = cost.status

            if self.agent.telemetry_enabled or self.debug:
                logger.info(
                    f"[Telemetry] in={canonical.input_tokens} out={canonical.output_tokens} "
                    f"cache_r={canonical.cache_read_tokens} cache_w={canonical.cache_write_tokens} "
                    f"reasoning={canonical.reasoning_tokens} total={canonical.total_tokens} "
                    f"cost={cost.label} session_total_in={self.agent.session_input_tokens} "
                    f"session_total_out={self.agent.session_output_tokens} "
                    f"session_api_calls={self.agent.session_api_calls}"
                )

            if self.agent.telemetry_enabled and hasattr(self.agent, "telemetry_tracker") and self.agent.telemetry_tracker:
                self.agent.telemetry_tracker.record_request(
                    session_id=session_id,
                    input_tokens=canonical.input_tokens,
                    output_tokens=canonical.output_tokens,
                    model=self.agent.model_name,
                    provider=provider_name,
                    duration_ms=duration_ms,
                    tool_calls=len(tool_calls) if tool_calls else 0,
                )

            if self.agent.telemetry_enabled and emitter:
                try:
                    from logicore.stream.events import StreamEvent, StreamEventType
                    emitter.emit(StreamEvent.create(StreamEventType.USAGE, {
                        "input_tokens": canonical.input_tokens,
                        "output_tokens": canonical.output_tokens,
                        "cache_read_tokens": canonical.cache_read_tokens,
                        "cache_write_tokens": canonical.cache_write_tokens,
                        "reasoning_tokens": canonical.reasoning_tokens,
                        "total_tokens": canonical.total_tokens,
                        "api_calls": su["api_calls"],
                        "estimated_cost_usd": su["estimated_cost_usd"],
                        "cost_status": cost.status,
                        "session_id": session_id,
                    }))
                except Exception:
                    logger.debug("Ignored exception in logicore/agent/chat_orchestrator.py:%d", 2454, exc_info=True)

        except Exception as e:
            if self.debug:
                logger.error(f"[ChatOrchestrator] Telemetry error: {e}")
