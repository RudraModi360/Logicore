"""Rolling-summary and episodic-fact extraction, including the mechanical no-LLM fallback."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..config import Config
from ..llm.errors import LLMError
from ..llm.reply import LLMReply
from ..utilities.text import clip, head_tail, strip_think
from .prompts import SUMMARIZER_SYSTEM

_SESSION_DATE_RE = re.compile(r"(?m)^Session Date:\s*(.+)$")
_EPISODIC_HEADING_RE = re.compile(r"(?im)^##+\s*Episodic\b[^\n]*\n")
_ACTIVE_HEADING_RE = re.compile(r"(?im)^##+\s*Active\s+working\s+memory\b[^\n]*\n")
_TURN_TAG_LINE_RE = re.compile(r"(?:^|\s)\[(T\d+)\b(?:\s*\|\s*([^\]]+))?\]")
_SALIENT_LINE_RE = re.compile(
    r"(?i)(^\s*(?:#{1,4}\s+|[-*•]\s+|\d+[.)]\s+|user:|assistant:|question:|current date:)"
    r"|\b(?:error|fail|exception|must|never|always|prefer|updated|decided|created|edited|path|file|total)\b"
    r"|(?:\d{4}[/-]\d{2}[/-]\d{2}|[$₹€£]\d+|\w+\.(?:py|md|json|csv|txt|ts|js|toml|yaml)))"
)


def _trim_summary_sections(text: str, max_chars: int) -> str:
    """Trim over-budget summary along whole-line / section boundaries without mid-bullet slicing."""
    cleaned = (text or "").strip()
    if len(cleaned) <= max_chars:
        return cleaned

    # Parse top-level ## (or ###) sections while keeping section order intact.
    lines = cleaned.splitlines()
    sections: List[Tuple[str, List[str]]] = []
    cur_head = ""
    cur_body: List[str] = []
    for ln in lines:
        if re.match(r"^#{2,3}\s+", ln):
            if cur_head or cur_body:
                sections.append((cur_head, cur_body))
            cur_head, cur_body = ln, []
        else:
            cur_body.append(ln)
    if cur_head or cur_body:
        sections.append((cur_head, cur_body))

    def _render(secs: List[Tuple[str, List[str]]]) -> str:
        blocks = []
        for head, body in secs:
            body_lines = [b for b in body if b.strip()]
            if head and not body_lines:
                continue
            blocks.append("\n".join(([head] if head else []) + body_lines))
        return "\n\n".join(b for b in blocks if b)

    # Trimming order: lowest durability / historical noise first; protect core intent & decisions longest.
    def _priority(head: str) -> int:
        low = head.lower()
        if "dead" in low:
            return 0
        if "progress" in low:
            return 1
        if "open" in low:
            return 2
        if "key" in low or "finding" in low or "decision" in low:
            return 3
        if "constraint" in low or "preference" in low:
            return 4
        return 5  # Objective / preamble

    for idx in sorted(range(len(sections)), key=lambda i: _priority(sections[i][0])):
        while len(_render(sections)) > max_chars:
            body = [b for b in sections[idx][1] if b.strip()]
            if len(body) <= 1:
                break
            # Drop oldest line in this section (keep newest at the bottom)
            drop_pos = 0
            # Drop "None identified" / boilerplate lines immediately when trimming Dead ends
            none_pos = next((k for k, b in enumerate(body) if re.fullmatch(r"[-*\s]*none(?:\s+identified.*)?\.?", b.strip(), re.I)), None)
            if none_pos is not None:
                drop_pos = none_pos
            del body[drop_pos]
            sections[idx] = (sections[idx][0], body)
        if len(_render(sections)) <= max_chars:
            return _render(sections)

    # Drop empty/secondary sections except Objective/Key findings if still above max_chars
    for idx in sorted(range(len(sections)), key=lambda i: _priority(sections[i][0])):
        if len(_render(sections)) <= max_chars:
            return _render(sections)
        if _priority(sections[idx][0]) <= 2:
            sections[idx] = (sections[idx][0], [])

    out = _render(sections)
    if len(out) <= max_chars:
        return out

    # Final line-safe trim (never slice mid-line unless one giant single line exceeds budget)
    kept_lines: List[str] = []
    used = 0
    for ln in out.splitlines():
        add = len(ln) + (1 if kept_lines else 0)
        if used + add > max_chars:
            break
        kept_lines.append(ln)
        used += add
    if kept_lines:
        return "\n".join(kept_lines).strip()
    return clip(out, max_chars)


def _split_episodic_bullets(
    ep_text: str, fallback_turns: str, fallback_date: str, turn_dates: Optional[Dict[str, str]] = None
) -> List[Dict[str, str]]:
    """Split extracted episodic bullets into per-turn entries whenever explicit [T<n>] tags appear."""
    cleaned = (ep_text or "").strip()
    if not cleaned:
        return []
    groups: List[Dict[str, str]] = []
    cur_turn = ""
    cur_date = ""
    cur_lines: List[str] = []
    dates_map = turn_dates or {}

    for raw in cleaned.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = _TURN_TAG_LINE_RE.search(line)
        if m:
            tag = m.group(1)
            dt = (m.group(2) or "").strip() or dates_map.get(tag, "")
            if cur_lines and cur_turn and cur_turn != tag:
                groups.append({
                    "turns": cur_turn,
                    "date": cur_date or fallback_date,
                    "text": "\n".join(cur_lines),
                })
                cur_lines = []
            cur_turn = tag
            cur_date = dt or cur_date or fallback_date
        cur_lines.append(line)

    if cur_lines:
        groups.append({
            "turns": cur_turn or fallback_turns,
            "date": cur_date or fallback_date,
            "text": "\n".join(cur_lines),
        })
    return groups or [{"turns": fallback_turns, "date": fallback_date, "text": cleaned}]


def _split_segments(prefix: str, body: str, segment_chars: int, date_hint: str = "") -> List[str]:
    """Format ``prefix: body`` or split along line boundaries so no middle content is lost."""
    if len(prefix) + len(body) + 2 <= segment_chars:
        return [f"{prefix}: {body}" if body else f"{prefix}:"]
    usable = max(800, segment_chars - len(prefix) - len(date_hint) - 64)
    chunks: List[str] = []
    cur: List[str] = []
    cur_len = 0
    for line in body.splitlines(keepends=True):
        if len(line) > usable:
            if cur:
                chunks.append("".join(cur))
                cur, cur_len = [], 0
            for i in range(0, len(line), usable):
                chunks.append(line[i:i + usable])
            continue
        if cur and cur_len + len(line) > usable:
            chunks.append("".join(cur))
            cur, cur_len = [], 0
        cur.append(line)
        cur_len += len(line)
    if cur:
        chunks.append("".join(cur))
    total = len(chunks)
    out: List[str] = []
    for idx, piece in enumerate(chunks, start=1):
        tag = f" [part {idx}/{total}]"
        extra = f"{date_hint}\n" if (idx > 1 and date_hint and date_hint not in piece) else ""
        out.append(f"{prefix}{tag}:\n{extra}{piece.strip()}")
    return out


def _split_memory_sections(text: str) -> Tuple[str, str]:
    """Extract ``(active_summary, episodic_bullets)`` from structured summarizer output."""
    m_ep = _EPISODIC_HEADING_RE.search(text)
    m_act = _ACTIVE_HEADING_RE.search(text)
    if m_ep and m_act:
        if m_ep.start() < m_act.start():
            episodic = text[m_ep.end():m_act.start()].strip()
            active = text[m_act.end():].strip()
        else:
            active = text[m_act.end():m_ep.start()].strip()
            episodic = text[m_ep.end():].strip()
        active = re.sub(r"(?m)^###\s+", "## ", active).strip()
        return active, episodic
    if m_ep and not m_act:
        episodic = text[m_ep.end():].strip()
        prefix = text[:m_ep.start()].strip()
        return prefix, episodic
    if m_act:
        active = re.sub(r"(?m)^###\s+", "## ", text[m_act.end():]).strip()
        return active, ""
    return text.strip(), ""


class ContextSummarizer:
    def __init__(self, cfg: Config, llm: Any, emit: Callable[..., None]):
        self.cfg = cfg
        self.llm = llm
        self.emit = emit

    @staticmethod
    def _format_calls(m: Dict[str, Any], arg_chars: int) -> str:
        meta = m.get("_meta") or {}
        full_args = meta.get("full_args") or {}
        items = []
        for idx, c in enumerate(m.get("tool_calls") or []):
            fn = (c or {}).get("function") or {}
            args = full_args.get(idx, full_args.get(str(idx), fn.get("arguments")))
            if isinstance(args, dict):
                raw = json.dumps(args, ensure_ascii=False, default=str)
            else:
                raw = str(args or "")
            items.append(f"{fn.get('name', '?')}({clip(raw, arg_chars)})")
        return "; ".join(items)

    @staticmethod
    def _image_note(m: Dict[str, Any]) -> str:
        meta = m.get("_meta") or {}
        imgs = (meta.get("images") or []) + (meta.get("images_cleared") or [])
        bits = []
        for img in imgs:
            if isinstance(img, dict):
                bits.append(f"[image: {img.get('source_name') or img.get('path')} "
                            f"{img.get('width')}x{img.get('height')} path={img.get('path')}]")
        return ("\n" + "\n".join(bits)) if bits else ""

    @classmethod
    def render_old(cls, msgs: List[Dict[str, Any]], scale: float = 1.0) -> List[str]:
        s = max(1.0, min(3.0, float(scale)))
        lines = []
        for m in msgs:
            meta = m.get("_meta") or {}
            if m["role"] == "user":
                lines.append("USER: " + head_tail(m.get("content") or "", int(2200 * s), int(500 * s)) + cls._image_note(m))
            elif m["role"] == "assistant":
                text = (m.get("content") or "").strip()
                calls = cls._format_calls(m, int(300 * s))
                line = "ASSISTANT: " + head_tail(text, int(1200 * s), int(200 * s))
                reasoning = m.get("reasoning") or m.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning.strip():
                    line += "\n  THINKING: " + head_tail(reasoning.strip(), int(900 * s), int(200 * s))
                if calls:
                    line += f"\n  CALLS: {calls}"
                lines.append(line)
            elif m["role"] == "tool":
                body = meta.get("full") or m.get("content") or ""
                lines.append(f"RESULT[{m.get('tool_name', '?')}]: " + head_tail(body, int(900 * s), int(300 * s)))
        return lines

    @classmethod
    def extract_salience(cls, text: str, role: str = "user", turn_tag: str = "",
                         date_hint: str = "", char_budget: int = 1200) -> str:
        """Deterministic structure-aware digest keeping intent, entities, artifacts, and flow."""
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        if not lines:
            return ""
        picked: List[str] = []
        seen: set[str] = set()
        used = 0

        def _add(ln: str, max_line: int = 180) -> bool:
            nonlocal used
            clean = clip(re.sub(r"\s+", " ", ln), max_line)
            if clean in seen:
                return False
            add = len(clean) + (1 if picked else 0)
            if used + add > char_budget and picked:
                return False
            seen.add(clean)
            picked.append(clean)
            used += add
            return True

        head_n = min(3, len(lines))
        for ln in lines[:head_n]:
            _add(ln)
        tail_start = max(head_n, len(lines) - 2)
        for ln in lines[head_n:tail_start]:
            if _SALIENT_LINE_RE.search(ln):
                if not _add(ln, max_line=150):
                    break
        for ln in lines[tail_start:]:
            _add(ln, max_line=160)

        tag = " | ".join(p for p in (turn_tag, date_hint.replace("Session Date:", "").strip()) if p)
        header = f"[{tag}] " if tag else (f"[{role}] " if role else "")
        return header + "\n".join(picked) if len(picked) > 1 else header + (picked[0] if picked else "")

    @classmethod
    def render_items(cls, msgs: List[Dict[str, Any]], segment_chars: int = 6000) -> List[Tuple[str, str, str]]:
        """Render messages without middle-chopping, returning ``[(turn_tag, date_hint, text), ...]``."""
        items: List[Tuple[str, str, str]] = []
        for m in msgs:
            meta = m.get("_meta") or {}
            seq = meta.get("seq")
            turn_tag = f"T{seq}" if seq else ""
            tag_str = f"[{turn_tag}]" if turn_tag else ""
            role = m.get("role")
            if role == "user":
                body = (meta.get("full") or m.get("content") or "").strip() + cls._image_note(m)
                m_date = _SESSION_DATE_RE.search(body)
                date_hint = f"Session Date: {m_date.group(1).strip()}" if m_date else ""
                for seg in _split_segments(f"USER{tag_str}", body, segment_chars, date_hint):
                    items.append((turn_tag, date_hint, seg))
            elif role == "assistant":
                parts: List[str] = []
                text = (meta.get("full") or m.get("content") or "").strip()
                if text:
                    parts.append(text)
                reasoning = m.get("reasoning") or m.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning.strip():
                    # Keep head + tail of long reasoning while keeping decisions intact.
                    parts.append("THINKING: " + head_tail(reasoning.strip(), 1200, 600))
                calls = cls._format_calls(m, 800)
                if calls:
                    parts.append(f"CALLS: {calls}")
                body = "\n  ".join(parts)
                for seg in _split_segments(f"ASSISTANT{tag_str}", body, segment_chars):
                    items.append((turn_tag, "", seg))
            elif role == "tool":
                body = (meta.get("full") or m.get("content") or "").strip() + cls._image_note(m)
                tool_name = m.get("tool_name", "?")
                spill = f" [spill: {meta['spill']}]" if meta.get("spill") else ""
                prefix = f"RESULT[{tool_name}{'|' + turn_tag if turn_tag else ''}]{spill}"
                for seg in _split_segments(prefix, body, segment_chars):
                    items.append((turn_tag, "", seg))
        return items

    def _summarize_once(self, system: str, prompt: str, num_predict: Optional[int] = None) -> LLMReply:
        """One summarization call with thinking capped so budget goes to the summary."""
        budget = num_predict or self.cfg.summary_tokens
        return self.llm.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            None,
            temperature=0.0,
            num_predict=budget,
            reasoning="none",
        )

    def _call_summarizer(self, prompt: str, num_predict: Optional[int] = None) -> Optional[LLMReply]:
        budget = num_predict or self.cfg.summary_tokens
        try:
            return self._summarize_once(SUMMARIZER_SYSTEM, prompt, num_predict=budget)
        except TypeError:  # adapter without reasoning support: retry plainly
            try:
                return self.llm.chat(
                    [{"role": "system", "content": SUMMARIZER_SYSTEM}, {"role": "user", "content": prompt}],
                    None,
                    temperature=0.0,
                    num_predict=budget,
                )
            except LLMError as exc:
                self.emit("compression", "summarizer_failed", error=str(exc)[:200])
                return None
        except LLMError as exc:
            err_l = str(exc).lower()
            if any(tok in err_l for tok in ("reasoning", "unsupported", "unknown", "invalid", "400")):
                try:
                    return self.llm.chat(
                        [{"role": "system", "content": SUMMARIZER_SYSTEM}, {"role": "user", "content": prompt}],
                        None,
                        temperature=0.0,
                        num_predict=budget,
                    )
                except LLMError as exc2:
                    self.emit("compression", "summarizer_failed", error=str(exc2)[:200])
                    return None
            self.emit("compression", "summarizer_failed", error=str(exc)[:200])
            return None

    def summarize_step(self, previous: str, chunk: str) -> Optional[Tuple[str, str]]:
        """Return ``(active_summary, episodic_facts)`` or ``None`` on failure/rejection."""
        max_sum = int(self.cfg.max_summary_chars or 4000)
        word_target = max(180, int(max_sum / 8.5))
        prompt = (
            "Update the agent's working memory from NEW EVENTS.\n\n"
            "Output TWO markdown sections in this exact order:\n\n"
            "## Episodic facts (new events only)\n"
            "- Extract ALL concrete new facts from NEW EVENTS as compact, self-contained bullets.\n"
            "- Prefix EVERY bullet with its exact turn tag [T...] and date when available (e.g. '- [T12 | 2023/05/20] ...'); "
            "emit separate bullets per turn/topic so side discussions are never omitted.\n"
            "- Include: session/event dates, user intents & preferences, assistant answers/recommendations, "
            "exact names, numbers, quantities, IDs, file paths, URLs, edits made, verification results, and spill paths.\n"
            "- Preserve facts, numbers and text read from attached/viewed images, noting the image filename.\n"
            "- For updates/changes, keep BOTH old and new values with their dates (e.g. 'old -> new').\n\n"
            "## Active working memory\n"
            f"- Merge PREVIOUS MEMORY with NEW EVENTS (STRICT limit: <= {word_target} words and <= {max_sum} chars).\n"
            "- Update ### Objective to reflect the latest active request/topic rather than staying frozen on finished older sessions.\n"
            "- Keep active goals/intent, flow stage, constraints/preferences, verified state/artifacts, key decisions, and open items.\n"
            "- Put completed topic shifts into Episodic facts (not Dead ends). Reserve ### Dead ends strictly for failed attempts, errors, or rejected options.\n"
            "- If space is tight, prune completed trivia rather than constraints, decisions, entities, or artifacts.\n"
            "- Use subsections: ### Objective, ### Constraints & preferences, ### Progress & verified state, "
            "### Key findings & decisions, ### Open items & next step, ### Dead ends.\n\n"
            f"PREVIOUS MEMORY:\n{previous or '(none)'}\n\nNEW EVENTS:\n{chunk}\n\nUPDATED MEMORY:"
        )
        reply = self._call_summarizer(prompt)
        if reply is None:
            return None
        text = strip_think(reply.message.get("content") or "")
        text = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", text).strip()
        if len(text) < 80:
            self.emit(
                "compression", "summary_rejected", chars=len(text),
                reasoning_chars=len(reply.reasoning or ""),
                finish_reason=reply.finish_reason,
            )
            return None
        if reply.is_truncated:
            retry_budget = max(int(self.cfg.summary_tokens or 1500), 2200)
            again = self._call_summarizer(
                "Your previous output was cut off at the token limit. Rewrite concisely so BOTH "
                "'## Episodic facts (new events only)' and ALL subsections of '## Active working memory' "
                f"(under {max_sum} chars) finish completely while keeping all exact dates, names, numbers, and paths:\n\n" + text,
                num_predict=retry_budget,
            )
            if again is not None:
                recovered = strip_think(again.message.get("content") or "")
                recovered = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", recovered).strip()
                if len(recovered) >= 80 and (not again.is_truncated or len(recovered) > len(text)):
                    text = recovered
        active, episodic = _split_memory_sections(text)
        if not active:
            active = text
        if len(active) > max_sum:
            condense = self._call_summarizer(
                f"Condense STRICTLY under {max_sum} chars (~{max(160, int(word_target * 0.8))} words), "
                "keeping the same ### headings, user intents, constraints, key decisions/facts, artifacts, and dates; "
                "drop completed verbose details first:\n\n" + active
            )
            shorter = strip_think(condense.message.get("content") or "") if condense else ""
            shorter = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", shorter).strip()
            active = shorter if 80 <= len(shorter) < len(active) else active
        if len(active) > max_sum:
            active = _trim_summary_sections(active, max_sum)
        return active, episodic

    def summarize(self, previous: str, chunk: str) -> Optional[str]:
        res = self.summarize_step(previous, chunk)
        if res is None:
            return None
        active, _episodic = res
        return active

    @staticmethod
    def _turns_range(tags: List[str]) -> str:
        nums = [int(t[1:]) for t in tags if t.startswith("T") and t[1:].isdigit()]
        if not nums:
            return ""
        lo, hi = min(nums), max(nums)
        return f"T{lo}" if lo == hi else f"T{lo}-T{hi}"

    def fold_state(self, old: List[Dict[str, Any]], previous: str, use_llm: bool) -> Tuple[str, List[Dict[str, str]]]:
        """Fold ``old`` messages into ``(updated_active_summary, new_episodic_entries)``."""
        pred = int(self.cfg.summary_tokens or 1500)
        avail_tok = max(1500, int((self.cfg.num_ctx - pred) * self.cfg.safety_margin))
        max_sum = int(self.cfg.max_summary_chars or 4000)
        from .token_counter import TokenCounter
        _tc = TokenCounter()
        chunk_tok_budget = max(800, int(avail_tok * 0.6) - _tc.text("x" * max_sum) - 600)
        chunk_chars = max(3000, min(24_000, int(avail_tok * 2.2) - max_sum - 3000))
        segment_chars = max(2500, min(7000, chunk_chars // 2))

        items = self.render_items(old, segment_chars=segment_chars)
        turn_dates: Dict[str, str] = {}
        chunks: List[Tuple[str, str, str]] = []
        cur_lines: List[str] = []
        cur_tags: List[str] = []
        cur_dates: List[str] = []
        size = 0
        tok_size = 0
        for tag, date_hint, text in items:
            if tag and date_hint:
                turn_dates[tag] = date_hint.replace("Session Date:", "").strip()
            item_tok = _tc.text(text)
            if cur_lines and (size + len(text) > chunk_chars or tok_size + item_tok > chunk_tok_budget):
                chunks.append((self._turns_range(cur_tags), cur_dates[-1] if cur_dates else "", "\n".join(cur_lines)))
                cur_lines, cur_tags, cur_dates, size, tok_size = [], [], [], 0, 0
            cur_lines.append(text)
            if tag:
                cur_tags.append(tag)
            if date_hint:
                cur_dates.append(date_hint.replace("Session Date:", "").strip())
            size += len(text) + 1
            tok_size += item_tok + 1
        if cur_lines:
            chunks.append((self._turns_range(cur_tags), cur_dates[-1] if cur_dates else "", "\n".join(cur_lines)))

        state = previous
        episodic_entries: List[Dict[str, str]] = []
        for turns_label, date_label, chunk in chunks:
            res = self.summarize_step(state, chunk) if use_llm else None
            if res is None:  # mechanical digest: lossy but never crashes and never overflows
                digest = self.extract_salience(chunk, char_budget=min(1400, max(500, max_sum // 2)))
                if not digest:
                    digest = "\n".join(clip(ln.replace("\n", " "), 140) for ln in chunk.split("\n") if ln.strip())
                prev_auto_m = re.search(r"## Auto-digest[^\n]*\n(.*)", state, flags=re.S)
                base_prev = re.sub(r"\n*## Auto-digest.*", "", state, flags=re.S).strip()
                merged_digest = digest
                if prev_auto_m and prev_auto_m.group(1).strip():
                    existing_lines = [ln.strip() for ln in prev_auto_m.group(1).splitlines() if ln.strip()]
                    new_lines = [ln.strip() for ln in digest.splitlines() if ln.strip()]
                    seen = set(existing_lines)
                    merged_lines = existing_lines + [ln for ln in new_lines if ln not in seen]
                    merged_digest = "\n".join(merged_lines)
                auto_sec = "## Auto-digest (summarizer unavailable)\n" + merged_digest
                combined = (base_prev + "\n\n" + auto_sec).strip() if base_prev else auto_sec
                state = _trim_summary_sections(combined, max_sum)
                if digest:
                    episodic_entries.append({
                        "turns": turns_label,
                        "date": date_label,
                        "text": digest,
                    })
            else:
                state, ep_text = res
                if ep_text:
                    episodic_entries.extend(
                        _split_episodic_bullets(ep_text, turns_label, date_label, turn_dates)
                    )
        return state, episodic_entries

    def distill_overflow(
        self,
        msg: Dict[str, Any],
        previous: str,
        use_llm: bool = True,
        preview_budget: int = 1600,
    ) -> Tuple[str, List[Dict[str, str]], str]:
        """Distill a single oversized message before emergency truncation.

        Returns ``(updated_summary, episodic_entries, inline_preview)``. Uses the LLM
        when available so user intent, conversational flow, artifacts, and knowledge are
        preserved immediately; gracefully falls back to ``extract_salience``.
        """
        meta = msg.get("_meta") or {}
        seq = meta.get("seq")
        turn_tag = f"T{seq}" if seq else ""
        full_text = (meta.get("full") or msg.get("content") or "").strip()
        m_date = _SESSION_DATE_RE.search(full_text)
        date_hint = m_date.group(1).strip() if m_date else ""
        salience = self.extract_salience(
            full_text,
            role=str(msg.get("role") or "user"),
            turn_tag=turn_tag,
            date_hint=date_hint,
            char_budget=max(700, min(preview_budget, 1500)),
        )
        if not use_llm:
            entries = (
                [{"turns": turn_tag, "date": date_hint, "text": salience}]
                if salience else []
            )
            return previous, entries, salience

        # Temporarily summarize the full message through fold_state(use_llm=True)
        # so multi-part messages never lose their middle. If LLM fails, fold_state
        # automatically produces a structured Auto-digest without raising.
        state, entries = self.fold_state([msg], previous, use_llm=True)
        if entries:
            bullets = "\n".join(e.get("text", "") for e in entries if e.get("text"))
            preview = clip(bullets, preview_budget)
        else:
            preview = salience
        return state, entries, preview

    def fold(self, old: List[Dict[str, Any]], previous: str, use_llm: bool) -> str:
        state, _episodic = self.fold_state(old, previous, use_llm)
        return state
