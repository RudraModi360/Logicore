"""Strategy 5: resilient overflow recovery preserving intent, flow, artifacts and knowledge."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from ...state.working_state import WorkingState
from ...utilities.text import clip, head_tail
from ..limits import Limits
from ..summarizer import ContextSummarizer
from ..view import ContextView
from .clear import OutputClearStrategy
from .compact import CompactionStrategy


class EmergencyStrategy:
    def __init__(
        self,
        clear: OutputClearStrategy,
        compact: CompactionStrategy,
        view: ContextView,
        emit: Callable[..., None],
        state: Optional[WorkingState] = None,
        summarizer: Optional[ContextSummarizer] = None,
        episodic_sink: Optional[Callable[[List[Dict[str, str]]], None]] = None,
    ):
        self.clear = clear
        self.compact = compact
        self.view = view
        self.emit = emit
        self.state = state
        self.summarizer = summarizer
        self.episodic_sink = episodic_sink

    def _save_spill(self, tag: str, text: str, desc: str) -> str:
        try:
            return self.clear.save_full(tag, text, desc=desc)
        except TypeError:
            return self.clear.save_full(tag, text)

    def _distill_message(self, m: Dict[str, Any], text: str, char_budget: int) -> str:
        role = str(m.get("role") or "user")
        meta = m.get("_meta") or {}
        if self.summarizer is None or meta.get("emergency_distilled"):
            return head_tail(text, max(300, int(char_budget * 0.65)), max(150, int(char_budget * 0.30)))
        use_llm = role in ("user", "assistant")
        prev = self.state.summary if self.state is not None else ""
        try:
            new_sum, entries, preview = self.summarizer.distill_overflow(
                m, prev, use_llm=use_llm, preview_budget=char_budget
            )
        except Exception as exc:  # emergency must never raise
            self.emit("emergency", "distill_fallback", role=role, error=str(exc)[:160])
            preview = self.summarizer.extract_salience(
                text, role=role, turn_tag=f"T{meta.get('seq')}" if meta.get("seq") else "", char_budget=char_budget
            )
            return preview or head_tail(text, max(300, char_budget // 2), max(150, char_budget // 4))

        if self.state is not None:
            if new_sum:
                self.state.summary = new_sum
            for ep in entries:
                self.state.add_episodic(
                    ep.get("turns") or "",
                    ep.get("text") or "",
                    ep.get("date") or "",
                    overflow_sink=self.episodic_sink,
                )
            if meta.get("seq"):
                self.state.archived_turns = max(self.state.archived_turns, int(meta["seq"]))
        meta["emergency_distilled"] = True
        return clip(preview, char_budget) if preview else head_tail(text, max(300, char_budget // 2), max(150, char_budget // 4))

    def _truncate_largest(self, history: List[Dict[str, Any]], count_tokens: Callable[[List[Dict[str, Any]]], int],
                          limit: int) -> None:
        max_passes = min(64, max(12, len(history)))
        for _ in range(max_passes):
            if count_tokens(history) <= limit or not history:
                return
            m = max(history, key=lambda item: self.view.counter.message(item))
            text = m.get("content") or ""
            if len(text) < 1200:
                # Reclaim oversized reasoning or tool_calls payloads when content itself is short.
                rz = m.get("reasoning_content") or m.get("reasoning")
                if isinstance(rz, str) and len(rz) >= 400:
                    m.pop("reasoning_content", None)
                    m.pop("reasoning", None)
                    self.emit("emergency", "dropped_reasoning", role=m.get("role"), chars=len(rz))
                    continue
                tcs = m.get("tool_calls")
                shrunk_tc = False
                if isinstance(tcs, list):
                    for tc in tcs:
                        fn = (tc.get("function") or {}) if isinstance(tc, dict) else {}
                        raw_args = fn.get("arguments")
                        if isinstance(raw_args, str) and len(raw_args) > 600:
                            spill_tc = self._save_spill("tool_args", raw_args, f"oversized {fn.get('name', 'tool')} args")
                            fn["arguments"] = raw_args[:300] + f"... [truncated; full in {spill_tc}]"
                            shrunk_tc = True
                        elif isinstance(raw_args, dict):
                            import json as _json
                            s_args = _json.dumps(raw_args, ensure_ascii=False, default=str)
                            if len(s_args) > 600:
                                spill_tc = self._save_spill("tool_args", s_args, f"oversized {fn.get('name', 'tool')} args")
                                fn["arguments"] = {"_truncated": s_args[:300], "_spill": spill_tc}
                                shrunk_tc = True
                if shrunk_tc:
                    self.emit("emergency", "truncated_tool_calls", role=m.get("role"))
                    continue
                return
            meta = m.setdefault("_meta", {})
            full_text = meta.setdefault("full", text)
            role = str(m.get("role") or "msg")
            tag = m.get("tool_name") or role
            seq = meta.get("seq")
            if role in ("user", "assistant"):
                desc = (
                    f"{role} turn T{seq} condensed on context limit ({len(full_text)} chars; "
                    "search/read via search_history or read_history)"
                    if seq else f"{role} message condensed on context limit ({len(full_text)} chars)"
                )
            else:
                desc = f"{tag} output (emergency spill, {len(full_text)} chars)"
            spill = meta.get("spill") or self._save_spill(tag, full_text, desc)
            meta["spill"] = spill

            # Budget shrinks on repeat passes so oversized single messages always fit under limit
            already_condensed = bool(meta.get("emergency_condensed"))
            preview_budget = 650 if already_condensed else max(600, min(1800, len(text) // 4))
            distilled = self._distill_message(m, full_text, preview_budget)
            meta["emergency_condensed"] = True
            where = f"turn T{seq} ({spill})" if seq else spill
            recall_hint = (
                f"use read_history(start_turn={seq}) or read_file('{spill}')"
                if seq else f"use read_file('{spill}')"
            )
            m["content"] = (
                f"[Condensed on context limit | full text in {where}; {recall_hint}]\n"
                f"{distilled}"
            )
            self.emit("emergency", "truncated_message", role=m["role"], chars=len(text), spill=spill,
                      distilled=bool(meta.get("emergency_distilled")))

    def _strip_largest_images(self, history: List[Dict[str, Any]], count_tokens: Callable[[List[Dict[str, Any]]], int], limit: int) -> None:
        """Cheapest reversible relief first: drop pixels, keep descriptors."""
        for _ in range(24):
            if count_tokens(history) <= limit:
                return
            best, best_cost = None, 0
            for m in history:
                cost = sum(int(i.get("est_tokens") or 0) for i in ((m.get("_meta") or {}).get("images") or []) if isinstance(i, dict))
                if cost > best_cost:
                    best, best_cost = m, cost
            if best is None:
                return
            if self.clear.clear_images(best):
                self.emit("emergency", "stripped_image", role=best.get("role"), est_tokens=best_cost)

    def apply(self, history: List[Dict[str, Any]], lim: Limits) -> List[Dict[str, Any]]:
        def count_tokens(items: List[Dict[str, Any]]) -> int:
            return self.view.tokens(items)

        self.emit("emergency", "start", tokens=count_tokens(history), limit=lim.prompt_limit)
        self.clear.apply(history, 0, keep_units=1, count_tokens=count_tokens, min_len=200)
        for attempt in range(4):
            if count_tokens(history) <= lim.prompt_limit:
                return history
            changed, history = self.compact.apply(
                history, int(lim.keep * (0.6 ** attempt)), use_llm=False, force_cut_active=True
            )
            if not changed:
                break
        self._strip_largest_images(history, count_tokens, lim.prompt_limit)
        self._truncate_largest(history, count_tokens, lim.prompt_limit)
        return history
