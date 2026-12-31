"""Durable working memory: episodic digests, summary, notes, plan, URLs and saved-output paths."""

from __future__ import annotations

import re
import threading
from typing import Any, Callable, Dict, List, Optional

from ..config import Config
from ..utilities.text import clip
from .file_tracker import FileTracker
from .visual_memory import VisualMemory

_SESSION_PREFIX_RE = re.compile(
    r"^(?:-\s*)?(?:\[(?:T\d+(?:-T\d+)?[^\]]*)\]\s*|Session\s+\d+(?:\s*\([^)]*\))?:?\s*|Session Date:\s*\S+(?:\s*\([^)]*\)\s*\S*)?:?\s*)+",
    re.I,
)
_ACTOR_VERB_RE = re.compile(
    r"^(?:User|Assistant)\s+(?:asked(?:\s+(?:for|about))?|requested|sought|seeks|wanted|wants|explored|discussed|mentioned|shared|provided|recommended|suggested|explained|confirmed|planned|plans(?:\s+to)?|needs(?:\s+to)?|expressed|identified|learned|completed|decided(?:\s+to)?|is\s+\w+ing)\s+",
    re.I,
)


def _condense_topic(text: str, limit: int = 84) -> str:
    """Distill multi-line episodic bullets into a compact keyword-rich topic phrase."""
    topics: List[str] = []
    for raw in (text or "").splitlines():
        line = _SESSION_PREFIX_RE.sub("", raw.strip().lstrip("-*• ").strip()).strip()
        line = _ACTOR_VERB_RE.sub("", line).strip()
        line = re.sub(r"\s+", " ", line).replace("|", "/")
        if not line:
            continue
        first_clause = re.split(r"(?<=[.;!?])\s+", line, maxsplit=1)[0].strip(" .;")
        if first_clause:
            topics.append(first_clause)
        if sum(len(t) for t in topics) >= limit:
            break
    joined = "; ".join(dict.fromkeys(topics)) if topics else (text or "").strip().replace("\n", " ")
    return clip(re.sub(r"\s+", " ", joined).replace("|", "/"), limit)


def _short_date(date: str) -> str:
    """Compact timestamp such as '2023/05/29 (Mon) 13:28' to '2023/05/29'."""
    raw = (date or "").strip()
    m = re.search(r"\d{4}[/-]\d{2}[/-]\d{2}", raw)
    return m.group(0) if m else clip(raw.replace("|", "/"), 14)


def _turn_bounds(turns: str) -> tuple[int, int]:
    nums = [int(n) for n in re.findall(r"\d+", turns or "")]
    return (min(nums), max(nums)) if nums else (0, 0)


