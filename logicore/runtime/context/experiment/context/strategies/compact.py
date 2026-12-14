"""Strategy 4: fold the oldest whole units into episodic memory + active working summary."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ...state.file_tracker import FileTracker
from ...state.working_state import WorkingState
from ..limits import BudgetPolicy
from ..message import message_units
from ..summarizer import ContextSummarizer
from ..token_counter import TokenCounter
from ..view import ContextView


class CompactionStrategy:
    def __init__(
        self,
        counter: TokenCounter,
        state: WorkingState,
        view: ContextView,
        summarizer: ContextSummarizer,
        emit: Callable[..., None],
        files: Optional[FileTracker] = None,
        budget: Optional[BudgetPolicy] = None,
        episodic_sink: Optional[Callable[[List[Dict[str, str]]], None]] = None,
    ):
        self.counter = counter
        self.state = state
        self.view = view
        self.summarizer = summarizer
        self.emit = emit
        self.files = files
        self.budget = budget
        self.episodic_sink = episodic_sink

    def _keep_budget(self, keep_tokens: int) -> int:
        overhead = self.counter.text(self.view.system_text()) + self.counter.text(self.view.volatile_text())
        if self.budget is None:
            return max(400, keep_tokens - overhead)
        lim = self.budget.limits()
        base = self.budget.history_budget(overhead)
        if keep_tokens < lim.keep:
            scale = max(0.1, keep_tokens / max(1, lim.keep))
            return max(400, int(base * scale))
        return base

    def _sync_cleared_files(self, old: List[Dict[str, Any]], new_history: List[Dict[str, Any]]) -> None:
        if self.files is None:
            return
        folded_reads: Set[str] = set()
        for m in old:
            meta = m.get("_meta") or {}
            if m.get("role") == "tool" and meta.get("tool") == "read_file" and meta.get("path"):
                folded_reads.add(str(meta["path"]))
        if not folded_reads:
            return
        still_live: Set[str] = set()
        for m in new_history:
            meta = m.get("_meta") or {}
            if m.get("role") != "tool" or not meta.get("path"):
                continue
            if meta.get("tool") == "read_file" and not (meta.get("cleared") or meta.get("stubbed")):
                still_live.add(str(meta["path"]))
            elif meta.get("tool") == "write_file":
                still_live.add(str(meta["path"]))
        for path in folded_reads - still_live:
            self.files.note_cleared(path)

    def apply(
        self,
        history: List[Dict[str, Any]],
        keep_tokens: int,
        use_llm: bool = True,
        protect_from_seq: Optional[int] = None,
        force_cut_active: bool = False,
    ) -> Tuple[bool, List[Dict[str, Any]]]:
        units = message_units(history)
        if len(units) <= 1:
            self.emit("compression", "skipped", reason="only_one_unit")
            return False, history
        budget = self._keep_budget(keep_tokens)
        acc, start_unit = 0, len(units)
        for ui in range(len(units) - 1, -1, -1):
            s, e = units[ui]
            cost = sum(self.counter.message(history[k]) for k in range(s, e))
            if start_unit < len(units) and acc + cost > budget:
                break
            acc += cost
            start_unit = ui

        # Mid-turn protection: avoid folding away active-turn retrieval results / user request
        # while older turns exist or the active turn still fits comfortably inside prompt_limit.
        if protect_from_seq is not None and not force_cut_active and self.budget is not None:
            first_active_ui = next(
                (
                    ui for ui, (s, e) in enumerate(units)
                    if any(int((history[k].get("_meta") or {}).get("seq") or 0) >= protect_from_seq for k in range(s, e))
                ),
                None,
            )
            if first_active_ui is not None and start_unit > first_active_ui:
                overhead = self.counter.text(self.view.system_text()) + self.counter.text(self.view.volatile_text())
                available = max(400, self.budget.limits().prompt_limit - overhead)
                active_cost = sum(
                    self.counter.message(history[k])
                    for k in range(units[first_active_ui][0], len(history))
                )
                if active_cost <= int(available * 0.88):
                    start_unit = first_active_ui

        if start_unit == 0:
            self.emit("compression", "skipped", reason="everything_fits_in_keep_window")
            return False, history
        cut = units[start_unit][0]
        old = history[:cut]
        before = self.view.tokens(history)
        new_summary, new_episodic = self.summarizer.fold_state(old, self.state.summary, use_llm)
        self.state.summary = new_summary
        max_seq = max((int((m.get("_meta") or {}).get("seq") or 0) for m in old), default=0)
        self.state.archived_turns = max(self.state.archived_turns + len(old), max_seq)
        distilled_tags = {
            f"T{(m.get('_meta') or {}).get('seq')}"
            for m in old
            if (m.get("_meta") or {}).get("emergency_distilled") and (m.get("_meta") or {}).get("seq")
        }
        for ep in new_episodic:
            if (ep.get("turns") or "") in distilled_tags:
                continue
            self.state.add_episodic(
                ep.get("turns") or "",
                ep.get("text") or "",
                ep.get("date") or "",
                overflow_sink=self.episodic_sink,
            )
        new_history = history[cut:]
        self._sync_cleared_files(old, new_history)
        self.emit("compression", "compacted", folded_messages=len(old), kept_messages=len(new_history),
                  tokens_before=before, tokens_after=self.view.tokens(new_history), llm=use_llm)
        return True, new_history
