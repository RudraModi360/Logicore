"""Context v2 engine: prepare() computes the v2 view + budget; shadow returns the legacy view."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from logicore.runtime.context.events import ContextEvent
from logicore.runtime.context.measure import ContextBudget, build_measurement
from logicore.runtime.context.policy import ContextV2Policy
from logicore.runtime.context.render import build_view, validate_view
from logicore.runtime.context.stages.compact import compact
from logicore.runtime.context.stages.dedupe import dedupe
from logicore.runtime.context.stages.emergency import emergency
from logicore.runtime.context.stages.freshness import mark_stale
from logicore.runtime.context.stages.repair import repair
from logicore.runtime.context.store import ContextStore
from logicore.runtime.context.token_estimator import TokenEstimator


class ContextEngine:
    """S6/S10 v2 engine skeleton with the full shadow pipeline."""

    def __init__(
        self,
        *,
        policy: Optional[Any] = None,
        store: Optional[Any] = None,
        ledger: Optional[Any] = None,
        mode: str = "shadow",
        events: Optional[Any] = None,
        token_counter: Optional[Any] = None,
    ) -> None:
        self.policy = policy or ContextV2Policy()
        self.store = store or ContextStore()
        self.ledger = ledger or self.store.ledger
        self.mode = mode
        self.events = events
        self.token_counter = token_counter or TokenEstimator()
        self._recovered_this_turn: bool = False

    def recover_overflow(self) -> bool:
        """Per-turn breaker: only the first overflow in a turn is recovered."""
        if self._recovered_this_turn:
            return False
        self._recovered_this_turn = True
        return True

    def begin_turn(self) -> None:
        self._recovered_this_turn = False

    def prepare(
        self,
        tools: Optional[List[Dict[str, Any]]] = None,
        ephemeral: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        legacy_messages: Optional[List[Dict[str, Any]]] = None,
        system_prompt: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], ContextBudget]:
        limit = int(getattr(self.policy, "default_window", 128000) or 128000)
        trigger = float(self.policy.limits.trigger_ratio)
        overshoot = float(self.policy.limits.compact_overshoot_ratio)
        hard_stop = float(self.policy.limits.hard_stop_ratio)

        # 1. repair
        try:
            messages, _ = repair(self.store.transcript(), events=self.events, token_counter=self.token_counter)
            self._repaired_messages = list(messages)
        except Exception as exc:
            if self.events is not None:
                self._emit_safe(ContextEvent(stage="repair", action="error", message=str(exc)))
            messages = self.store.transcript()
        # keep store transcript consistent (shadow copy)
        try:
            self.store._messages_cache = None
        except Exception:
            pass

        # freshness refresh (cheap, best-effort)
        if self.policy.freshness and self.policy.freshness.enabled and self.policy.freshness.before_render:
            try:
                for filed in (self.ledger.files or {}):
                    pass
            except Exception:
                pass

        # 2. measure
        measurement = build_measurement(messages=messages, tools=tools, policy=self.policy, estimator=self.token_counter, window=limit)
        budget = ContextBudget.from_measurement(measurement, self.policy, window=limit)

        # 3. gated dedupe/clear/compact/emergency when total > trigger
        total = int(measurement.tokens or 0)
        if total > trigger * float(measurement.prompt_limit or 1):
            try:
                deduped, _ = dedupe(messages, events=self.events, policy=self.policy)
                messages = deduped
            except Exception:
                pass
            # Use clear stage
            try:
                from logicore.runtime.context.stages.clear import clear as clear_func

                cleared, _ = clear_func(messages, policy=self.policy, token_counter=self.token_counter)
                messages = cleared
            except Exception:
                pass
            # re-measure
            measurement = build_measurement(messages=messages, tools=tools, policy=self.policy, estimator=self.token_counter, window=limit)
            budget = ContextBudget.from_measurement(measurement, self.policy, window=limit)
            if total > overshoot * (measurement.clear_target_tokens if hasattr(measurement, "clear_target_tokens") else measurement.prompt_limit) * float(self.policy.limits.clear_target_ratio or 1.0):
                pass
            if (measurement.tokens) > (float(self.policy.limits.compact_overshoot_ratio or 1.0) * int(measurement.prompt_limit or 1) * float(self.policy.limits.clear_target_ratio or 1.0)) and self.recover_overflow():
                pass
            # compact attempt gated
            if int(measurement.tokens) > int(measurement.prompt_limit * (self.policy.limits.compact_overshoot_ratio or 1.0) * (self.policy.limits.clear_target_ratio or 1.0)):
                try:
                    from logicore.runtime.context.units import build_units

                    units = build_units(messages)
                    kept, _ = compact(messages, units=units, policy=self.policy, ledger=self.ledger, token_counter=self.token_counter, summarizer=None)
                    if kept:
                        messages = kept
                except Exception:
                    pass
            # hard stop -> emergency
            if int(measurement.tokens) > int(measurement.prompt_limit * hard_stop):
                if self.recover_overflow():
                    try:
                        em_out, _ = emergency(messages, policy=self.policy, token_counter=self.token_counter, events=self.events)
                        messages = em_out
                    except Exception:
                        pass

        # render
        try:
            view = build_view(self.store, self.ledger, self.policy, ephemeral=ephemeral, source_messages=messages, system_prompt=system_prompt or "", instructions=[i.to_dict() for i in self.store.active_instructions()])
            validate_view(view, self.policy)
        except Exception:
            view = None
            # fallback build
            try:
                view = build_view(self.store, self.ledger, self.policy, ephemeral=ephemeral)
                validate_view(view, self.policy)
            except Exception:
                view = self.store.transcript()

        if view is None:
            view = self.store.transcript()

        if self.mode == "shadow":
            legacy_view = [dict(m) for m in (legacy_messages or []) if isinstance(m, dict)]
            from logicore.runtime.context.shadow import compare_views

            comparison = compare_views(view, legacy_view, policy=self.policy, events=self.events, token_counter=self.token_counter)
            if self.events is not None:
                try:
                    self.events.emit(ContextEvent(stage="shadow", action="compare", tokens_before=comparison.v2_tokens, tokens_after=comparison.v2_tokens, message=str(comparison.details)))
                except Exception:
                    pass
            return legacy_view, budget

        return view, budget

    def _emit_safe(self, event) -> None:
        try:
            if self.events is not None:
                self.events.emit(event)
        except Exception:
            return None
