"""Durable working memory: episodic digests, summary, notes, plan, URLs and saved-output paths."""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from ..config import Config
from ..utilities.text import clip
from .file_tracker import FileTracker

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
        self.step = 0
        self.max_steps = 0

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
        self.urls.pop(url, None)
        self.urls[url] = title
        while len(self.urls) > 30:
            self.urls.pop(next(iter(self.urls)))

    def add_saved(self, path: str, desc: str) -> None:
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
            rem = max(0, self.max_steps - self.step)
            budget = f"BUDGET: step {self.step}/{self.max_steps}"
            if rem <= 3:
                budget += f" — WARNING: only {rem} step(s) left; finish remaining deliverables, verify, and summarize now."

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

        reserved = len(budget) + len(archive_hint) + len(saved_block) + len(urls_block) + 16
        flexible_budget = max(600, limit - reserved)

        plan_block = ""
        if self.plan:
            plan_cap = min(int(self.cfg.max_plan_chars or 1500), max(300, flexible_budget // 2))
            plan_block = "PLAN:\n" + clip(self.plan, plan_cap)

        file_block = files.render(limit=self.cfg.file_tracker_limit)
        if file_block:
            file_cap = max(400, flexible_budget - len(plan_block))
            file_block = clip(file_block, file_cap)

        sections = [s for s in (budget, archive_hint, plan_block, file_block, saved_block, urls_block) if s]
        return clip("\n\n".join(sections), limit)

    def to_dict(self) -> Dict[str, Any]:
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
