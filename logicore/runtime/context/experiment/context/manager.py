"""ContextManager: composes the text-context strategies into the maintain() pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..config import Config
from ..llm.errors import LLMError
from ..state.file_tracker import FileTracker
from ..state.working_state import WorkingState
from ..storage.session_store import SessionStore
from ..tools.result import ToolResult
from ..utilities.text import short_args
from .limits import BudgetPolicy, Limits
from .message import message_units, public_message
from .summarizer import ContextSummarizer
from .telemetry import ContextTelemetry, MaintainPass
from .token_counter import TokenCounter
from .trace import ContextTrace, ContextTraceEvent
from .view import ContextView
from .strategies.clear import OutputClearStrategy
from .strategies.compact import CompactionStrategy
from .strategies.dedupe import OutputDedupeStrategy
from .strategies.emergency import EmergencyStrategy
from .strategies.freshness import FreshnessStrategy
from .strategies.repair import RepairStrategy


class ContextManager:
    def __init__(self, cfg: Config, counter: TokenCounter, llm: Any, files: FileTracker,
                 state: WorkingState, store: SessionStore, tool_schemas: List[Dict[str, Any]]):
        self.cfg, self.counter, self.llm = cfg, counter, llm
        self.files, self.state, self.store = files, state, store
        self.history: List[Dict[str, Any]] = []
        self.force_compact = False
        self.active_turn_start_seq: Optional[int] = None
        self.actual_prompt_tokens: Optional[int] = None
        self.tools_tokens = int(counter.text(json.dumps(tool_schemas, ensure_ascii=False)) * 1.1)

        has_history_tools = any(
            ((s or {}).get("function") or {}).get("name") in ("search_history", "read_history")
            for s in tool_schemas
        )
        self.view = ContextView(counter, state, files, cfg=cfg, history_tools=has_history_tools)
        self.budget = BudgetPolicy(cfg, self.tools_tokens)
        self.trace_log = ContextTrace(cfg.verbose)
        self.trace: List[ContextTraceEvent] = self.trace_log.events
        self.telemetry = ContextTelemetry(cfg, getattr(store, "append_context_event", None))

        self.repair_strategy = RepairStrategy(self.note)
        self.freshness_strategy = FreshnessStrategy(self.note)
        self.dedupe_strategy = OutputDedupeStrategy()
        self.clear_strategy = OutputClearStrategy(
            self.note, self._save_full, on_clear_file=self.files.note_cleared, arg_limit=cfg.clear_arg_chars
        )
        self.summarizer = ContextSummarizer(cfg, llm, self.emit)
        self.compact_strategy = CompactionStrategy(
            counter, state, self.view, self.summarizer, self.note,
            files=self.files, budget=self.budget, episodic_sink=self.store.append_episodic,
        )
        self.emergency_strategy = EmergencyStrategy(
            self.clear_strategy, self.compact_strategy, self.view, self.note,
            state=state, summarizer=self.summarizer, episodic_sink=self.store.append_episodic,
        )

    # ------------------------------------------------------------------ plumbing
    def emit(self, stage: str, action: str, **details: Any) -> None:
        self.trace_log.verbose = self.cfg.verbose
        self.trace_log.emit(stage, action, **details)

    def note(self, stage: str, action: str, **details: Any) -> None:
        """Record a routine context event without printing it."""
        self.trace_log.append(stage, action, **details)

    @staticmethod
    def public(m: Dict[str, Any]) -> Dict[str, Any]:
        return public_message(m)

    def add(self, msg: Dict[str, Any]) -> None:
        self.history.append(msg)
        seq = self.store.append_transcript({"ts": datetime.now().isoformat(timespec="seconds"), "msg": self.public(msg)})
        if seq:
            msg.setdefault("_meta", {})["seq"] = seq

    def reset(self) -> None:
        self.history = []
        self.force_compact = False
        self.active_turn_start_seq = None

    def limits(self) -> Limits:
        return self.budget.limits()

    # ------------------------------------------------------------------ view
    def system_text(self) -> str:
        return self.view.system_text()

    def build_view(self, ephemeral: Optional[str] = None) -> List[Dict[str, Any]]:
        return self.view.build(self.history, ephemeral)

    def view_tokens(self, ephemeral: Optional[str] = None) -> int:
        return self.view.tokens(self.history, ephemeral)

    def _count_tokens(self, history: List[Dict[str, Any]]) -> int:
        return self.view.tokens(history)

    # ------------------------------------------------------------------ structure
    def repair(self, note: str = "") -> None:
        fixed = self.repair_strategy.apply(self.history, note)
        if fixed is not None:
            self.history = fixed

    def units(self) -> List[Tuple[int, int]]:
        return message_units(self.history)

    # ------------------------------------------------------------------ freshness
    def mark_stale(self, key: str, version: str, edit_span: Optional[List[int]] = None) -> int:
        return self.freshness_strategy.mark_stale(
            self.history,
            key,
            version,
            edit_span=edit_span,
            on_stub=self.files.bump_eviction,
        )

    def refresh_files(self) -> None:
        self.freshness_strategy.refresh(self.files, self.history)

    # ------------------------------------------------------------------ ingestion
    def add_tool_result(self, name: str, args: Dict[str, Any], res: ToolResult,
                        call_id: Optional[str] = None) -> None:
        meta: Dict[str, Any] = {"tool": name, "args": short_args(args, 120), "ok": res.ok}
        meta.update(res.meta)
        sig = hashlib.sha1((name + json.dumps(args, sort_keys=True, default=str) + res.text)
                           .encode("utf-8", "replace")).hexdigest()[:12]
        meta["sig"] = sig
        if call_id:
            meta["tool_call_id"] = call_id
        # Any tool that reports a new file version (including edit_file) makes
        # affected reads of that file stale. The strategy only stubs read-type
        # messages, so the write/edit result itself is left intact.
        if meta.get("path") and meta.get("version"):
            self.mark_stale(meta["path"], meta["version"], edit_span=meta.get("edit_span"))
        self.dedupe_strategy.apply(self.history, name, meta)
        self.add({"role": "tool", "tool_name": name, "content": res.text, "_meta": meta})

    # ------------------------------------------------------------------ step 3: clear
    def _save_full(self, tag: str, text: str, desc: Optional[str] = None) -> str:
        digest = hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:10]
        os.makedirs(self.store.spill_dir, exist_ok=True)
        fname = f"{re.sub(r'[^A-Za-z0-9_]', '_', tag)}_{digest}.txt"
        path = os.path.join(self.store.spill_dir, fname)
        with open(path, "w", encoding="utf-8", errors="replace") as handle:
            handle.write(text)
        alias = f"spill/{fname}"
        self.state.add_saved(alias, desc or f"{tag} output (cleared from context)")
        return alias

    def clear_old_outputs(self, target: int, keep_units: int, min_len: Optional[int] = None,
                          report: Optional[MaintainPass] = None) -> int:
        before = self.view_tokens()
        self.clear_strategy.arg_limit = self.cfg.clear_arg_chars
        effective_min = self.cfg.clear_min_chars if min_len is None else min_len
        cleared = self.clear_strategy.apply(self.history, target, keep_units, self._count_tokens, effective_min)
        if report is not None and cleared:
            report.masked(cleared, before, self.view_tokens())
        return cleared

    # ------------------------------------------------------------------ step 4: compact
    def compact(self, keep_tokens: int, use_llm: bool = True,
                report: Optional[MaintainPass] = None, force_cut_active: bool = False) -> bool:
        before, messages_before = self.view_tokens(), len(self.history)
        changed, history = self.compact_strategy.apply(
            self.history,
            keep_tokens,
            use_llm,
            protect_from_seq=self.active_turn_start_seq,
            force_cut_active=force_cut_active,
        )
        self.history = history
        if report is not None and changed:
            mem_chars = len(self.state.summary) + sum(len(e.get("text") or "") for e in self.state.episodic)
            report.compressed(folded=max(0, messages_before - len(history)), kept=len(history),
                              before=before, after=self.view_tokens(),
                              summary_chars=mem_chars, llm=use_llm)
        return changed

    # ------------------------------------------------------------------ step 5: emergency
    def emergency(self, lim: Limits, report: Optional[MaintainPass] = None) -> None:
        before = self.view_tokens()
        self.history = self.emergency_strategy.apply(self.history, lim)
        if report is not None:
            report.emergency(before, self.view_tokens())

    # ------------------------------------------------------------------ orchestration
    def maintain(self) -> None:
        """Make room in the prompt: mask bulky tool payloads before folding whole turns.

        Clearing old bulky tool outputs/args preserves ``_meta["full"]`` and
        ``spill/`` files, keeping the conversation skeleton intact while still
        letting later compaction summarize the full text when ``tokens`` crosses
        ``clear_target``.
        """
        self.repair()
        self.refresh_files()
        lim = self.limits()
        tokens = self.view_tokens()
        if tokens <= lim.trigger and not self.force_compact:
            return
        forced, self.force_compact = self.force_compact, False
        started = time.monotonic()
        item = MaintainPass(tokens_before=tokens, limit=lim.prompt_limit, trigger=lim.trigger,
                            clear_target=lim.clear_target, window=self.cfg.num_ctx,
                            reserve_out=self.cfg.num_predict, tools=self.tools_tokens,
                            forced=forced, actual_before=self.actual_prompt_tokens)
        self.note("budget", "over_trigger", tokens=tokens, trigger=lim.trigger,
                  limit=lim.prompt_limit, forced=forced)

        # 1. Selective masking: shrink old bulky tool outputs/args first while
        # keeping full text in _meta["full"] + spill/ and keeping turn structure.
        if not self.clear_old_outputs(lim.clear_target, self.cfg.keep_recent_units, report=item):
            item.skipped("nothing_to_mask")
        tokens = self.view_tokens()

        # 2. Compress: fold oldest whole units into episodic + active summary.
        if tokens > lim.clear_target or forced:
            if not self.compact(lim.keep, report=item):
                item.skipped("nothing_to_fold")
            tokens = self.view_tokens()

        # 3. Hard guarantee: never send a prompt above the usable window.
        if tokens > lim.prompt_limit:
            self.emergency(lim, report=item)
            tokens = self.view_tokens()

        item.tokens_after = tokens
        item.duration_ms = int((time.monotonic() - started) * 1000)
        self.telemetry.record(item)