class WorkingState:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._lock = threading.RLock()
        self.visual = VisualMemory()
        self.reset()

    def reset(self) -> None:
        self.summary = ""
        self.episodic: List[Dict[str, str]] = []
        self.archive_index: List[Dict[str, str]] = []
        self.archived_turns = 0
        self.plan = ""
        self.notes: Dict[str, str] = {}
        self.urls: Dict[str, str] = {}
        self.saved: List[Dict[str, str]] = []
        self.current_request = ""
        self.goal: Dict[str, Any] = {
            "objective": "",
            "followups": [],
            "milestones": [],
            "status": "active",
        }
        self.step_ledger: List[Dict[str, Any]] = []
        self.last_turn_outcome: Dict[str, Any] = {}
        self.step = 0
        self.max_steps = 0
        self.soft_steps = 0
        self.steps_since_progress = 0
        if hasattr(self, "visual"):
            self.visual.reset()

    _VALID_MILESTONE_STATUSES = frozenset({"pending", "in_progress", "completed", "failed", "blocked"})
    _FOLLOWUP_START_RE = re.compile(
        r"^(?:continue|keep going|go on|proceed|fix|retry|try again|also|and |but |still |"
        r"no[, ]|nope|wrong|bad|worst|broken|not working|doesn't work|didn't work|"
        r"it(?:'s| is| )|(?:this|that) (?:is|looks|still|doesn't|didn't)|please fix|can you fix|"
        r"now |next |great|ok(?:ay)?\b|fine\b)",
        re.I,
    )
    _NEW_GOAL_START_RE = re.compile(
        r"^(?:new task|new goal|switch to|forget (?:that|previous)|instead[, ]+(?:build|create|write)|"
        r"start over|build a new|create a new)",
        re.I,
    )

    def set_goal_for_turn(self, raw_text: str) -> str:
        """Attach follow-up feedback/refinements to the active goal instead of overwriting it."""
        text = (raw_text or "").strip()
        if not text:
            return "empty"
        self.current_request = clip(text, 2500)
        prev_ledger = list(self.step_ledger)
        prev_status = (self.last_turn_outcome or {}).get("status", "")
        self.step_ledger = []
        existing_obj = (self.goal.get("objective") or "").strip()
        if not existing_obj:
            self.goal = {
                "objective": clip(text, 1200),
                "followups": [],
                "milestones": [],
                "status": "active",
            }
            self.last_turn_outcome = {}
            return "new_goal"
        is_explicit_new = bool(self._NEW_GOAL_START_RE.match(text))
        prior_completed = (
            self.goal.get("status") == "completed"
            or (prev_status == "completed" and not self.pending_milestones())
        )
        has_followup_ref = bool(self._FOLLOWUP_START_RE.match(text)) or bool(
            re.search(r"\b(?:it|this|that|above|previous|current|same|fix|improve|polish|explain|deck|presentation|also|again|retry|continue)\b", text, re.I)
        )
        is_followup = (not is_explicit_new) and (
            (len(text) <= 220 and (not prior_completed or has_followup_ref))
            or bool(self._FOLLOWUP_START_RE.match(text))
            or (
                self.goal.get("status") == "active"
                and has_followup_ref
                and len(text) <= 450
            )
        )
        if is_followup:
            cap = int(getattr(self.cfg, "goal_followup_max_chars", 400) or 400)
            followups = list(self.goal.get("followups") or [])
            followups.append(clip(text, cap))
            self.goal["followups"] = followups[-5:]
            self.goal["status"] = "active"
            carry = max(0, int(getattr(self.cfg, "resume_step_ledger_carryover", 3) or 0))
            if carry > 0 and prev_ledger and prev_status in ("step_limit", "loop_stop", "terminal_ledger", "blocked"):
                self.step_ledger = prev_ledger[-carry:]
            return "followup"
        self.goal = {
            "objective": clip(text, 1200),
            "followups": [],
            "milestones": [],
            "status": "active",
        }
        self.last_turn_outcome = {}
        return "new_goal"

    def active_goal_text(self, limit: int = 320) -> str:
        obj = (self.goal.get("objective") or self.current_request or "").strip()
        if not obj:
            return ""
        followups = [f for f in (self.goal.get("followups") or []) if f]
        if followups:
            combined = f"{obj} | Latest feedback: {followups[-1]}"
            return clip(combined, limit)
        return clip(obj, limit)

    def parse_plan_milestones(self, plan_text: str) -> List[Dict[str, str]]:
        """Parse checkbox, numbered, or bulleted plan items (multi-line or inline) into milestones."""
        raw = (plan_text or "").strip()
        if not raw:
            return []
        max_items = max(1, int(getattr(self.cfg, "max_milestones", 12) or 12))
        items: List[Dict[str, str]] = []
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        # Handle single-line numbered prose like '1) Inspect ... 2) Build ... 3) Verify ...'
        if len(lines) == 1 and re.search(r"(?:^|\s)1[).]\s+", lines[0]) and re.search(r"\s2[).]\s+", lines[0]):
            parts = re.split(r"(?:^|\s)(?=\d+[).]\s+)", lines[0])
            lines = [p.strip() for p in parts if p.strip()]
        for ln in lines:
            if len(items) >= max_items:
                break
            m_cb = re.match(r"^(?:[-*]|\d+[.)])\s+\[([ xX~!-])\]\s*(.+)$", ln)
            if m_cb:
                mark, body = m_cb.group(1), m_cb.group(2).strip()
                status = "completed" if mark.lower() == "x" else ("blocked" if mark == "!" else "pending")
                items.append({"id": f"m{len(items) + 1}", "text": clip(body, 220), "status": status, "evidence": ""})
                continue
            m_num = re.match(r"^(?:\d+[.)]|[-*•])\s+(.+)$", ln)
            if m_num:
                body = m_num.group(1).strip()
                done_marker = bool(re.search(r"\((?:done|completed)\)\.?$|\bDONE\b$", body, re.I))
                status = "completed" if done_marker else "pending"
                items.append({"id": f"m{len(items) + 1}", "text": clip(body, 220), "status": status, "evidence": ""})
        return items

    def set_plan_milestones(self, plan_text: str) -> List[Dict[str, str]]:
        parsed = self.parse_plan_milestones(plan_text)
        if parsed:
            self.goal["milestones"] = parsed
            if all(m["status"] == "completed" for m in parsed):
                self.goal["status"] = "completed"
            else:
                self.goal["status"] = "active"
        return parsed

    def update_milestone(self, mark_id: str, status: str, evidence: str = "") -> Optional[Dict[str, str]]:
        norm_status = (status or "").strip().lower().replace("-", "_")
        if norm_status == "done":
            norm_status = "completed"
        if norm_status not in self._VALID_MILESTONE_STATUSES:
            return None
        key = (mark_id or "").strip().lower()
        if key.isdigit():
            key = f"m{key}"
        milestones = self.goal.get("milestones") or []
        for m in milestones:
            if (m.get("id") or "").lower() == key:
                m["status"] = norm_status
                if evidence:
                    m["evidence"] = clip(evidence.strip(), 180)
                if milestones and all(x.get("status") == "completed" for x in milestones):
                    self.goal["status"] = "completed"
                elif milestones and all(x.get("status") in ("completed", "blocked", "failed") for x in milestones):
                    self.goal["status"] = "blocked"
                else:
                    self.goal["status"] = "active"
                return m
        return None

    def pending_milestones(self) -> List[Dict[str, str]]:
        return [
            m for m in (self.goal.get("milestones") or [])
            if m.get("status") in ("pending", "in_progress")
        ]

    def record_step(self, step: int, tool: str, target: str, outcome: str, delta: str = "") -> None:
        with self._lock:
            window = max(2, int(getattr(self.cfg, "step_ledger_window", 8) or 8))
            self.step_ledger.append({
                "step": int(step),
                "tool": tool,
                "target": clip((target or "").strip(), 90),
                "outcome": outcome,
                "delta": clip((delta or "").strip(), 120),
            })
            if len(self.step_ledger) > window * 2:
                self.step_ledger = self.step_ledger[-(window * 2):]

    _UNPRODUCTIVE_OUTCOMES = frozenset({"failed", "blocked", "no-op"})

    def recent_step_health(self, window: Optional[int] = None) -> Dict[str, Any]:
        """Summarize recent step outcomes and milestone progress for non-deterministic recovery."""
        with self._lock:
            win = max(1, int(window or getattr(self.cfg, "step_health_window", 4) or 4))
            recent = list(self.step_ledger[-win:])
            consec_unproductive = 0
            for entry in reversed(self.step_ledger):
                if entry.get("outcome") in self._UNPRODUCTIVE_OUTCOMES:
                    consec_unproductive += 1
                else:
                    break
            last_outcome = self.step_ledger[-1].get("outcome") if self.step_ledger else None
            milestones = list(self.goal.get("milestones") or [])
            counts = {"total": len(milestones), "completed": 0, "pending": 0, "blocked": 0, "failed": 0}
            for m in milestones:
                st = m.get("status", "pending")
                if st == "completed":
                    counts["completed"] += 1
                elif st == "blocked":
                    counts["blocked"] += 1
                elif st == "failed":
                    counts["failed"] += 1
                else:
                    counts["pending"] += 1
            return {
                "recent": recent,
                "consecutive_unproductive": consec_unproductive,
                "last_outcome": last_outcome,
                "has_unresolved_failure": last_outcome in ("failed", "blocked"),
                "milestone_summary": counts,
                "all_milestones_completed": counts["total"] > 0 and counts["completed"] == counts["total"],
            }

    @staticmethod
    def _format_episodic_entry(entry: Dict[str, str]) -> str:
        turns = (entry.get("turns") or "").strip()
        date = (entry.get("date") or "").strip()
        tag = " | ".join(p for p in (turns, date) if p)
        text = (entry.get("text") or "").strip()
        if tag and not text.startswith(f"[{tag}]"):
            return f"[{tag}]\n{text}" if "\n" in text else f"[{tag}] {text}"
        return text

    @staticmethod
    def _format_index_row(entry: Dict[str, str]) -> str:
        turns = (entry.get("turns") or "-").replace("|", "/").strip()
        date = (entry.get("date") or "-").replace("|", "/").strip()
        topic = (entry.get("topic") or "").replace("|", "/").strip()
        return f"| {turns} | {date} | {topic} |"

    @staticmethod
    def _merge_index_rows(left: Dict[str, str], right: Dict[str, str], topic_cap: int = 160) -> Dict[str, str]:
        l_lo, l_hi = _turn_bounds(left.get("turns", ""))
        r_lo, r_hi = _turn_bounds(right.get("turns", ""))
        nums = [n for n in (l_lo, l_hi, r_lo, r_hi) if n > 0]
        if nums:
            lo, hi = min(nums), max(nums)
            turns = f"T{lo}" if lo == hi else f"T{lo}-T{hi}"
        else:
            turns = left.get("turns") or right.get("turns") or "-"
        d1 = _short_date(left.get("date", ""))
        d2 = _short_date(right.get("date", ""))
        date = d1 if (d1 == d2 or not d2) else (d2 if not d1 else f"{d1}..{d2[-5:]}")
        clauses = []
        for src in (left.get("topic", ""), right.get("topic", "")):
            for part in re.split(r"\s*;\s*", src):
                part = part.strip()
                if part and part != "…" and part not in clauses:
                    clauses.append(clip(part, 28))
        if len("; ".join(clauses)) > topic_cap and len(clauses) > 5:
            # Spread evenly across clauses so middle sessions aren't dropped on balanced merges
            step = max(1, len(clauses) // 5)
            sampled = [clauses[i] for i in range(0, len(clauses), step)][:5]
            if clauses[-1] not in sampled:
                sampled[-1] = clauses[-1]
            clauses = sampled
        merged_topic = clip("; ".join(clauses), topic_cap)
        return {"turns": turns, "date": date, "topic": merged_topic}

    def _append_archive_index(self, entry: Dict[str, str]) -> None:
        turns = (entry.get("turns") or "").strip()
        date = _short_date(entry.get("date") or "")
        topic = _condense_topic(entry.get("text") or "", limit=68)
        if not topic:
            return
        if self.archive_index and turns and self.archive_index[-1].get("turns") == turns:
            self.archive_index[-1] = self._merge_index_rows(
                self.archive_index[-1], {"turns": turns, "date": date, "topic": topic}
            )
        else:
            self.archive_index.append({"turns": turns or "-", "date": date or "-", "topic": topic})
        self._compact_archive_index()

    def _compact_archive_index(self) -> None:
        ep_cap = int(getattr(self.cfg, "max_episodic_chars", None) or 3500)
        limit = max(650, min(2000, int(ep_cap * 0.42)))
        header_len = 165
        def _size() -> int:
            return header_len + sum(len(self._format_index_row(r)) + 1 for r in self.archive_index)

        while len(self.archive_index) > 1 and _size() > limit:
            # Balanced span merge: merge the adjacent pair with the smallest combined turn span
            # so older sessions stay distributed across balanced buckets instead of one giant black hole.
            def _pair_span(i: int) -> tuple[int, int]:
                lo1, hi1 = _turn_bounds(self.archive_index[i].get("turns", ""))
                lo2, hi2 = _turn_bounds(self.archive_index[i + 1].get("turns", ""))
                span1 = max(1, hi1 - lo1 + 1) if hi1 else 1
                span2 = max(1, hi2 - lo2 + 1) if hi2 else 1
                return (span1 + span2, i)

            idx = min(range(len(self.archive_index) - 1), key=_pair_span)
            self.archive_index[idx:idx + 2] = [
                self._merge_index_rows(self.archive_index[idx], self.archive_index[idx + 1], topic_cap=120)
            ]
        # Hard guard if even balanced buckets exceed byte limit
        if _size() > limit and self.archive_index:
            per_row = max(28, (limit - header_len) // max(1, len(self.archive_index)) - 22)
            for row in self.archive_index:
                row["topic"] = clip(row.get("topic", ""), per_row)

    def add_episodic(
        self,
        turns_label: str,
        text: str,
        date: str = "",
        overflow_sink: Optional[Callable[[List[Dict[str, str]]], None]] = None,
    ) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        limit = int(getattr(self.cfg, "max_episodic_chars", None) or 3500)
        entry = {"turns": turns_label, "date": date, "text": cleaned}
        if len(cleaned) > limit and overflow_sink is not None:
            overflow_sink([dict(entry)])
            entry["text"] = clip(cleaned, max(400, limit - 80))
        self.episodic.append(entry)
        overflow: List[Dict[str, str]] = []
        while len(self.episodic) > 1 and sum(len(self._format_episodic_entry(e)) + 2 for e in self.episodic) > limit:
            evicted = self.episodic.pop(0)
            overflow.append(evicted)
            self._append_archive_index(evicted)
        if overflow and overflow_sink is not None:
            overflow_sink(overflow)

    def add_url(self, url: str, title: str = "") -> None:
        with self._lock:
            self.urls.pop(url, None)
            self.urls[url] = title
            while len(self.urls) > 30:
                self.urls.pop(next(iter(self.urls)))

    def add_saved(self, path: str, desc: str) -> None:
        with self._lock:
            self.saved = [s for s in self.saved if s["path"] != path]
            self.saved.append({"path": path, "desc": desc})
            self.saved = self.saved[-30:]

    def notes_chars(self) -> int:
        return sum(len(k) + len(v) for k, v in self.notes.items())

    def render_stable(self) -> str:
        parts = []
        if self.archive_index:
            rows = [self._format_index_row(r) for r in self.archive_index]
            parts.append(
                f"ARCHIVED TURN INDEX (partial topic preview of turns T1..T{self.archived_turns or '?'}; "
                "full verbatim turns remain stored on disk — call search_history/read_history to check omitted details):\n"
                "| Turns | Date | Topics & intents |\n|---|---|---|\n" + "\n".join(rows)
            )
        if self.episodic:
            vis_nums = [n for e in self.episodic for n in _turn_bounds(e.get("turns", "")) if n > 0]
            vis_span = (
                f"T{min(vis_nums)}-T{max(vis_nums)}" if vis_nums
                else (f"T1..T{self.archived_turns}" if self.archived_turns else "")
            )
            if self.archive_index and vis_span:
                header = f"RECENT EPISODIC MEMORY (latest window {vis_span} of {self.archived_turns} archived turns):"
            else:
                scope = f" {vis_span}" if vis_span else (f" T1..T{self.archived_turns}" if self.archived_turns else "")
                header = (
                    f"EPISODIC MEMORY (chronological facts & events from compacted turns{scope}; "
                    "use search_history/read_history for exact verbatim turns):"
                )
            body = "\n".join(self._format_episodic_entry(e) for e in self.episodic)
            parts.append(header + "\n" + body)
        elif self.archived_turns and not self.archive_index:
            parts.append(f"ARCHIVED TURNS: T1..T{self.archived_turns} (searchable via search_history/read_history)")
        if self.summary:
            parts.append("ACTIVE TASK SUMMARY (compacted working memory):\n" + self.summary)
        if self.notes:
            parts.append("YOUR SAVED NOTES:\n" + "\n".join(f"- {k}: {v}" for k, v in self.notes.items()))
        return "\n\n".join(parts)

    def render_volatile(self, files: FileTracker, history_tools: bool = True) -> str:
        limit = int(self.cfg.max_ledger_chars or 4500)
        budget = ""
        if self.max_steps > 0:
            actions_left = max(0, self.max_steps - self.step + 1)
            budget = f"BUDGET: step {self.step}/{self.max_steps}"
            if self.soft_steps > 0 and self.soft_steps < self.max_steps and self.step >= self.soft_steps:
                budget += f" (goal checkpoint active; {actions_left} action step(s) before hard cap)"
            elif actions_left == 1:
                budget += " — FINAL ACTION STEP (1 action left before wrap-up); take the final finishing/verification action or reply with your final answer."
            elif actions_left <= 3:
                budget += f" — {actions_left} action step(s) left; focus strictly on finishing and verifying the core goal."

        archive_hint = ""
        if history_tools and self.archived_turns > 0:
            archive_hint = (
                f"MEMORY STORE: Full verbatim transcript of earlier turns T1..T{self.archived_turns} is stored on disk "
                "(not loaded in this prompt; index/summary only show highlights). "
                "ALWAYS call search_history(query) or read_history(start_turn) before saying prior turns lack something."
            )

        saved_block = ""
        if self.saved:
            rows = [clip(f"- {s['path']} <- {s['desc']}", 200) for s in self.saved[-self.cfg.max_saved_items:]]
            saved_block = "SAVED OUTPUTS (full copies; page with read_file or search_text):\n" + "\n".join(rows)

        urls_block = ""
        if self.urls:
            rows = [clip(f"- {u} {t}".rstrip(), 160) for u, t in list(self.urls.items())[-self.cfg.max_urls_items:]]
            urls_block = "URLS SEEN:\n" + "\n".join(rows)

        ledger_block = ""
        window = max(0, int(getattr(self.cfg, "step_ledger_window", 8) or 0))
        if window > 0 and self.step_ledger:
            rows = []
            for entry in self.step_ledger[-window:]:
                delta = f" — {entry['delta']}" if entry.get("delta") else ""
                tgt = f"({entry['target']})" if entry.get("target") else ""
                rows.append(f"- S{entry['step']} {entry['tool']}{tgt}: [{entry['outcome']}]{delta}")
            ledger_block = "RECENT STEP OUTCOMES:\n" + "\n".join(rows)

        goal_block = ""
        obj = (self.goal.get("objective") or "").strip()
        followups = [f for f in (self.goal.get("followups") or []) if f]
        milestones = self.goal.get("milestones") or []
        if followups or milestones:
            g_lines = [f"GOAL: {clip(obj, 260)}"] if obj else []
            if followups:
                g_lines.append(f"LATEST FOLLOW-UP: {clip(followups[-1], 220)}")
            if milestones:
                g_lines.append("MILESTONES:")
                for m in milestones:
                    ev = f" ({m['evidence']})" if m.get("evidence") else ""
                    g_lines.append(f"- [{m['id']}:{m['status']}] {m['text']}{ev}")
            goal_block = "\n".join(g_lines)

        visual_block = self.visual.render(max_frames=6, max_failed=4) if hasattr(self, "visual") else ""
        reserved = (
            len(budget) + len(archive_hint) + len(saved_block) + len(urls_block)
            + len(ledger_block) + len(visual_block) + 28
        )
        flexible_budget = max(600, limit - reserved)

        plan_block = ""
        if goal_block:
            plan_cap = min(int(self.cfg.max_plan_chars or 1500), max(300, flexible_budget // 2))
            plan_block = clip(goal_block, plan_cap)
        elif self.plan:
            plan_cap = min(int(self.cfg.max_plan_chars or 1500), max(300, flexible_budget // 2))
            plan_block = "PLAN:\n" + clip(self.plan, plan_cap)

        file_block = files.render(limit=self.cfg.file_tracker_limit)
        if file_block:
            file_cap = max(400, flexible_budget - len(plan_block))
            file_block = clip(file_block, file_cap)

        sections = [s for s in (budget, archive_hint, plan_block, ledger_block, visual_block, file_block, saved_block, urls_block) if s]
        return clip("\n\n".join(sections), limit)

    def to_dict(self) -> Dict[str, Any]:
        win = max(2, int(getattr(self.cfg, "step_ledger_window", 8) or 8))
        return {
            "summary": self.summary,
            "episodic": list(self.episodic),
            "archive_index": list(self.archive_index),
            "archived_turns": self.archived_turns,
            "plan": self.plan,
            "notes": self.notes,
            "urls": self.urls,
            "saved": self.saved,
            "current_request": self.current_request,
            "goal": {
                "objective": self.goal.get("objective", ""),
                "followups": list(self.goal.get("followups") or []),
                "milestones": [dict(m) for m in (self.goal.get("milestones") or [])],
                "status": self.goal.get("status", "active"),
            },
            "step_ledger": [dict(e) for e in self.step_ledger[-win:]],
            "last_turn_outcome": dict(self.last_turn_outcome or {}),
            "visual": self.visual.to_dict() if hasattr(self, "visual") else {},
        }

    def from_dict(self, data: Dict[str, Any]) -> None:
        self.reset()
        data = data or {}
        self.summary = data.get("summary", "")
        self.episodic = [dict(e) for e in (data.get("episodic") or []) if isinstance(e, dict)]
        self.archive_index = [dict(e) for e in (data.get("archive_index") or []) if isinstance(e, dict)]
        self.archived_turns = int(data.get("archived_turns") or 0)
        self.plan = data.get("plan", "")
        self.notes = dict(data.get("notes", {}))
        self.urls = dict(data.get("urls", {}))
        self.saved = list(data.get("saved", []))
        self.current_request = data.get("current_request", "")
        saved_goal = data.get("goal")
        if isinstance(saved_goal, dict):
            self.goal = {
                "objective": saved_goal.get("objective", "") or self.current_request,
                "followups": list(saved_goal.get("followups") or []),
                "milestones": [dict(m) for m in (saved_goal.get("milestones") or []) if isinstance(m, dict)],
                "status": saved_goal.get("status", "active"),
            }
        elif self.current_request:
            self.goal["objective"] = clip(self.current_request, 1200)
        if not self.goal["milestones"] and self.plan:
            self.set_plan_milestones(self.plan)
        self.step_ledger = [dict(e) for e in (data.get("step_ledger") or []) if isinstance(e, dict)]
        saved_outcome = data.get("last_turn_outcome")
        if isinstance(saved_outcome, dict):
            self.last_turn_outcome = dict(saved_outcome)
        saved_visual = data.get("visual")
        if isinstance(saved_visual, dict) and hasattr(self, "visual"):
            self.visual.from_dict(saved_visual)
