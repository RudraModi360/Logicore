"""Compaction-proof working memory tools (plan, milestone, notes, history search/read).

Ported directly from context_agent/tools/memory.py and wrapped as Logicore BaseTool
classes reading session_store / working_state / cfg from ``get_tool_context()``.
Existing Logicore ``plan.py``, ``notes.py``, and ``task_*`` tools remain untouched.
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field

from .base import BaseTool, ToolResult, get_tool_context
from logicore.runtime.context.experiment.storage.session_store import _compile_query, _match_text
from logicore.runtime.context.experiment.utilities.text import clip


def _allocate_sections(sections: List[Tuple[str, List[str], float]], budget: int) -> List[str]:
    """Render non-empty result sections with fair budget shares and slack redistribution."""
    rendered: List[Tuple[str, float]] = []
    for heading, rows, share in sections:
        if rows:
            rendered.append((heading + "\n" + "\n".join(rows), share))
    if not rendered:
        return []
    total_len = sum(len(text) for text, _ in rendered) + 2 * (len(rendered) - 1)
    if total_len <= budget:
        return [text for text, _ in rendered]

    n = len(rendered)
    usable = max(300, budget - 2 * (n - 1))
    caps = [0] * n
    remaining = usable
    open_idxs = list(range(n))
    for _ in range(n):
        if not open_idxs or remaining <= 0:
            break
        w_sum = sum(rendered[i][1] for i in open_idxs) or float(len(open_idxs))
        next_open: List[int] = []
        spent = 0
        for i in open_idxs:
            alloc = int(remaining * (rendered[i][1] / w_sum))
            need = len(rendered[i][0])
            if need <= alloc:
                caps[i] = need
                spent += need
            else:
                caps[i] = alloc
                next_open.append(i)
        if len(next_open) == len(open_idxs):
            break
        remaining -= spent
        open_idxs = next_open

    out: List[str] = []
    for (text, _), cap in zip(rendered, caps):
        cap = max(250, cap)
        if len(text) <= cap:
            out.append(text)
            continue
        lines: List[str] = []
        used = 0
        for ln in text.splitlines():
            add = len(ln) + (1 if lines else 0)
            if used + add > cap:
                break
            lines.append(ln)
            used += add
        out.append("\n".join(lines) if len(lines) > 1 else clip(text, cap))
    return out


def _focus_passages(full_text: str, query: str, budget: int) -> Optional[str]:
    """Extract query-matching windows from an oversized turn while keeping its header lines."""
    rx, terms = _compile_query(query)
    if rx is None and not terms:
        return None
    low = full_text.lower()
    anchors: List[int] = []
    if rx is not None:
        for m in rx.finditer(full_text):
            anchors.append(m.start())
            if len(anchors) >= 24:
                break
    if not anchors and terms:
        for t in terms:
            idx = low.find(t)
            while idx != -1 and len(anchors) < 24:
                anchors.append(idx)
                idx = low.find(t, idx + max(1, len(t)))
    if not anchors:
        return None

    anchors.sort()
    head_lines = full_text.splitlines()[:4]
    prefix = "\n".join(head_lines).strip()
    rem = max(400, budget - len(prefix) - 40)

    spans: List[Tuple[int, int]] = []
    win = max(500, min(1400, rem // min(3, max(1, len(anchors)))))
    half_back = win // 3
    for pos in anchors:
        lo = max(len(prefix), pos - half_back)
        hi = min(len(full_text), lo + win)
        if spans and lo <= spans[-1][1] + 80:
            spans[-1] = (spans[-1][0], max(spans[-1][1], hi))
        else:
            spans.append((lo, hi))

    excerpts: List[str] = []
    used = 0
    for lo, hi in spans:
        while lo > 0 and full_text[lo - 1] not in "\n ":
            lo -= 1
        excerpt = full_text[lo:hi].strip()
        block = f"--- [chars {lo}-{hi} of {len(full_text)}] ---\n{excerpt}"
        if excerpts and used + len(block) + 2 > rem:
            break
        if not excerpts and len(block) > rem:
            block = clip(block, rem)
        excerpts.append(block)
        used += len(block) + 2
    return (prefix + "\n\n" + "\n\n".join(excerpts)).strip()


def _resolve_memory_handles():
    """Fetch ``(cfg, state, store, turn_start_seq)`` from the active ``ToolContext``."""
    tctx = get_tool_context()
    if tctx is None:
        return None, None, None, None
    extras = tctx.extras if isinstance(tctx.extras, dict) else {}
    cfg = extras.get("cfg")
    state = extras.get("working_state")
    store = tctx.session_store
    turn_start_seq = extras.get("turn_start_seq")
    return cfg, state, store, turn_start_seq


def _cfg_int(cfg: Any, attr: str, default: int) -> int:
    try:
        val = getattr(cfg, attr, None) if cfg is not None else None
        return int(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _format_transcript_record(rec: Dict[str, Any]) -> str:
    seq = rec.get("seq", "?")
    ts = rec.get("ts") or ""
    msg = rec.get("msg") or {}
    role = str(msg.get("role") or "?")
    tool_name = msg.get("tool_name") or msg.get("name") or ""
    meta = msg.get("_meta") or {}
    role_tag = f"{role}:{tool_name}" if tool_name else role
    head = f"=== [T{seq}" + (f" | {ts}" if ts else "") + f" | {role_tag}] ==="
    parts = [head]
    content = str(msg.get("content") or "").strip()
    if content:
        parts.append(content)
    calls = msg.get("tool_calls") or []
    if calls:
        call_lines = []
        for call in calls:
            fn = (call or {}).get("function") or {}
            name = fn.get("name") or "?"
            args = fn.get("arguments")
            if isinstance(args, dict):
                arg_s = json.dumps(args, ensure_ascii=False, default=str)
            else:
                arg_s = str(args or "")
            call_lines.append(f"  CALL {name}({clip(arg_s, 600)})")
        parts.append("\n".join(call_lines))
    if meta.get("spill"):
        parts.append(f"[full output in {meta['spill']}]")
    return "\n".join(parts)


# --- Pydantic Schemas ---

class UpdatePlanParams(BaseModel):
    plan: Optional[str] = Field(None, description="Concise markdown checklist representing the working plan.")
    mark_id: Optional[str] = Field(None, description="Optional milestone ID to update alongside or instead of plan.")
    mark_status: Optional[str] = Field(None, description="New milestone status: pending, in_progress, completed, failed, blocked.")
    evidence: Optional[str] = Field(None, description="Short verified evidence for the milestone update.")


class MarkMilestoneParams(BaseModel):
    mark_id: str = Field(..., description="Milestone ID (e.g. 'm1').")
    mark_status: str = Field(..., description="Status: pending, in_progress, completed, failed, blocked.")
    evidence: Optional[str] = Field(None, description="Short verified evidence for the milestone update.")


class SaveNoteParams(BaseModel):
    key: str = Field(..., description="Short note identifier (max 40 chars).")
    content: str = Field(..., description="Durable fact/ID/number to preserve across compaction. Empty string deletes the note.")


class SearchHistoryParams(BaseModel):
    query: str = Field(..., description="Keyword or regex query to search episodic memory, transcript, and spills.")
    role: str = Field("all", description="Optional role filter: all, user, assistant, tool, system.")
    max_results: int = Field(10, description="Maximum matches per section (1-30).", ge=1, le=30)
    include_current_turn: bool = Field(False, description="Include messages from the active turn.")


class ReadHistoryParams(BaseModel):
    start_turn: Any = Field(1, description="Starting transcript turn sequence number (e.g. 1 or 'T1').")
    limit: int = Field(6, description="Maximum turns to read (1-20).", ge=1, le=20)
    offset_chars: int = Field(0, description="Character offset for paging oversized single turns.", ge=0)
    query: str = Field("", description="Optional query to extract focused passages from an oversized turn.")


# --- BaseTool Wrappers ---

class UpdatePlanTool(BaseTool):
    name = "update_plan"
    description = "Store or update a compaction-proof working plan checklist and optionally update a milestone status."
    args_schema = UpdatePlanParams

    def run(
        self,
        plan: Optional[str] = None,
        mark_id: Optional[str] = None,
        mark_status: Optional[str] = None,
        evidence: Optional[str] = None,
    ) -> ToolResult:
        cfg, state, _store, _seq = _resolve_memory_handles()
        if state is None:
            return ToolResult(success=False, error="Working state is unavailable in the current session context.")
        max_plan = _cfg_int(cfg, "max_plan_chars", 2000)
        notes: List[str] = []
        did_plan = False
        did_mark = False
        if plan is not None and str(plan).strip():
            state.plan = str(plan).strip()[:max_plan]
            parsed = state.set_plan_milestones(state.plan)
            did_plan = True
            if parsed:
                pending = len(state.pending_milestones())
                notes.append(f"Plan updated ({len(parsed)} milestone(s), {pending} pending).")
            else:
                notes.append("Plan updated.")
        if mark_id is not None or mark_status is not None:
            if not mark_id or not mark_status:
                pending_ms = state.pending_milestones()
                hint = ""
                if pending_ms:
                    ids = ", ".join(m["id"] for m in pending_ms)
                    hint = f" Pending milestones: {ids}. Example: update_plan(mark_id='{pending_ms[0]['id']}', mark_status='completed', evidence='...')."
                return ToolResult(
                    success=False,
                    error="Both 'mark_id' and 'mark_status' are required to update a milestone." + hint,
                )
            updated = state.update_milestone(str(mark_id), str(mark_status), str(evidence or ""))
            if updated is None:
                valid_ids = ", ".join(m["id"] for m in state.goal.get("milestones", [])) or "(none)"
                return ToolResult(
                    success=False,
                    error=(
                        f"Could not update milestone {mark_id!r} to {mark_status!r} "
                        f"(valid ids: {valid_ids}; valid statuses: pending, in_progress, completed, failed, blocked)."
                    ),
                )
            did_mark = True
            pending = len(state.pending_milestones())
            notes.append(f"Milestone {updated['id']} -> {updated['status']} ({pending} pending).")
        if not did_plan and not did_mark:
            pending_ms = state.pending_milestones()
            hint = ""
            if pending_ms:
                ids = ", ".join(m["id"] for m in pending_ms)
                hint = f" Pending milestones: {ids}. Use mark_milestone(mark_id='{pending_ms[0]['id']}', mark_status='completed', evidence='...') or pass 'plan'."
            return ToolResult(
                success=False,
                error="update_plan requires 'plan' or ('mark_id' and 'mark_status')." + hint,
            )
        return ToolResult(success=True, content=" ".join(notes), capped=True)


class MarkMilestoneTool(BaseTool):
    name = "mark_milestone"
    description = "Update the status and evidence of a milestone tracked in working state."
    args_schema = MarkMilestoneParams

    def run(self, mark_id: str, mark_status: str, evidence: Optional[str] = None) -> ToolResult:
        _cfg, state, _store, _seq = _resolve_memory_handles()
        if state is None:
            return ToolResult(success=False, error="Working state is unavailable in the current session context.")
        updated = state.update_milestone(str(mark_id), str(mark_status), str(evidence or ""))
        if updated is None:
            valid_ids = ", ".join(m["id"] for m in state.goal.get("milestones", [])) or "(none)"
            return ToolResult(
                success=False,
                error=(
                    f"Could not update milestone {mark_id!r} to {mark_status!r} "
                    f"(valid ids: {valid_ids}; valid statuses: pending, in_progress, completed, failed, blocked)."
                ),
            )
        pending = len(state.pending_milestones())
        ev = f" ({updated['evidence']})" if updated.get("evidence") else ""
        return ToolResult(
            success=True,
            content=f"Milestone {updated['id']} -> {updated['status']}{ev} ({pending} pending).",
            capped=True,
        )


class SaveNoteTool(BaseTool):
    name = "save_note"
    description = "Save a compact key/value fact in durable working memory that survives context compaction."
    args_schema = SaveNoteParams

    def run(self, key: str, content: str) -> ToolResult:
        cfg, state, store, _seq = _resolve_memory_handles()
        if state is None:
            return ToolResult(success=False, error="Working state is unavailable in the current session context.")
        clean_key = clip((key or "").strip(), 40)
        clean_content = (content or "").strip()
        if not clean_key:
            return ToolResult(success=False, error="note key is empty")
        if not clean_content:
            state.notes.pop(clean_key, None)
            return ToolResult(success=True, content=f"Deleted note '{clean_key}'.", capped=True)
        raw_len = len(clean_content)
        max_note = _cfg_int(cfg, "max_note_chars", 500)
        max_notes = _cfg_int(cfg, "max_notes_chars", 3000)
        truncated = raw_len > max_note
        clean_content = clip(clean_content, max_note)
        state.notes.pop(clean_key, None)
        archived = 0
        archived_entries: List[Dict[str, Any]] = []
        while state.notes and state.notes_chars() + len(clean_key) + len(clean_content) > max_notes:
            old_key = next(iter(state.notes))
            old_val = state.notes.pop(old_key)
            archived += 1
            archived_entries.append({
                "turns": "note",
                "date": "",
                "key": old_key,
                "text": f"Saved note '{old_key}': {old_val}",
            })
        if archived_entries and store is not None:
            try:
                store.append_episodic(archived_entries)
            except Exception:
                logger.debug("Ignored exception in logicore/tools/memory.py:%d", 348, exc_info=True)
        if state.notes_chars() + len(clean_key) + len(clean_content) > max_notes:
            return ToolResult(success=False, error="note exceeds max_notes_chars")
        state.notes[clean_key] = clean_content
        digest = hashlib.sha1(clean_content.encode("utf-8", "replace")).hexdigest()[:6]
        msg = f"Saved note '{clean_key}' ({len(clean_content)} chars, #{digest})"
        if archived:
            msg += f" (archived {archived} older note(s); retrieve via search_history)"
        if truncated:
            msg += (
                f" [TRUNCATED: kept {len(clean_content)}/{raw_len} chars (max_note_chars={max_note}) "
                "— shorten or split across multiple note keys]"
            )
        return ToolResult(success=True, content=msg + ".", capped=True)


class SearchHistoryTool(BaseTool):
    name = "search_history"
    description = "Search episodic memory, archived notes, verbatim transcript, and spilled outputs from earlier turns."
    args_schema = SearchHistoryParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(
        self,
        query: str,
        role: str = "all",
        max_results: int = 10,
        include_current_turn: bool = False,
    ) -> ToolResult:
        cfg, state, store, turn_start_seq = _resolve_memory_handles()
        q = (query or "").strip()
        if not q:
            return ToolResult(success=False, error="search_history needs a non-empty query")
        if store is None:
            return ToolResult(success=False, error="Session store is unavailable in the current session context.")
        limit = max(1, min(int(max_results), 30))
        rx, terms = _compile_query(q)

        ep_scored: List[Tuple[float, str, str]] = []
        seen_ep: set[str] = set()
        if state is not None:
            for idx, entry in enumerate(state.episodic, start=1):
                body = " ".join(str(entry.get(k) or "") for k in ("turns", "date", "text"))
                score, snippet = _match_text(body, rx, terms)
                if score > 0:
                    tag = " | ".join(p for p in (entry.get("turns"), entry.get("date")) if p)
                    clean_snip = snippet.replace("\n", " ")
                    dedup_key = f"{tag}:{clean_snip[:80]}"
                    if dedup_key not in seen_ep:
                        seen_ep.add(dedup_key)
                        ep_scored.append((score, f"e{idx}", f"- [episodic #{idx}{' | ' + tag if tag else ''}] {clean_snip}"))
        for hit in store.search_episodic(q, max_hits=limit):
            tag = " | ".join(p for p in (hit.get("turns"), hit.get("date")) if p)
            clean_snip = hit["snippet"]
            dedup_key = f"{tag}:{clean_snip[:80]}"
            if dedup_key not in seen_ep:
                seen_ep.add(dedup_key)
                ep_scored.append((float(hit.get("score") or 0.0), f"a{hit.get('idx', 0)}", f"- [archived episodic{' | ' + tag if tag else ''}] {clean_snip}"))
        ep_scored.sort(key=lambda item: item[0], reverse=True)
        ep_rows = [row for _, _, row in ep_scored[:limit]]

        before_seq = None if include_current_turn else turn_start_seq
        t_hits = store.search_transcript(
            q, role=role, max_hits=limit, before_seq=before_seq, skip_self_tools=not include_current_turn
        )
        t_rows = []
        for h in t_hits:
            who = h["role"] + (f":{h['tool_name']}" if h.get("tool_name") else "")
            spill = f" | spill={h['spill']}" if h.get("spill") else ""
            t_rows.append(f"- [T{h['seq']} | {h['ts']} | {who}{spill}] {h['snippet']}")

        s_hits = store.search_spills(q, max_hits=max(3, limit // 2))
        s_rows = [f"- [{h['path']} ({h['chars']} chars)] {h['snippet']}" for h in s_hits]

        total_turns = store.transcript_count()
        budget = max(1200, _cfg_int(cfg, "max_tool_chars", 5000) - 200)
        blocks = _allocate_sections(
            [
                ("Episodic / archived memory matches:", ep_rows, 0.36),
                ("Transcript matches (inspect with read_history(start_turn=N, query='...')):", t_rows, 0.48),
                ("Spilled tool/message matches (inspect with read_file):", s_rows, 0.16),
            ],
            budget,
        )
        if not blocks:
            return ToolResult(
                success=True,
                content=(
                    f"No matches in session history for {q!r} "
                    f"(searched {total_turns} transcript turn(s), episodic archive, and spill files)."
                ),
                capped=True,
            )
        header = f"[search_history {q!r} | {total_turns} total turns in transcript]"
        return ToolResult(success=True, content=header + "\n" + "\n\n".join(blocks), capped=True)


class ReadHistoryTool(BaseTool):
    name = "read_history"
    description = "Read verbatim transcript turns from session history with pagination and optional query focusing."
    args_schema = ReadHistoryParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(
        self,
        start_turn: Any = 1,
        limit: int = 6,
        offset_chars: int = 0,
        query: str = "",
    ) -> ToolResult:
        cfg, _state, store, _seq = _resolve_memory_handles()
        if store is None:
            return ToolResult(success=False, error="Session store is unavailable in the current session context.")
        total = store.transcript_count()
        if total == 0:
            return ToolResult(success=True, content="Transcript is empty (0 turns recorded yet).", capped=True)
        if isinstance(start_turn, str):
            cleaned_start = re.sub(r"^[Tt#]+", "", start_turn.strip())
            if not re.fullmatch(r"-?\d+", cleaned_start):
                return ToolResult(success=False, error="argument 'start_turn' must be an integer")
            start_val = int(cleaned_start)
        else:
            start_val = int(start_turn)
        start = max(1, start_val)
        if start > total:
            return ToolResult(
                success=True,
                content=f"start_turn={start} is past end of transcript ({total} turn(s)).",
                capped=True,
            )
        count = max(1, min(int(limit), 20))
        records = store.read_transcript(start=start, limit=count)
        if not records:
            return ToolResult(success=True, content=f"No transcript records found at start_turn={start}.", capped=True)
        budget = max(1000, _cfg_int(cfg, "max_tool_chars", 5000) - 250)

        first_rendered = _format_transcript_record(records[0])
        q = (query or "").strip()
        off = max(0, int(offset_chars))
        if q and off == 0 and len(first_rendered) > budget:
            focused = _focus_passages(first_rendered, q, budget)
            if focused:
                header = f"[read_history T{start} of {total} | query={q!r} ({len(first_rendered)} total chars)]"
                return ToolResult(success=True, content=header + "\n" + focused, capped=True)

        if off > 0 or len(first_rendered) > budget:
            slice_text = first_rendered[off:off + budget]
            end_off = off + len(slice_text)
            banner = ""
            if end_off < len(first_rendered):
                more = f" | next: read_history(start_turn={start}, offset_chars={end_off})"
                banner = (
                    f"[NOTE: T{start} is {len(first_rendered)} chars (showing {off}-{end_off}). "
                    f"Pass offset_chars={end_off} or query='...' to inspect the rest; raising limit stays at offset 0.]\n"
                )
            elif start < total:
                more = f" | next: read_history(start_turn={start + 1})"
            else:
                more = ""
            miss_q = f" [query {q!r} not found in T{start}]" if q else ""
            header = f"[read_history T{start} of {total} | chars {off}-{end_off} of {len(first_rendered)}{more}]{miss_q}"
            return ToolResult(success=True, content=header + "\n" + banner + slice_text, capped=True)

        chunks: List[str] = []
        used = 0
        last_seq = start
        for rec in records:
            rendered = _format_transcript_record(rec)
            if chunks and used + len(rendered) + 2 > budget:
                break
            chunks.append(rendered)
            used += len(rendered) + 2
            last_seq = int(rec.get("seq") or last_seq)
        more = f" | next: read_history(start_turn={last_seq + 1})" if last_seq < total else ""
        header = f"[read_history T{start}-T{last_seq} of {total}{more}]"
        return ToolResult(success=True, content=header + "\n" + "\n\n".join(chunks), capped=True)


__all__ = [
    "_allocate_sections",
    "_focus_passages",
    "UpdatePlanTool",
    "MarkMilestoneTool",
    "SaveNoteTool",
    "SearchHistoryTool",
    "ReadHistoryTool",
]
