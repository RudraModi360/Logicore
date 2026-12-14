"""Compatibility shims for AgentSession/Gateway integration (S11).

These adapters translate legacy inputs into the durable write surface on
``ContextStore`` without changing any legacy behavior.  They are called only
when a caller opts in through ``context_services``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from logicore.runtime.context.store import ContextStore


class ContextOwnershipAdapter:
    """Drop-in shim between legacy session messaging and the durable store."""

    def __init__(self, store: Optional[ContextStore] = None) -> None:
        self.store = store or ContextStore()

    def begin_turn(self, user_text: str) -> str:
        return self.store.begin_turn(user_text)

    def close_turn(self) -> None:
        return None

    def append_user(self, content: Any, *, meta: Optional[Dict[str, Any]] = None) -> str:
        return self.store.append_user(content, meta=meta)

    def append_assistant(self, content: Any, *, tool_calls: Optional[List[Dict[str, Any]]] = None, meta: Optional[Dict[str, Any]] = None) -> str:
        return self.store.append_assistant(content, tool_calls=tool_calls, meta=meta)

    def append_tool_result(self, name: str, args: Any, payload: Any, *, ok: bool, meta: Optional[Dict[str, Any]] = None) -> str:
        return self.store.append_tool_result(name, args, payload, ok=ok, meta=meta)

    def messages(self) -> List[Dict[str, Any]]:
        return self.store.messages()


class ContextEngineAdapter:
    """Migration bridge from the new v2 ContextEngine to legacy call sites."""

    def __init__(self, agent, legacy_engine=None, policy=None, mode: str = "off"):
        self.agent = agent
        self._legacy = legacy_engine
        try:
            from logicore.runtime.context.policy import ContextV2Policy
            rp = getattr(agent, "context_resolved_policy", None)
            self.policy = policy or getattr(rp, "policy", None) or ContextV2Policy()
        except Exception:
            self.policy = policy
        self.mode = mode or getattr(agent, "context_mode", "off")
        from logicore.runtime.context.token_estimator import TokenEstimator
        self.token_estimator = TokenEstimator()
        self._store = getattr(agent, "context_store", None)

    @property
    def prompt_assembler(self):
        return getattr(self._legacy, "prompt_assembler", None) if self._legacy else None

    def distill_tool_result(self, tool_name, result, reused, session_id="default"):
        legacy = getattr(self, "_legacy", None)
        if legacy and hasattr(legacy, "distill_tool_result"):
            return legacy.distill_tool_result(tool_name, result, reused, session_id=session_id)
        return str(result)

    def _get_experiment_adapter(self):
        exp = self.__dict__.get("_experiment_adapter")
        if exp is None:
            from logicore.runtime.context.experiment_adapter import ExperimentContextAdapter

            exp = ExperimentContextAdapter(
                agent=self.agent, legacy_engine=self._legacy, policy=self.policy, mode="experiment"
            )
            self.__dict__["_experiment_adapter"] = exp
        exp.policy = self.policy
        exp.mode = "experiment"
        return exp

    def set_tool_schemas(self, schemas) -> None:
        """Forward tool schemas to the experiment adapter (orchestrator hook, guarded there)."""
        if self.mode == "experiment":
            try:
                self._get_experiment_adapter().set_tool_schemas(schemas)
            except Exception:
                pass

    async def prepare_messages(self, messages, session_id="default"):
        if self.mode == "experiment":
            return await self._get_experiment_adapter().prepare_messages(messages, session_id=session_id)
        if self.mode != "new_active":
            legacy = getattr(self, "_legacy", None)
            if legacy is not None and hasattr(legacy, "prepare_messages"):
                return await legacy.prepare_messages(messages, session_id=session_id)
            return (None, list(messages))
        # New path (best-effort): if it fails, fall back to legacy safely
        try:
            from logicore.runtime.context.engine import ContextEngine
            from logicore.runtime.context.policy import ContextV2Policy
            from logicore.runtime.context.store import ContextStore

            store = ContextStore()
            system_prompt = None
            conv = []
            for m in messages or []:
                role = str(m.get("role") or "")
                content = m.get("content")
                if role == "system":
                    # capture first system prompt
                    if system_prompt is None and content:
                        system_prompt = str(content)
                    continue
                if role == "user":
                    store.append_user(content)
                elif role == "assistant":
                    store.append_assistant(content, tool_calls=m.get("tool_calls"))
                elif role == "tool":
                    store.append_tool_result(m.get("name") or "tool", m.get("tool_call_id") or {}, content, ok=m.get("ok", True))
                conv.append(m)
            policy = self.policy if self.policy is not None else ContextV2Policy()
            if system_prompt is not None:
                pass
            engine = ContextEngine(store=store, policy=policy, mode="active", events=None, token_counter=self.token_estimator)
            # ingest telemetry: keep current mode semantics
            view, budget = await self._prepare_async(engine, system_prompt)
            if not view:
                raise RuntimeError("empty v2 view")
            return (None, view)
        except Exception:
            legacy = getattr(self, "_legacy", None)
            if legacy is not None and hasattr(legacy, "prepare_messages"):
                return await legacy.prepare_messages(messages, session_id=session_id)
            return (None, list(messages))

    async def _prepare_async(self, engine, system_prompt):
        from logicore.runtime.context.store import ContextStore
        view, budget = engine.prepare(
            tools=None,
            ephemeral=None,
            legacy_messages=None,
            system_prompt=system_prompt,
        )
        # Note: engine.prepare currently does NOT take system_prompt; keep compatibility here
        return view, budget

    def remove_hint(self, messages, hint):
        if self.mode == "experiment":
            return self._get_experiment_adapter().remove_hint(messages, hint)
        # Typed instructions are the canonical hint replacement.
        return messages

    def inject_hint(self, messages, message):
        if self.mode == "experiment":
            return self._get_experiment_adapter().inject_hint(messages, message)
        # Legacy hint injection is retired in favor of typed instructions.
        text_hint = message if isinstance(message, str) else str(message.get("content") or message)
        try:
            self.agent.context_store.add_instruction(kind="other", text=text_hint, priority=int(message.get("priority") if isinstance(message, dict) else 0) or 0)
        except Exception:
            pass
        return messages

    def get_budget_status(self):
        legacy = getattr(self, "_legacy", None)
        if legacy is not None and hasattr(legacy, "get_budget_status"):
            return legacy.get_budget_status()
        return None

    def _parse_response(self, response):
        # delegation if legacy has parse helper; else minimal NormalizedMessage extraction
        from logicore.gateway.gateway import NormalizedMessage
        content = getattr(response, "content", None)
        tool_calls = getattr(response, "tool_calls", None)
        return content, tool_calls

    # Attr lookups general delegation
    def __getattr__(self, name):
        legacy = self.__dict__.get("_legacy", None)
        if legacy is not None and hasattr(legacy, name):
            return getattr(legacy, name)
        raise AttributeError(name)
