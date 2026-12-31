"""ContextEngineAdapter facade over ExperimentContextAdapter."""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

from typing import Any, Dict, List, Optional


class ContextEngineAdapter:
    """Facade routing Agent context operations to ExperimentContextAdapter."""

    def __init__(self, agent, legacy_engine=None, policy=None, mode: str = "experiment"):
        self.agent = agent
        self._legacy = legacy_engine
        try:
            from logicore.runtime.context.policy import ContextV2Policy
            rp = getattr(agent, "context_resolved_policy", None)
            self.policy = policy or getattr(rp, "policy", None) or ContextV2Policy()
        except Exception:
            self.policy = policy
        self.mode = mode or getattr(agent, "context_mode", "experiment")
        from logicore.runtime.context.token_estimator import TokenEstimator
        self.token_estimator = TokenEstimator()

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
        exp.on_compaction = self.__dict__.get("_compaction_callback")
        return exp

    def set_compaction_callback(self, callback) -> None:
        """Register the session-compaction callback (e.g. PersistentMemory flush).

        Stored here and forwarded to the lazily-created experiment adapter;
        applied on every _get_experiment_adapter() call so late registration
        and detach (callback=None) both take effect.
        """
        self.__dict__["_compaction_callback"] = callback
        exp = self.__dict__.get("_experiment_adapter")
        if exp is not None:
            exp.on_compaction = callback

    def set_tool_schemas(self, schemas) -> None:
        """Forward tool schemas to the experiment adapter (orchestrator hook, guarded there)."""
        if self.mode == "experiment":
            try:
                self._get_experiment_adapter().set_tool_schemas(schemas)
            except Exception:
                logger.debug("Ignored exception in logicore/runtime/context/compat.py:%d", 66, exc_info=True)

    async def prepare_messages(self, messages, session_id="default"):
        if self.mode == "experiment":
            return await self._get_experiment_adapter().prepare_messages(messages, session_id=session_id)
        legacy = getattr(self, "_legacy", None)
        if legacy is not None and hasattr(legacy, "prepare_messages"):
            return await legacy.prepare_messages(messages, session_id=session_id)
        return (None, list(messages))

    def remove_hint(self, messages, hint):
        if self.mode == "experiment":
            return self._get_experiment_adapter().remove_hint(messages, hint)
        return messages

    def inject_hint(self, messages, message):
        if self.mode == "experiment":
            return self._get_experiment_adapter().inject_hint(messages, message)
        return messages

    def get_budget_status(self):
        legacy = getattr(self, "_legacy", None)
        if legacy is not None and hasattr(legacy, "get_budget_status"):
            return legacy.get_budget_status()
        return None

    def sync_policy(self, policy: Any) -> None:
        if self.mode == "experiment":
            exp = self.__dict__.get("_experiment_adapter")
            if exp is not None and hasattr(exp, "sync_policy"):
                exp.sync_policy(policy)

    def memory_snapshot(self, session_id: str = "default") -> Dict[str, Any]:
        if self.mode == "experiment":
            exp = self.__dict__.get("_experiment_adapter")
            if exp is not None and hasattr(exp, "memory_snapshot"):
                return exp.memory_snapshot(session_id=session_id)
        return {}

    def bind_session_messages(self, session_id: str, messages) -> None:
        if self.mode == "experiment":
            self._get_experiment_adapter().bind_session_messages(session_id, messages)

    def delete_session(self, session_id: str) -> None:
        exp = self.__dict__.get("_experiment_adapter")
        if exp is not None and callable(getattr(exp, "delete_session", None)):
            exp.delete_session(session_id)

    def agent_vision_enabled(self, session_id: Optional[str] = None) -> bool:
        if self.mode == "experiment":
            return bool(self._get_experiment_adapter().agent_vision_enabled(session_id=session_id))
        provider = getattr(self.agent, "provider", None)
        if provider is None:
            return False
        try:
            from logicore.providers.base import ProviderCapability
            return bool(provider.supports(ProviderCapability.VISION))
        except Exception:
            return False

    def get_session_context(self, session_id: str = "default") -> Dict[str, Any]:
        if self.mode == "experiment":
            return self._get_experiment_adapter().get_session_context(session_id=session_id)
        return {}

    def force_compact(self, session_id: str = "default") -> bool:
        if self.mode == "experiment":
            return bool(self._get_experiment_adapter().force_compact(session_id=session_id))
        return False

    def record_usage(self, session_id: str, view_messages: List[Dict[str, Any]], actual_prompt_tokens: int) -> None:
        if self.mode == "experiment":
            self._get_experiment_adapter().record_usage(session_id, view_messages, actual_prompt_tokens)

    def note_vision_event(self, session_id: str, action: str, **details: Any) -> None:
        if self.mode == "experiment":
            self._get_experiment_adapter().note_vision_event(session_id, action, **details)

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
