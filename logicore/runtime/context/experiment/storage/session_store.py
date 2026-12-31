"""Session storage: transcript, episodic archive, snapshot, spill files and retention pruning."""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import json
import os
import re
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..config import Config
from ..utilities.files import atomic_write_bytes
from ..utilities.text import around

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "by", "did", "do", "does",
    "for", "from", "had", "has", "have", "how", "i", "in", "is", "it", "me", "my",
    "of", "on", "or", "our", "the", "this", "that", "to", "was", "were", "what",
    "when", "where", "which", "who", "with", "you", "your",
})


def _dumps_jsonl(record: Dict[str, Any]) -> str:
    """Serialize one JSONL record while escaping Unicode line separators."""
    raw = json.dumps(record, ensure_ascii=False, default=str)
    return raw.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _read_jsonl_records(path: str) -> List[Dict[str, Any]]:
    """Read JSONL splitting strictly on LF so U+2028/U+2029 inside strings stay intact."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            raw = handle.read()
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _best_snippet_pos(text: str, low: str, terms: List[str], fallback: int = 0) -> int:
    """Locate the offset in ``text`` where the highest concentration of query terms occurs."""
    if len(terms) <= 1 or len(text) <= 280:
        return fallback
    anchors: List[tuple[int, str]] = []
    for t in terms:
        idx = low.find(t)
        while idx != -1 and len(anchors) < 40:
            anchors.append((idx, t))
            idx = low.find(t, idx + max(1, len(t)))
    if not anchors:
        return fallback
    best_pos, best_score = fallback, -1
    for pos, _ in anchors:
        win_lo, win_hi = max(0, pos - 120), min(len(low), pos + 160)
        window = low[win_lo:win_hi]
        distinct = sum(1 for t in terms if t in window)
        if distinct > best_score:
            best_score, best_pos = distinct, pos
    return best_pos


def _normalize_regex_pattern(q: str) -> str:
    """Safely prepare a user/agent query for regex compilation without breaking $5 or |EP|."""
    # Escape currency-like $ followed by digits/words so "$5" isn't treated as EOL anchor
    safe = re.sub(r"\$(?=\w)", r"\\$", q)
    if "|" not in safe:
        # Only use raw regex when intentional regex metacharacters are present
        if not re.search(r"(?:\\b|\\d|\\w|\\s|\.\*|\[[^\]]+\]|\([^)]+\))", safe):
            return re.escape(q)
        return safe
    branches: List[str] = []
    seen = set()
    for raw in safe.split("|"):
        part = raw.strip()
        if not part or part in seen:
            continue
        seen.add(part)
        if len(part) <= 3 and part.isalnum():
            branches.append(rf"(?<![A-Za-z0-9]){re.escape(part)}s?(?![A-Za-z0-9])")
        else:
            branches.append(part)
    return "|".join(branches) if branches else re.escape(q)


def _compile_query(query: str) -> Tuple[Optional[re.Pattern[str]], List[str]]:
    """Compile a search regex plus fallback normalized keyword tokens."""
    q = (query or "").strip()
    if not q:
        return None, []
    pattern = _normalize_regex_pattern(q)
    try:
        rx = re.compile(pattern, re.I)
    except re.error:
        rx = re.compile(re.escape(q), re.I)
    import unicodedata
    raw_tokens = []
    for tok in re.findall(r"[$₹€£]\d+(?:[.,]\d+)?|[^\s,;:!?()\[\]{}\"'<>=+|\\]+", q):
        low_t = tok.strip(".").lower()
        if len(low_t) >= 2 and any(unicodedata.category(ch)[0] in ("L", "N") for ch in low_t):
            raw_tokens.append(low_t)
    terms = [t for t in dict.fromkeys(raw_tokens) if t not in _STOPWORDS] or list(dict.fromkeys(raw_tokens))
    return rx, terms


def _match_text(text: str, rx: Optional[re.Pattern[str]], terms: List[str]) -> Tuple[float, str]:
    """Return ``(score, snippet)`` combining exact regex hits and weighted keyword overlap."""
    if not text or (rx is None and not terms):
        return 0.0, ""
    low = text.lower()
    m = rx.search(text) if rx is not None else None
    if m is not None:
        # Reward matches that also co-occur with multiple query terms inside the document
        extra_terms = sum(1 for t in terms if t in low) if terms else 0
        pos = _best_snippet_pos(text, low, terms, fallback=m.start())
        return 10.0 + min(2.0, len(m.group(0)) / 20.0) + min(2.0, extra_terms * 0.25), around(text, pos, width=280)
    if not terms:
        return 0.0, ""
    word_score = 0.0
    matched_terms: List[str] = []
    strong_single = False
    for t in terms:
        weight = 1.25 if (len(t) >= 5 or any(ch.isdigit() for ch in t)) else 0.75
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(t)}s?(?![A-Za-z0-9])", low):
            matched_terms.append(t)
            word_score += weight
            if len(t) >= 5 or any(ch.isdigit() for ch in t):
                strong_single = True
        elif len(t) >= 4 and t in low:
            matched_terms.append(t)
            word_score += weight * 0.6

    if not matched_terms:
        return 0.0, ""
    if len(terms) == 1:
        pos = low.find(matched_terms[0])
        return word_score, around(text, max(0, pos), width=280)
    if len(matched_terms) < 2 and not strong_single:
        return 0.0, ""
    # Multi-term hits score >= 1.5; single strong keyword falls strictly below multi-term hits (~0.45-0.75)
    if len(matched_terms) == 1:
        score = 0.45
    else:
        score = 1.0 + (len(matched_terms) / len(terms)) + min(2.0, word_score * 0.25)
    pos = _best_snippet_pos(text, low, matched_terms, fallback=max(0, low.find(matched_terms[0])))
    return score, around(text, pos, width=280)


class SessionStore:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        # No makedirs here: constructing a store must not write to disk.
        # The root/session dirs are created lazily by the writers below
        # (and by new_session/open_session, which are explicit lifecycle
        # operations).
        self.root = os.path.join(cfg.home, "sessions")
        self.sid = ""
        self.dir = ""
        self._transcript_seq = 0

    def _ensure_dir(self) -> None:
        """Create the session dir on first write (never on construction/read)."""
        if self.dir:
            os.makedirs(self.dir, exist_ok=True)

    @property
    def spill_dir(self) -> str:
        return os.path.join(self.dir, "spill")

    @property
    def attachments_dir(self) -> str:
        return os.path.join(self.dir, "attachments")

    def save_attachment(self, data: bytes, ext: str) -> str:
        """Store processed image bytes under their content hash; return attachments/<name>."""
        import hashlib

        digest = hashlib.sha256(data).hexdigest()[:16]
        safe_ext = ext if ext.startswith(".") and ext[1:].isalnum() else ".png"
        fname = digest + safe_ext
        os.makedirs(self.attachments_dir, exist_ok=True)
        path = os.path.join(self.attachments_dir, fname)
        if not os.path.isfile(path):
            atomic_write_bytes(path, data)
        return "attachments/" + fname

    def attachment_path(self, rel: str) -> str:
        """Absolute path for an attachments/<name> descriptor (traversal-safe)."""
        base = os.path.basename(str(rel or ""))
        return os.path.join(self.attachments_dir, base)

    def attachment_data_url(self, desc: Dict[str, Any]) -> Optional[str]:
        import base64

        path = self.attachment_path(str((desc or {}).get("path") or ""))
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except OSError:
            return None
        mime = str((desc or {}).get("mime") or "image/png")
        return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")

    @property
    def transcript_path(self) -> str:
        return os.path.join(self.dir, "transcript.jsonl")

    @property
    def episodic_path(self) -> str:
        return os.path.join(self.dir, "episodic_archive.jsonl")

    def new_session(self) -> str:
        self.sid = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        self.dir = os.path.join(self.root, self.sid)
        self._transcript_seq = 0
        os.makedirs(self.spill_dir, exist_ok=True)
        return self.sid

    def open_session(self, sid: str) -> bool:
        from logicore.storage.utils import resolve_under_root, validate_identifier

        try:
            safe_sid = validate_identifier(sid, "session_id")
            path = str(resolve_under_root(Path(self.root), safe_sid))
        except ValueError:
            return False
        if not os.path.isfile(os.path.join(path, "state.json")):
            return False
        self.sid, self.dir = safe_sid, path
        os.makedirs(self.spill_dir, exist_ok=True)
        self._transcript_seq = len(_read_jsonl_records(self.transcript_path))
        return True

    def latest(self) -> Optional[str]:
        try:
            names = sorted((n for n in os.listdir(self.root)
                            if os.path.isfile(os.path.join(self.root, n, "state.json"))), reverse=True)
        except OSError:
            return None
        return names[0] if names else None

    def _started_at(self, sid: str) -> Optional[datetime]:
        """Parse the ``YYYYMMDD-HHMMSS-xxxx`` prefix into a local datetime."""
        try:
            return datetime.strptime(sid[:15], "%Y%m%d-%H%M%S")
        except ValueError:
            return None

    def list_sessions(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Saved sessions, newest first, with timestamps and a short preview.

        Each item: ``sid``, ``started`` (local datetime), ``saved`` (snapshot
        time if present), ``messages``, ``model``, ``preview``.
        """
        items: List[Dict[str, Any]] = []
        try:
            names = os.listdir(self.root)
        except OSError:
            return items
        for name in names:
            if self.is_tombstoned(name):
                continue
            state_path = os.path.join(self.root, name, "state.json")
            if not os.path.isfile(state_path):
                continue
            started = self._started_at(name)
            if started is None:
                try:
                    started = datetime.fromtimestamp(os.path.getmtime(state_path))
                except OSError:
                    continue
            data: Dict[str, Any] = {}
            try:
                with open(state_path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                data = {}
            history = data.get("history") or []
            preview = ""
            for msg in history:
                if (msg or {}).get("role") == "user":
                    text = " ".join(str((msg.get("content") or "")).split())
                    if text:
                        preview = text[:70]
                        break
            items.append({
                "sid": name,
                "started": started,
                "saved": data.get("saved"),
                "messages": len(history),
                "model": data.get("model") or "",
                "preview": preview,
            })
        items.sort(key=lambda item: item["started"], reverse=True)
        return items[:limit] if limit else items

    def append_transcript(self, record: Dict[str, Any]) -> int:
        self._transcript_seq += 1
        seq = self._transcript_seq
        payload = dict(record)
        payload.setdefault("seq", seq)
        if self.is_tombstoned(self.sid):
            return seq  # deleted session: drop transcript writes silently
        try:
            self._ensure_dir()
            with open(self.transcript_path, "a", encoding="utf-8") as handle:
                handle.write(_dumps_jsonl(payload) + "\n")
        except OSError:
            logger.debug("Ignored exception in logicore/runtime/context/experiment/storage/session_store.py:%d", 321, exc_info=True)
        return seq

    def transcript_count(self) -> int:
        records = _read_jsonl_records(self.transcript_path)
        if records:
            self._transcript_seq = max(self._transcript_seq, len(records))
        return len(records)

    @staticmethod
    def _searchable_record_text(rec: Dict[str, Any]) -> str:
        msg = rec.get("msg") or {}
        parts = [str(msg.get("content") or "")]
        for img in ((msg.get("_meta") or {}).get("images") or []):
            if isinstance(img, dict):
                parts.append(f"image {img.get('source_name', '')} {img.get('path', '')} "
                             f"{img.get('width', '')}x{img.get('height', '')}")
        if msg.get("tool_name"):
            parts.append(str(msg["tool_name"]))
        for call in msg.get("tool_calls") or []:
            fn = (call or {}).get("function") or {}
            parts.append(str(fn.get("name") or ""))
            args = fn.get("arguments")
            if args:
                parts.append(json.dumps(args, ensure_ascii=False, default=str) if not isinstance(args, str) else args)
        return "\n".join(p for p in parts if p)

    def read_transcript(self, start: int = 1, limit: int = 10) -> List[Dict[str, Any]]:
        """Read 1-based transcript records ``[start .. start + limit - 1]``."""
        records = _read_jsonl_records(self.transcript_path)
        start = max(1, int(start))
        limit = max(1, int(limit))
        out: List[Dict[str, Any]] = []
        for idx, rec in enumerate(records, start=1):
            seq = int(rec.get("seq") or idx)
            if seq < start:
                continue
            item = dict(rec)
            item["seq"] = seq
            out.append(item)
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def _is_history_tool_echo(msg: Dict[str, Any]) -> bool:
        """True if this message is only a prior history-tool lookup or its returned output."""
        if msg.get("role") == "tool" and msg.get("tool_name") in ("search_history", "read_history"):
            return True
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            names = {((c or {}).get("function") or {}).get("name") for c in msg["tool_calls"]}
            if names and names <= {"search_history", "read_history"}:
                return True
        return False

    def search_transcript(
        self,
        query: str,
        role: str = "all",
        max_hits: int = 12,
        before_seq: Optional[int] = None,
        skip_self_tools: bool = True,
    ) -> List[Dict[str, Any]]:
        """Search archived and live turns in ``transcript.jsonl``."""
        rx, terms = _compile_query(query)
        if rx is None and not terms:
            return []
        want_role = (role or "all").strip().lower()
        records = _read_jsonl_records(self.transcript_path)
        hits: List[Dict[str, Any]] = []
        for idx, rec in enumerate(records, start=1):
            seq = int(rec.get("seq") or idx)
            if before_seq is not None and seq >= int(before_seq):
                continue
            msg = rec.get("msg") or {}
            if skip_self_tools and self._is_history_tool_echo(msg):
                continue
            mrole = str(msg.get("role") or "")
            if want_role != "all" and mrole != want_role:
                continue
            text = self._searchable_record_text(rec)
            score, snippet = _match_text(text, rx, terms)
            if score <= 0:
                continue
            hits.append({
                "source": "transcript",
                "seq": seq,
                "ts": rec.get("ts") or "",
                "role": mrole,
                "tool_name": msg.get("tool_name") or "",
                "spill": (msg.get("_meta") or {}).get("spill") or "",
                "score": score,
                "snippet": snippet.replace("\n", " "),
            })
        hits.sort(key=lambda h: (h["score"], h["seq"]), reverse=True)
        return hits[:max(1, int(max_hits))]

    def append_episodic(self, entries: List[Dict[str, Any]]) -> None:
        if not entries or not self.dir:
            return
        try:
            self._ensure_dir()
            with open(self.episodic_path, "a", encoding="utf-8") as handle:
                for entry in entries:
                    handle.write(_dumps_jsonl(entry) + "\n")
        except OSError:
            logger.debug("Ignored exception in logicore/runtime/context/experiment/storage/session_store.py:%d", 427, exc_info=True)

    def read_episodic(self) -> List[Dict[str, Any]]:
        return _read_jsonl_records(self.episodic_path)

    def search_episodic(self, query: str, max_hits: int = 10) -> List[Dict[str, Any]]:
        rx, terms = _compile_query(query)
        if rx is None and not terms:
            return []
        hits: List[Dict[str, Any]] = []
        for idx, entry in enumerate(self.read_episodic(), start=1):
            body = " ".join(
                str(entry.get(k) or "") for k in ("turns", "date", "key", "text")
            ).strip()
            score, snippet = _match_text(body, rx, terms)
            if score <= 0:
                continue
            hits.append({
                "source": "episodic",
                "idx": idx,
                "turns": entry.get("turns") or "",
                "date": entry.get("date") or "",
                "score": score,
                "snippet": snippet.replace("\n", " "),
            })
        hits.sort(key=lambda h: (h["score"], h["idx"]), reverse=True)
        return hits[:max(1, int(max_hits))]

    def search_spills(self, query: str, max_hits: int = 8) -> List[Dict[str, Any]]:
        rx, terms = _compile_query(query)
        if (rx is None and not terms) or not self.dir or not os.path.isdir(self.spill_dir):
            return []
        hits: List[Dict[str, Any]] = []
        try:
            names = sorted(os.listdir(self.spill_dir))
        except OSError:
            return []
        for name in names:
            if name.startswith(("search_history_", "read_history_")):
                continue
            path = os.path.join(self.spill_dir, name)
            if not os.path.isfile(path):
                continue
            try:
                if os.path.getsize(path) > 5 * 1024 * 1024:
                    continue
                with open(path, "r", encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            score, snippet = _match_text(text, rx, terms)
            if score <= 0:
                continue
            hits.append({
                "source": "spill",
                "path": f"spill/{name}",
                "chars": len(text),
                "score": score,
                "snippet": snippet.replace("\n", " "),
            })
        hits.sort(key=lambda h: h["score"], reverse=True)
        return hits[:max(1, int(max_hits))]

    def append_context_event(self, record: Dict[str, Any]) -> None:
        """Persist one context-maintenance pass for later analysis."""
        if not self.dir:
            return
        try:
            self._ensure_dir()
            with open(os.path.join(self.dir, "context_events.jsonl"), "a", encoding="utf-8") as handle:
                handle.write(_dumps_jsonl(record) + "\n")
        except OSError:
            logger.debug("Ignored exception in logicore/runtime/context/experiment/storage/session_store.py:%d", 499, exc_info=True)

    def read_context_events(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Load the newest context-maintenance records for this session."""
        return _read_jsonl_records(os.path.join(self.dir, "context_events.jsonl"))[-limit:]

    def tombstone_path(self, sid: str) -> str:
        """Marker file for a deleted session (shared across servers/processes)."""
        from logicore.storage.utils import validate_identifier

        safe_sid = validate_identifier(sid, "session_id")
        return os.path.join(self.root, ".deleted-" + safe_sid)

    def is_tombstoned(self, sid: str) -> bool:
        if not sid:
            return False
        try:
            return os.path.isfile(self.tombstone_path(sid))
        except ValueError:
            return False

    def save_snapshot(self, data: Dict[str, Any]) -> None:
        try:
            # Never resurrect a deleted session: another server/process sharing
            # this disk may have deleted it while this one still holds it active.
            if self.is_tombstoned(self.sid):
                return
            payload = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
            atomic_write_bytes(os.path.join(self.dir, "state.json"), payload)
        except OSError:
            logger.debug("Ignored exception in logicore/runtime/context/experiment/storage/session_store.py:%d", 529, exc_info=True)

    def load_snapshot(self) -> Optional[Dict[str, Any]]:
        try:
            with open(os.path.join(self.dir, "state.json"), "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def prune(self, days: int) -> None:
        if days <= 0:
            return
        cutoff = time.time() - days * 86400
        try:
            for name in os.listdir(self.root):
                path = os.path.join(self.root, name)
                if path != self.dir and os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                    shutil.rmtree(path, ignore_errors=True)
        except OSError:
            logger.debug("Ignored exception in logicore/runtime/context/experiment/storage/session_store.py:%d", 548, exc_info=True)
