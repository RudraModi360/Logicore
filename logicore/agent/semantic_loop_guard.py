"""Semantic loop guard with eviction-epoch invalidation, line coverage, oscillation, and result ledger.

Directly ported from ``context_agent/agent.py`` and wired to Logicore's
``FileTracker``, ``WorkingState``, ``FreshnessStrategy``, ``SessionStore``,
and OS-agnostic ``shell_classifier``.

Supports both Logicore parameter names (``file_path``, ``start_line``/``end_line``,
``directory``, ``keyword``, ``user_input``, ``url_fetch``) and ``context_agent``
aliases (``path``, ``offset``/``limit``, ``dir``, ``pattern``, ``query``, ``fetch_url``).
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from logicore.agent.shell_classifier import (
    BASH_TOOLS,
    bash_command,
    bash_modifies_files,
    bash_reads_file,
    candidate_files,
    canonical_path,
    extract_shell_read_ranges,
    is_noop_env_probe,
    is_read_only_bash,
    normalize_bash_output,
    single_file_candidate,
)
from logicore.runtime.context.experiment.utilities.files import (
    file_version,
    merge_ranges,
    path_key,
)
from logicore.runtime.context.experiment.utilities.text import clip, short_args

# Read-only tools across Logicore and context_agent.
READ_ONLY_TOOLS = frozenset({
    "read_file",
    "search_text",
    "search_files",
    "list_files",
    "view_image",
    "web_search",
    "url_fetch",
    "fetch_url",
    "image_search",
    "datetime",
    "read_document",
    "media_search",
    "list_processes",
    "get_process_info",
    "get_process_output",
    "tail_process_output",
    "view_plan",
    "task_get",
    "task_list",
    "task_next",
    "list_cron_jobs",
    "get_crons",
    "search_history",
    "read_history",
})

WORKSPACE_WRITE_TOOLS = frozenset({"write_file", "write_file_chunked", "edit_file"})
BOOKKEEPING_TOOLS = frozenset({
    "update_plan",
    "mark_milestone",
    "save_note",
    "search_history",
    "read_history",
    "notes",
    "view_plan",
    "update_plan_progress",
    "task_update",
    "task_list",
    "task_get",
    "task_next",
})
STATE_BOOKKEEPING_TOOLS = frozenset({
    "update_plan",
    "mark_milestone",
    "save_note",
    "notes",
    "update_plan_progress",
    "task_update",
})
SCREENSHOT_TOOLS = frozenset({"take_screenshot"})
UI_MUTATION_TOOLS = frozenset({"computer"})


def _get_file_arg(args: Dict[str, Any]) -> Optional[str]:
    for key in ("file_path", "path", "filename"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _get_dir_arg(args: Dict[str, Any]) -> str:
    for key in ("directory", "dir", "path"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return "."


def _get_pattern_arg(args: Dict[str, Any]) -> str:
    for key in ("pattern", "keyword"):
        val = args.get(key)
        if val is not None:
            return str(val)
    return ""


def _get_query_arg(args: Dict[str, Any]) -> str:
    for key in ("query", "user_input"):
        val = args.get(key)
        if val is not None:
            return str(val)
    return ""


def is_read_only_tool(
    name: str,
    args: Any,
    tool_lookup: Optional[Callable[[str], Any]] = None,
) -> bool:
    """Whether ``(name, args)`` is a read-only inspection call."""
    if name in READ_ONLY_TOOLS:
        return True
    if name in BASH_TOOLS:
        return is_read_only_bash(bash_command(name, args))
    if callable(tool_lookup):
        try:
            tool = tool_lookup(name)
            if tool is not None and hasattr(tool, "is_read_only"):
                return bool(tool.is_read_only(args if isinstance(args, dict) else {}))
        except Exception:
            logger.debug("Ignored exception in logicore/agent/semantic_loop_guard.py:%d", 144, exc_info=True)
    return False


def loop_key(name: str, args: Any) -> str:
    """Significant-parameters identity key: cosmetic args never reset repeat counts."""
    if not isinstance(args, dict):
        args = {}
    if name in BASH_TOOLS:
        cmd = bash_command(name, args)
        if cmd:
            cmd = re.sub(r"\s*2>(?:&1|/dev/null|\$null|NUL)\b", "", cmd, flags=re.I).strip()
            cmd = re.sub(r"^pwd\s*&&\s*", "", cmd)
            if "curl" in cmd.lower():
                cmd = re.sub(r"\s--max-time\s*\S+", "", cmd)
                cmd = re.sub(r"\s--connect-timeout\s*\S+", "", cmd)
                cmd = re.sub(r"\s-m\s*\d+", "", cmd)
                cmd = re.sub(r"\s-m\d+\b", "", cmd)
            cmd = re.sub(r"\S*[/\\]spill[/\\]([^\s'\"]+)", r"spill/\1", cmd)
            cmd = re.sub(r"\s+", " ", cmd)
            cwd = args.get("cwd") or args.get("working_dir") or "."
            return f"bash:{cmd}:{cwd}"

    # Normalize tool aliases for identity comparison.
    canon_name = "url_fetch" if name == "fetch_url" else name
    cleaned = dict(args)
    cleaned.pop("step_hint", None)
    if canon_name in ("search_text", "search_files"):
        cleaned.pop("context_lines", None)
        cleaned.pop("max_results", None)
    # Canonicalize path-like fields across Logicore & context_agent spellings.
    if canon_name in ("read_file", "write_file", "write_file_chunked", "edit_file", "delete_file"):
        farg = _get_file_arg(cleaned)
        if farg:
            cleaned.pop("path", None)
            cleaned.pop("filename", None)
            cleaned["file_path"] = canonical_path(farg)
    else:
        for pkey in ("path", "file_path", "directory", "dir"):
            if isinstance(cleaned.get(pkey), str):
                cleaned[pkey] = canonical_path(cleaned[pkey])
    if canon_name == "search_text" and "keyword" in cleaned and "pattern" not in cleaned:
        cleaned["pattern"] = cleaned.pop("keyword")
    if canon_name == "web_search" and "user_input" in cleaned and "query" not in cleaned:
        cleaned["query"] = cleaned.pop("user_input")
    if canon_name in ("list_files", "search_files", "search_text") and "path" in cleaned and "directory" not in cleaned:
        cleaned["directory"] = cleaned.pop("path")
    return canon_name + json.dumps(cleaned, sort_keys=True, default=str)


def coarse_target(name: str, args: Any, cmd: str = "", base_dir: Optional[str] = None) -> str:
    """What a call is *about*, regardless of tool spelling or exact parameters."""
    if not isinstance(args, dict):
        args = {}
    if name == "search_text":
        return f"search_text:{canonical_path(_get_dir_arg(args), base_dir=base_dir)}:{_get_pattern_arg(args)}"
    if name == "view_image" and args.get("path"):
        base_img = "image:" + canonical_path(args["path"], base_dir=base_dir)
        if args.get("w") and args.get("h"):
            cspace = str(args.get("coord_space") or "pixels").strip().lower()
            return f"{base_img}:{args.get('x', 0)},{args.get('y', 0)},{args.get('w', 0)},{args.get('h', 0)},{cspace}"
        return base_img
    if name in ("read_file", "write_file", "write_file_chunked", "edit_file", "delete_file"):
        farg = _get_file_arg(args)
        if farg:
            return "file:" + canonical_path(farg, base_dir=base_dir)
    if name == "search_files":
        return f"search:{canonical_path(_get_dir_arg(args), base_dir=base_dir)}:{_get_pattern_arg(args)}"
    if name == "list_files":
        return "dir:" + canonical_path(_get_dir_arg(args), base_dir=base_dir)
    if name in ("url_fetch", "fetch_url"):
        return "url:" + str(args.get("url") or "")
    if name == "web_search":
        return "web:" + " ".join(_get_query_arg(args).split()).lower()
    if name in BASH_TOOLS:
        actual_cmd = cmd or bash_command(name, args)
        files = candidate_files(actual_cmd, base_dir=base_dir)
        if files:
            return "file:" + "|".join(files)
        norm = re.sub(r"\s+", " ", actual_cmd.strip())[:160]
        return "bash:" + norm
    if name == "save_note" and isinstance(args.get("key"), str) and args["key"].strip():
        return f"save_note:{args['key'].strip()[:40]}"
    return name


def output_line_numbers(text: str) -> List[int]:
    """Line numbers explicitly shown in tool output (grep/search/read formats)."""
    nums: List[int] = []
    for ln in (text or "").splitlines():
        m = re.match(r"\s*(\d+)[|:]", ln) or re.search(r":(\d+)[:|]", ln) or re.match(r".*-(\d+)-", ln)
        if m:
            nums.append(int(m.group(1)))
        if len(nums) >= 200:
            break
    return nums


def result_digest(name: str, text: str) -> str:
    if name in BASH_TOOLS:
        norm = normalize_bash_output(text)
    else:
        norm = text or ""
    return hashlib.sha1(norm.encode("utf-8", "replace")).hexdigest()


def error_signature(name: str, text: str) -> str:
    """Normalized signature of the failing error core across varying args/flags."""
    norm = normalize_bash_output(text) if name in BASH_TOOLS else (text or "")
    norm = re.sub(r'(File "[^"]+", line )\d+', r"\1<N>", norm)
    lines = [ln.strip() for ln in norm.splitlines() if ln.strip()]
    if len(lines) > 1 and lines[0].startswith("[bash exit "):
        lines = lines[1:]
    tail = "\n".join(lines[-6:])
    return hashlib.sha1(f"{name}:{tail}".encode("utf-8", "replace")).hexdigest()


def file_content_version(path: str, max_bytes: int = 10 * 1024 * 1024) -> Optional[str]:
    """Content-hash epoch so mtime-only rewrites never mask identical loops."""
    try:
        st = os.stat(path)
        if not os.path.isfile(path) or st.st_size > max_bytes:
            return file_version(path)
        h = hashlib.sha1()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()[:12]
    except OSError:
        return None


def file_lines_version(path: str) -> Tuple[Optional[str], Optional[int]]:
    version = file_version(path)
    if version is None or not os.path.isfile(path):
        return version, None
    try:
        if os.path.getsize(path) > 5_000_000:
            return version, None
        n = 0
        last = b""
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                n += chunk.count(b"\n")
                last = chunk[-1:]
        if last and last != b"\n":
            n += 1
        return version, n
    except OSError:
        return version, None


def ranges_cover(held: List[List[int]], start: int, end: int) -> bool:
    if start > end:
        return False
    cur = start
    for a, b in sorted(held):
        if a > cur:
            return False
        cur = max(cur, b + 1)
        if cur > end:
            return True
    return cur > end


def detect_oscillation(window: List[tuple]) -> Tuple[int, int]:
    """Return ``(cycles, period)`` if consecutive turns end in a period-2..4 loop."""
    n = len(window)
    best_cycles, best_period = 1, 0
    for period in (2, 3, 4):
        if n < period * 2:
            continue
        pattern = window[-period:]
        pat_keys = [(k, e, d) for k, e, d, *_ in pattern]
        if len(set(pat_keys)) <= 1:
            continue
        # Require at least two distinct turns per cycle so parallel calls in one turn aren't flagged.
        if len({t for _, _, _, t, *_ in pattern}) <= 1:
            continue
        cycles = 1
        pos = n - period
        while pos - period >= 0:
            chunk = window[pos - period:pos]
            if [(k, e, d) for k, e, d, *_ in chunk] != pat_keys:
                break
            cycles += 1
            pos -= period
        if cycles >= 2 and cycles > best_cycles:
            best_cycles, best_period = cycles, period
    return best_cycles, best_period


@dataclass
class PrescreenResult:
    call: Dict[str, Any]
    name: str
    args: Dict[str, Any]
    cmd: str
    is_read_only: bool
    epoch: Any
    img_ver: Optional[str]
    key: str
    coarse: str
    entry: Optional[List[Any]]
    pre_blocked: bool
    pre_count: int
    pre_reason: str
    coverage_redundant: bool
    requested_ranges: List[Tuple[str, int, int]]
    turn_before: Dict[str, List[List[int]]]
    single_file: Optional[str]
    versions_before: Dict[str, Optional[str]]
    content_before: Dict[str, Optional[str]]
    cap: int


@dataclass
class FinalizeOutcome:
    ok: bool
    text: str
    meta: Dict[str, Any] = field(default_factory=dict)
    images: List[Dict[str, Any]] = field(default_factory=list)
    blocked: bool = False
    stop_hit: bool = False
    status: str = "ok"
    note: str = ""
    count: int = 0
    file_mutated: bool = False
    real_file_mutated: bool = False
    workspace_mutated: bool = False
    progress_made: bool = False
    terminal_reason: str = ""
    terminal_attempts: List[str] = field(default_factory=list)
    step_outcome: str = "done"
    step_delta: str = ""


class SemanticLoopGuard:
    """Per-turn semantic loop detector & blocker mirroring ``context_agent``."""

    def __init__(
        self,
        *,
        warn_at: int = 3,
        stop_at: int = 5,
        read_default_lines: int = 450,
        block_expiry_turns: int = 8,
        workspace_root: Optional[str] = None,
        file_tracker: Any = None,
        working_state: Any = None,
        session_store: Any = None,
        history: Optional[List[Dict[str, Any]]] = None,
        tool_lookup: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self.warn_at = max(2, int(warn_at))
        self.stop_at = max(self.warn_at, int(stop_at))
        self.read_default_lines = max(1, int(read_default_lines))
        self.block_expiry_turns = max(1, int(block_expiry_turns))
        self.workspace_root = workspace_root
        self.files = file_tracker
        self.state = working_state
        self.store = session_store
        self.history = history
        self.tool_lookup = tool_lookup
        self.loop: Dict[str, Any] = {}
        self.loop_stop = False
        self._ensure_tracker()

    def bind_context(
        self,
        *,
        workspace_root: Optional[str] = None,
        file_tracker: Any = None,
        working_state: Any = None,
        session_store: Any = None,
        history: Optional[List[Dict[str, Any]]] = None,
        read_default_lines: Optional[int] = None,
    ) -> None:
        if workspace_root is not None:
            self.workspace_root = workspace_root
        if file_tracker is not None:
            self.files = file_tracker
        if working_state is not None:
            self.state = working_state
        if session_store is not None:
            self.store = session_store
        if history is not None:
            self.history = history
        if read_default_lines:
            self.read_default_lines = max(1, int(read_default_lines))

    def _ensure_tracker(self) -> Dict[str, Any]:
        tracker = self.loop.setdefault("__tracker__", {
            "blocked_keys": {},
            "window": [],
            "param_counts": {},
            "target_last": {},
            "target_digest": {},
            "target_redundant": {},
            "turn_ranges": {},
            "result_ledger": {},
            "image_views_exact": {},
            "error_sig": None,
            "error_count": 0,
            "error_turn": None,
            "empty_count": 0,
            "empty_turn": None,
            "turn": 0,
            "progress_made": False,
            "last_key": None,
            "last_epoch": None,
            "last_digest": None,
            "last_repeat": 0,
        })
        for slot in (
            "blocked_keys", "param_counts", "target_last", "target_digest",
            "target_redundant", "turn_ranges", "result_ledger", "image_views_exact",
        ):
            if slot not in tracker:
                tracker[slot] = {}
        return tracker

    @property
    def tracker(self) -> Dict[str, Any]:
        return self._ensure_tracker()

    def reset_for_turn(self) -> None:
        self.loop = {}
        self.loop_stop = False
        self._ensure_tracker()

    def begin_batch(self) -> int:
        tracker = self._ensure_tracker()
        tracker["turn"] += 1
        tracker["progress_made"] = False
        return int(tracker["turn"])

    def clear_loop_keys(self) -> None:
        """Reset cached repeat counts while preserving the structured tracker bucket."""
        tracker = self.loop.get("__tracker__")
        self.loop.clear()
        if isinstance(tracker, dict):
            for slot in (
                "blocked_keys", "window", "param_counts", "target_last",
                "target_digest", "target_redundant", "turn_ranges",
            ):
                bucket = tracker.get(slot)
                if bucket is not None:
                    bucket.clear()
            ledger = tracker.get("result_ledger")
            if isinstance(ledger, dict):
                for lk in [k for k, ent in ledger.items() if ent.get("kind") == "digest"]:
                    ledger.pop(lk, None)
            self.loop["__tracker__"] = tracker

    def reset_for_pivot(self) -> None:
        """Full reset between approach pivots (including terminal ledger & error counters)."""
        self.loop_stop = False
        tracker = self._ensure_tracker()
        self.clear_loop_keys()
        tracker.pop("terminal_reason", None)
        tracker.pop("terminal_attempts", None)
        tracker["error_sig"] = None
        tracker["error_count"] = 0
        tracker["error_turn"] = None
        tracker["empty_count"] = 0
        tracker["empty_turn"] = None
        tracker["last_repeat"] = 0
        ledger = tracker.get("result_ledger")
        if isinstance(ledger, dict):
            ledger.clear()

    def terminal_trigger(self) -> Tuple[str, str, List[str]]:
        """Return ``(kind, reason, attempts)`` if a hard loop/ledger trigger fired."""
        tracker = self._ensure_tracker()
        if tracker.get("terminal_reason"):
            return (
                "terminal_ledger",
                str(tracker["terminal_reason"]),
                list(tracker.get("terminal_attempts") or []),
            )
        if self.loop_stop:
            return ("loop_stop", "the same call kept repeating without progress", [])
        return ("", "", [])

    def _eviction_epoch(self, resolved: str) -> int:
        if self.files is None or not hasattr(self.files, "eviction_epoch"):
            return 0
        try:
            return int(self.files.eviction_epoch(resolved))
        except Exception:
            return 0

    def _resolve_tracked(self, raw: str) -> str:
        text = str(raw or "").strip().strip("'\"")
        if not text:
            return ""
        norm_slash = text.replace("\\", "/")
        if self.store is not None:
            m = re.search(r"/spill/([^/\s'\"]+)$", norm_slash)
            if m:
                spill_dir = getattr(self.store, "spill_dir", None)
                if spill_dir:
                    return os.path.join(spill_dir, m.group(1))
            if norm_slash.startswith(("spill/", "./spill/", "/workspace/spill/")):
                fname = norm_slash.split("spill/", 1)[1].lstrip("/")
                spill_dir = getattr(self.store, "spill_dir", None)
                if spill_dir:
                    return os.path.join(spill_dir, fname)
            if norm_slash.startswith("attachments/") and hasattr(self.store, "attachment_path"):
                try:
                    return self.store.attachment_path(norm_slash)
                except Exception:
                    logger.debug("Ignored exception in logicore/agent/semantic_loop_guard.py:%d", 557, exc_info=True)
        if os.path.isabs(text):
            return os.path.abspath(text)
        root = self.workspace_root or os.getcwd()
        return os.path.abspath(os.path.join(root, text))

    def _in_workspace(self, resolved: str) -> bool:
        try:
            abs_res = os.path.abspath(resolved)
            root = os.path.abspath(self.workspace_root or os.getcwd())
            if os.path.commonpath([root, abs_res]) != root:
                return False
            if self.store is not None and not getattr(self.store, "web_workspace", False):
                store_dir = getattr(self.store, "dir", None)
                if store_dir:
                    abs_store = os.path.abspath(store_dir)
                    if os.path.commonpath([abs_store, abs_res]) == abs_store:
                        return False
            return True
        except ValueError:
            return False

    def _turn_range_key(self, raw: str, version: Optional[str] = None) -> Tuple[str, str, int]:
        resolved = self._resolve_tracked(raw)
        ver = file_version(resolved) if version is None else version
        return (path_key(resolved), ver or "", self._eviction_epoch(resolved))

    @staticmethod
    def _register_turn_ranges(tracker: Dict[str, Any], key: tuple, ranges: List[List[int]]) -> None:
        if not ranges:
            return
        store = tracker.setdefault("turn_ranges", {})
        store[key] = merge_ranges(list(store.get(key) or []) + [list(r) for r in ranges])

    def _requested_ranges(self, name: str, args: Dict[str, Any], cmd: str) -> List[Tuple[str, int, int]]:
        out: List[Tuple[str, int, int]] = []
        if name == "read_file":
            farg = _get_file_arg(args)
            if not farg:
                return out
            resolved = self._resolve_tracked(farg)
            _v, total = file_lines_version(resolved)
            try:
                if args.get("start_line") is not None or args.get("end_line") is not None:
                    start = max(1, int(args.get("start_line") or 1))
                    if args.get("end_line") is not None:
                        end = max(start, int(args["end_line"]))
                    else:
                        end = start + self.read_default_lines - 1
                else:
                    start = max(1, int(args.get("offset") or 1))
                    lim = args.get("limit")
                    lim_n = int(lim) if lim is not None else self.read_default_lines
                    end = start + max(1, lim_n) - 1
            except (TypeError, ValueError):
                return out
            if total is not None:
                end = min(end, total)
            if end >= start:
                out.append((farg, start, end))
            return out
        if name in BASH_TOOLS and cmd:
            return extract_shell_read_ranges(
                cmd,
                lambda target: file_lines_version(self._resolve_tracked(target))[1],
                base_dir=self.workspace_root,
            )
        return out

    def _is_empty_inspect_output(self, name: str, cmd: str, ok: bool, text: str, meta: Dict[str, Any]) -> bool:
        if not ok or meta.get("benign_exit1"):
            return False
        if not is_read_only_tool(name, {"command": cmd} if name in BASH_TOOLS else {}, self.tool_lookup):
            return False
        body = (text or "").strip()
        if name in BASH_TOOLS and body.startswith("[bash "):
            _, _, body = body.partition("\n")
            body = body.strip()
        return body in ("", "(no output)", "The output of the OS is empty.")

    def _read_file_offset_hint(self, name: str, args: Dict[str, Any]) -> str:
        if name != "read_file" or not isinstance(args, dict):
            return ""
        farg = _get_file_arg(args)
        if not farg or self.files is None:
            return ""
        if args.get("offset") is not None or args.get("start_line") is not None:
            return ""
        resolved = self._resolve_tracked(farg)
        rec = self.files.get(resolved)
        if rec is None or not rec.reads or not rec.lines:
            return ""
        first_end = rec.reads[0][1]
        if first_end >= rec.lines:
            return ""
        held = ", ".join(f"{a}-{b}" for a, b in rec.reads[:4])
        next_off = first_end + 1
        return (
            f" Hint: lines {held} of {rec.lines} are already read — "
            f"pass start_line={next_off} (or offset={next_off}) to read the next unread section."
        )

    def prescreen_call(
        self,
        call: Dict[str, Any],
        *,
        cap: int,
        read_cap: int,
        total_calls: int,
    ) -> PrescreenResult:
        """Compute loop key, epoch, pre-block status, snapshots, and char cap for one call."""
        fn = (call or {}).get("function") or {}
        name = str(fn.get("name") or "")
        args = fn.get("arguments")
        if not isinstance(args, dict):
            args = {}
        cmd = bash_command(name, args)
        ro = is_read_only_tool(name, args, self.tool_lookup)
        tracker = self._ensure_tracker()

        img_ver: Optional[str] = None
        if name == "read_file":
            farg = _get_file_arg(args)
            if farg:
                resolved = self._resolve_tracked(farg)
                epoch: Any = f"{file_version(resolved) or ''}:{self._eviction_epoch(resolved)}"
            else:
                epoch = 0
        elif name in BASH_TOOLS:
            cands = candidate_files(cmd, base_dir=self.workspace_root)
            if len(cands) == 1:
                resolved = self._resolve_tracked(cands[0])
                epoch = f"{file_version(resolved) or ''}:{self._eviction_epoch(resolved)}"
            else:
                epoch = 0
        elif name == "search_text":
            darg = _get_dir_arg(args)
            resolved = self._resolve_tracked(darg)
            epoch = f"{file_version(resolved) or ''}:{self._eviction_epoch(resolved)}"
        elif name == "view_image" and args.get("path"):
            raw_img = str(args["path"]).strip()
            resolved = self._resolve_tracked(raw_img)
            img_ver = file_content_version(resolved) or file_version(resolved) or ""
            epoch = f"{img_ver}:{self._eviction_epoch(resolved)}"
        else:
            epoch = 0

        key = loop_key(name, args)
        coarse = coarse_target(name, args, cmd, base_dir=self.workspace_root)
        entry = self.loop.get(key)
        if not (isinstance(entry, list) and len(entry) >= 3 and entry[2] == epoch):
            entry = None

        # Block expiry: after `block_expiry_turns` steps in the same epoch, allow a fresh run.
        blocked_at = tracker["blocked_keys"].get((key, epoch))
        if blocked_at is not None and int(tracker.get("turn") or 0) - int(blocked_at) > self.block_expiry_turns:
            tracker["blocked_keys"].pop((key, epoch), None)
            tracker["param_counts"].pop((key, epoch), None)
            tracker["target_redundant"].pop((coarse, epoch), None)
            tracker["target_last"].pop(coarse, None)
            for dk in [k for k in tracker["target_digest"] if k[0] == coarse]:
                tracker["target_digest"].pop(dk, None)
            entry = None
            blocked_at = None

        # Coverage snapshot before execution (turn_ranges at current version & eviction epoch).
        requested = self._requested_ranges(name, args, cmd) if ro else []
        turn_before: Dict[str, List[List[int]]] = {}
        for pth, _s, _e in requested:
            tkey = self._turn_range_key(pth)
            turn_before[pth] = [list(r) for r in (tracker.get("turn_ranges") or {}).get(tkey) or []]
        coverage_redundant = bool(requested) and all(
            turn_before.get(p) and ranges_cover(turn_before[p], s, e)
            for p, s, e in requested
        )
        single_file = (
            single_file_candidate(cmd, resolve_fn=self._resolve_tracked, base_dir=self.workspace_root)
            if name in BASH_TOOLS else None
        )
        if not coverage_redundant and ro and single_file and bash_reads_file(cmd, single_file, base_dir=self.workspace_root):
            tkey = self._turn_range_key(single_file)
            surfaced = [list(r) for r in (tracker.get("turn_ranges") or {}).get(tkey) or []]
            turn_before.setdefault(single_file, surfaced)
            _v, total = file_lines_version(self._resolve_tracked(single_file))
            if surfaced and total and ranges_cover(surfaced, 1, total):
                coverage_redundant = True
                requested = requested or [(single_file, 1, total)]

        # Pre-execution version + content-hash snapshots for real mutation detection.
        versions_before: Dict[str, Optional[str]] = {}
        content_before: Dict[str, Optional[str]] = {}
        if name in BASH_TOOLS:
            for cand in candidate_files(cmd, base_dir=self.workspace_root):
                resolved_b = self._resolve_tracked(cand)
                versions_before[cand] = file_version(resolved_b)
                content_before[cand] = file_content_version(resolved_b)
            if not ro and self.files is not None:
                _flock = getattr(self.files, "_lock", None)
                if _flock is not None:
                    with _flock:
                        _recs = list(getattr(self.files, "records", {}).values())
                else:
                    _recs = list(getattr(self.files, "records", {}).values())
                for rec in _recs:
                    if self._in_workspace(rec.path):
                        versions_before.setdefault(rec.path, file_version(rec.path))
                        content_before.setdefault(rec.path, file_content_version(rec.path))
        farg = _get_file_arg(args)
        if farg and name in ("read_file", "search_text", "write_file", "write_file_chunked", "edit_file"):
            resolved_p = self._resolve_tracked(farg)
            versions_before[farg] = file_version(resolved_p)
            content_before[farg] = file_content_version(resolved_p)

        pre_blocked = False
        pre_count = 0
        pre_reason = ""
        img_block_at = max(self.stop_at, 5)
        if name == "view_image" and img_ver is not None:
            img_exact_views = int((tracker.get("image_views_exact") or {}).get((key, img_ver), 0))
            if img_exact_views >= img_block_at - 1:
                pre_blocked = True
                pre_count = img_exact_views + 1
                pre_reason = "image_eviction_loop"
        if not pre_blocked and blocked_at is not None:
            pre_blocked = True
            pre_count = (entry[0] + 1) if entry else self.warn_at
            pre_reason = "blocked"
        elif not pre_blocked and ro and coverage_redundant and tracker["target_redundant"].get((coarse, epoch), 0) >= self.warn_at - 1:
            pre_blocked = True
            pre_count = int(tracker["target_redundant"].get((coarse, epoch), 0)) + 1
            pre_reason = "coverage"
        elif not pre_blocked and (ro or name in BASH_TOOLS) and entry is not None and entry[0] >= self.warn_at - 1:
            pre_blocked = True
            pre_count = entry[0] + 1
            pre_reason = "identical"
        elif not pre_blocked and ro and (not requested or coverage_redundant):
            last_t = tracker["target_last"].get(coarse)
            if last_t and len(last_t) > 3 and last_t[3] and last_t[2] == epoch and last_t[1] >= self.warn_at - 1:
                pre_blocked = True
                pre_count = int(last_t[1]) + 1
                pre_reason = "identical"

        effective_cap = read_cap if (total_calls > 1 and ro) else cap
        return PrescreenResult(
            call=call,
            name=name,
            args=args,
            cmd=cmd,
            is_read_only=ro,
            epoch=epoch,
            img_ver=img_ver,
            key=key,
            coarse=coarse,
            entry=entry,
            pre_blocked=pre_blocked,
            pre_count=pre_count,
            pre_reason=pre_reason,
            coverage_redundant=coverage_redundant,
            requested_ranges=requested,
            turn_before=turn_before,
            single_file=single_file,
            versions_before=versions_before,
            content_before=content_before,
            cap=effective_cap,
        )

    def finalize_call_outcome(
        self,
        item: PrescreenResult,
        result: Optional[Dict[str, Any]],
        *,
        turn_id: int,
        step_number: int = 0,
    ) -> FinalizeOutcome:
        """Apply loop detection, warnings/blocks, ledger, FileTracker & WorkingState updates."""
        tracker = self._ensure_tracker()
        name = item.name
        args = item.args
        cmd = item.cmd
        ro = item.is_read_only
        epoch = item.epoch
        key = item.key
        coarse = item.coarse or name
        entry = item.entry
        offset_hint = self._read_file_offset_hint(name, args)

        blocked = False
        stop_hit = False
        partial_mutation = False
        changed_candidates: List[Tuple[str, Optional[str], str]] = []
        file_mutated = False
        real_file_mutated = False
        workspace_mutated = False
        noop_probe = False
        empty_inspect = False
        count = 0

        if item.pre_blocked:
            count = item.pre_count
            prev_digest = entry[1] if entry else ""
            self.loop[key] = [count, prev_digest, epoch]
            tracker["blocked_keys"].setdefault((key, epoch), turn_id)
            tracker["window"].append((key, epoch, prev_digest, turn_id, False))
            del tracker["window"][:-24]
            blocked = True
            stop_hit = count >= self.stop_at
            if item.pre_reason == "image_eviction_loop":
                text = (
                    f"[loop-guard BLOCKED] You already viewed this exact image/region {count} times "
                    f"in this turn (including across context clears). Re-viewing it again will not "
                    f"keep more pixels in context — save key facts with save_note, crop a specific "
                    f"region (x, y, w, h) or change detail, or answer from what you already inspected."
                )
            elif item.pre_reason == "coverage":
                tkey = (coarse, epoch)
                tracker["target_redundant"][tkey] = int(tracker["target_redundant"].get(tkey, 0)) + 1
                count = int(tracker["target_redundant"][tkey])
                stop_hit = count >= self.stop_at
                text = (
                    f"[loop-guard BLOCKED] You already hold these lines of {coarse.split(':', 1)[-1]} "
                    f"in context and have inspected it redundantly {count} times without modifying it. "
                    f"Act on what you have: edit/write that file (or inspect a different target). "
                    f"Reading different lines of the file is fine; repeating lines you already hold is not."
                    f"{offset_hint}"
                )
            else:
                text = (
                    f"[loop-guard BLOCKED] You already ran {name} with identical results {count} times "
                    f"without modifying files. The identical output is already in the conversation above — "
                    f"act on it now: take the next step toward the goal with a different call (or edit/create "
                    f"the deliverable). Only finalize if the goal's deliverables are complete and verified."
                    f"{offset_hint}"
                )
            ok = False
            meta: Dict[str, Any] = {"ok": False, "loop_blocked": True}
            images: List[Dict[str, Any]] = []
        else:
            raw_res = result if isinstance(result, dict) else {"success": True, "content": str(result or "")}
            ok = bool(raw_res.get("success", True))
            if raw_res.get("content") is not None:
                text = str(raw_res["content"])
            elif raw_res.get("error") is not None:
                text = str(raw_res["error"])
            else:
                text = ""
            meta = dict(raw_res.get("meta") or {})
            images = list(raw_res.get("images") or [])
            digest = result_digest(name, text)
            noop_probe = name in BASH_TOOLS and is_noop_env_probe(cmd, text)
            workspace_mutated = ok and (
                name in WORKSPACE_WRITE_TOOLS
                or (name in BASH_TOOLS and not is_read_only_bash(cmd) and not noop_probe)
            )

            if name in BASH_TOOLS:
                c_before = item.content_before or {}
                for cand, before_v in (item.versions_before or {}).items():
                    resolved_c = self._resolve_tracked(cand)
                    after_v = file_version(resolved_c)
                    if after_v != before_v and after_v:
                        before_c = c_before.get(cand)
                        after_c = file_content_version(resolved_c)
                        if before_c is None or after_c is None or after_c != before_c:
                            real_file_mutated = True
                            changed_candidates.append((cand, before_v, after_v))
                if real_file_mutated and not ok:
                    partial_mutation = True
            elif name in WORKSPACE_WRITE_TOOLS and ok:
                if not meta.get("unchanged"):
                    real_file_mutated = True
            file_mutated = real_file_mutated or (
                ok and (
                    (name in WORKSPACE_WRITE_TOOLS and not meta.get("unchanged"))
                    or (name in BASH_TOOLS and bash_modifies_files(cmd, text))
                )
            )

            # Immediate-repeat tracking survives mutation clears (e.g. back-to-back mkdir/cp).
            if (
                tracker.get("last_key") == key
                and tracker.get("last_epoch") == epoch
                and tracker.get("last_digest") == digest
            ):
                immediate_repeat = int(tracker.get("last_repeat") or 0) + 1
            else:
                immediate_repeat = 1
            tracker["last_key"] = key
            tracker["last_epoch"] = epoch
            tracker["last_digest"] = digest
            tracker["last_repeat"] = immediate_repeat

            if real_file_mutated:
                if name in BASH_TOOLS and self.files is not None:
                    for cand, before_v, after_v in changed_candidates:
                        resolved_c = self._resolve_tracked(cand)
                        if not self._in_workspace(resolved_c) or not os.path.isfile(resolved_c):
                            continue
                        _v, total_c = file_lines_version(resolved_c)
                        try:
                            self.files.note_write(
                                resolved_c, after_v, total_c,
                                created=(before_v is None), edit=False,
                            )
                        except Exception:
                            logger.debug("Ignored exception in logicore/agent/semantic_loop_guard.py:%d", 961, exc_info=True)
                        if self.history is not None:
                            try:
                                from logicore.runtime.context.experiment.context.strategies.freshness import (
                                    FreshnessStrategy,
                                )
                                FreshnessStrategy.mark_stale(
                                    self.history,
                                    path_key(resolved_c),
                                    after_v,
                                    on_stub=getattr(self.files, "bump_eviction", None),
                                )
                            except Exception:
                                logger.debug("Ignored exception in logicore/agent/semantic_loop_guard.py:%d", 974, exc_info=True)
                self.clear_loop_keys()
                entry = None

            # Semantic redundancy accounting (new-information test).
            pkey = (key, epoch)
            param_count = int(tracker["param_counts"].get(pkey, 0)) + (1 if ok else 0)
            tracker["param_counts"][pkey] = param_count
            benign_exit1 = bool(meta.get("benign_exit1"))
            target_digest_count = 0
            if ro and ok and not benign_exit1:
                tdkey = (coarse, digest, epoch)
                target_digest_count = int(tracker["target_digest"].get(tdkey, 0)) + 1
                tracker["target_digest"][tdkey] = target_digest_count
                tracker["target_last"][coarse] = [digest, target_digest_count, epoch, True]

            coverage_redundant = bool(item.coverage_redundant)
            out_line_target: Optional[str] = None
            if ok and ro and name != "read_file":
                if name in BASH_TOOLS:
                    single_now = item.single_file or single_file_candidate(
                        cmd, resolve_fn=self._resolve_tracked, base_dir=self.workspace_root
                    )
                    out_line_target = (
                        single_now
                        if single_now and bash_reads_file(cmd, single_now, base_dir=self.workspace_root)
                        else None
                    )
                elif name == "search_text":
                    darg = _get_dir_arg(args)
                    if darg and os.path.isfile(self._resolve_tracked(darg)):
                        out_line_target = darg
                if out_line_target and not coverage_redundant:
                    nums = output_line_numbers(text)
                    surfaced_now = (
                        (item.turn_before or {}).get(out_line_target)
                        or (tracker.get("turn_ranges") or {}).get(self._turn_range_key(out_line_target))
                        or []
                    )
                    if nums and surfaced_now and all(ranges_cover(surfaced_now, n, n) for n in nums):
                        coverage_redundant = True

            target_redundant_count = 0
            if ro and coverage_redundant and ok:
                tkey = (coarse, epoch)
                target_redundant_count = int(tracker["target_redundant"].get(tkey, 0)) + 1
                tracker["target_redundant"][tkey] = target_redundant_count

            # Register surfaced line ranges for this turn (+ persistent FileTracker).
            if ok and ro:
                for pth, s_line, e_line in item.requested_ranges or []:
                    self._register_turn_ranges(tracker, self._turn_range_key(pth), [[s_line, e_line]])
                    if self.files is not None:
                        resolved_r = self._resolve_tracked(pth)
                        if self._in_workspace(resolved_r):
                            ver_r, tot_r = file_lines_version(resolved_r)
                            if ver_r and tot_r is not None:
                                try:
                                    self.files.note_read(resolved_r, s_line, e_line, tot_r, ver_r)
                                except Exception:
                                    logger.debug("Ignored exception in logicore/agent/semantic_loop_guard.py:%d", 1034, exc_info=True)
                if out_line_target and name != "read_file":
                    nums_now = output_line_numbers(text)[:50]
                    if nums_now:
                        self._register_turn_ranges(
                            tracker,
                            self._turn_range_key(out_line_target),
                            [[n_line, n_line] for n_line in nums_now],
                        )
                        if self.files is not None:
                            resolved_o = self._resolve_tracked(out_line_target)
                            if self._in_workspace(resolved_o):
                                ver_o, tot_o = file_lines_version(resolved_o)
                                if ver_o and tot_o is not None:
                                    for n_line in nums_now:
                                        try:
                                            self.files.note_read(resolved_o, n_line, n_line, tot_o, ver_o)
                                        except Exception:
                                            logger.debug("Ignored exception in logicore/agent/semantic_loop_guard.py:%d", 1052, exc_info=True)
            if ok and name in WORKSPACE_WRITE_TOOLS:
                farg_w = _get_file_arg(args)
                if farg_w:
                    resolved_w = self._resolve_tracked(farg_w)
                    ver_w, tot_w = file_lines_version(resolved_w)
                    if ver_w and tot_w:
                        if name in ("write_file", "write_file_chunked"):
                            self._register_turn_ranges(tracker, self._turn_range_key(farg_w), [[1, tot_w]])
                        else:
                            span = meta.get("edit_span")
                            if span and len(span) == 3:
                                lo_w = max(1, int(span[0]) - 2)
                                hi_w = min(tot_w, int(span[1]) + int(span[2]) + 2)
                                self._register_turn_ranges(
                                    tracker, self._turn_range_key(farg_w), [[lo_w, max(lo_w, hi_w)]]
                                )

            # Update per-key count & sliding window.
            last_step = tracker["window"][-1] if tracker["window"] else None
            same_prev_call = last_step is not None and last_step[0] == key and last_step[1] == epoch
            prev_count, prev_digest = (entry[0], entry[1]) if entry else (0, None)
            if ro or (name in BOOKKEEPING_TOOLS and name not in STATE_BOOKKEEPING_TOOLS):
                count = prev_count + 1 if prev_digest == digest else 1
            else:
                count = prev_count + 1 if (same_prev_call and prev_digest == digest) else 1
            self.loop[key] = [count, digest, epoch]
            tracker["window"].append((key, epoch, digest, turn_id, ok))
            del tracker["window"][:-24]

            consec_same_key = 0
            for w_key, w_epoch, _w_digest, _w_turn, *w_rest in reversed(tracker["window"]):
                if w_key == key and w_epoch == epoch and (not w_rest or w_rest[0]):
                    consec_same_key += 1
                else:
                    break

            osc_cycles, osc_period = detect_oscillation(tracker["window"])
            empty_inspect = self._is_empty_inspect_output(name, cmd, ok, text, meta)
            ledger_esig: Optional[str] = None
            if not ok:
                esig = error_signature(name, text)
                ledger_esig = esig
                if tracker["error_sig"] == esig:
                    if tracker.get("error_turn") != turn_id:
                        tracker["error_count"] += 1
                        tracker["error_turn"] = turn_id
                else:
                    tracker["error_count"] = 1
                    tracker["error_sig"] = esig
                    tracker["error_turn"] = turn_id
                tracker["empty_count"] = 0
                tracker["empty_turn"] = None
            elif (
                file_mutated
                or (not ro and name not in BOOKKEEPING_TOOLS and not noop_probe)
                or (ro and not empty_inspect and not noop_probe)
            ):
                tracker["error_sig"] = None
                tracker["error_count"] = 0
                tracker["error_turn"] = None

            if empty_inspect:
                if tracker.get("empty_turn") != turn_id:
                    tracker["empty_count"] += 1
                    tracker["empty_turn"] = turn_id
            elif ok and text.strip() and not noop_probe:
                tracker["empty_count"] = 0
                tracker["empty_turn"] = None

            # --- mutation-surviving turn-wide result ledger ---
            ledger_warn: Optional[str] = None
            ledger = tracker.setdefault("result_ledger", {})

            def _ledger_add(lkey: tuple, kind: str, *, once_per_turn: bool = False) -> Dict[str, Any]:
                ent = ledger.setdefault(lkey, {"count": 0, "distinct": {}, "kind": kind, "last_turn": None})
                if not once_per_turn or ent.get("last_turn") != turn_id:
                    ent["count"] += 1
                    ent["last_turn"] = turn_id
                ent["distinct"].setdefault(key, f"{name} {short_args(args, 80)}")
                return ent

            def _ledger_terminal(ent: Dict[str, Any], reason: str) -> None:
                tracker["terminal_reason"] = reason
                tracker["terminal_attempts"] = list(ent["distinct"].values())[:8]

            if empty_inspect and ok:
                ent = _ledger_add(("empty", "*"), "empty", once_per_turn=True)
                if ent["count"] == 3:
                    ledger_warn = (
                        f"inspection calls have now returned empty results {ent['count']} times "
                        f"across {len(ent['distinct'])} different attempts in this turn. If the "
                        f"environment/tool itself is failing, say so with a brief of what you tried "
                        f"instead of retrying variants."
                    )
                if ent["count"] >= 5 and len(ent["distinct"]) >= 4:
                    _ledger_terminal(
                        ent,
                        "environment/tool failure suspected: inspection calls keep returning "
                        "empty results across multiple different attempts",
                    )
            elif not ok and ledger_esig:
                ent = _ledger_add(("error", ledger_esig), "error", once_per_turn=True)
                if ent["count"] == 3 and len(ent["distinct"]) >= 2:
                    ledger_warn = (
                        f"the same error has now occurred {ent['count']} times across "
                        f"{len(ent['distinct'])} different attempts in this turn (edits in "
                        f"between did not change it). If the cause is environmental, brief "
                        f"the issue and the paths you explored instead of retrying."
                    )
                if ent["count"] >= 5 and len(ent["distinct"]) >= 3:
                    _ledger_terminal(ent, "same error kept recurring across multiple different attempts")
            elif ok:
                for lk in [k for k, e in ledger.items() if e["kind"] == "error" and key in e["distinct"]]:
                    del ledger[lk]["distinct"][key]
                    if not ledger[lk]["distinct"]:
                        del ledger[lk]
                if ro and not empty_inspect:
                    ledger.pop(("empty", "*"), None)
                silent_bash_ok = False
                if name in BASH_TOOLS and not ro:
                    b = text.strip()
                    if b.startswith("[bash "):
                        _, _, b = b.partition("\n")
                        b = b.strip()
                    silent_bash_ok = b in ("", "(no output)")
                if (
                    not benign_exit1
                    and not silent_bash_ok
                    and name not in SCREENSHOT_TOOLS
                    and name not in STATE_BOOKKEEPING_TOOLS
                ):
                    ent = _ledger_add(("digest", coarse, digest), "digest")
                    if ent["count"] == 3 and len(ent["distinct"]) >= 2:
                        ledger_warn = (
                            f"this same result has now occurred {ent['count']} times across "
                            f"{len(ent['distinct'])} different attempts in this turn, in any order. "
                            f"Act on it or change strategy instead of re-checking."
                        )
                    if ent["count"] >= 5 and len(ent["distinct"]) >= 3:
                        _ledger_terminal(ent, "same result kept recurring across multiple different attempts")

            exact_blocked = count >= self.warn_at and name not in SCREENSHOT_TOOLS
            osc_blocked = osc_cycles >= 3
            osc_warned = osc_cycles == 2
            err_blocked = (not ok) and tracker["error_count"] >= self.warn_at
            empty_blocked = tracker["empty_count"] >= self.warn_at
            consec_blocked = ro and consec_same_key >= 3
            param_blocked = ro and param_count >= self.warn_at
            digest_blocked = ro and target_digest_count >= self.warn_at
            coverage_blocked = ro and target_redundant_count >= self.warn_at
            repeat_mut_blocked = name in BASH_TOOLS and workspace_mutated and immediate_repeat >= self.warn_at
            blocked = (
                exact_blocked or osc_blocked or err_blocked or empty_blocked
                or consec_blocked or repeat_mut_blocked or param_blocked
                or digest_blocked or coverage_blocked
            )
            stop_hit = (
                (count >= self.stop_at and name not in SCREENSHOT_TOOLS)
                or osc_cycles >= 3
                or ((not ok) and tracker["error_count"] >= self.stop_at)
                or tracker["empty_count"] >= self.stop_at
                or (ro and consec_same_key >= self.stop_at)
                or (ro and param_count >= self.stop_at)
                or (ro and target_digest_count >= self.stop_at)
                or (ro and target_redundant_count >= self.stop_at)
                or (name in BASH_TOOLS and workspace_mutated and immediate_repeat >= self.stop_at)
            )
            if (
                exact_blocked or osc_blocked or err_blocked or empty_blocked
                or consec_blocked or param_blocked or digest_blocked or coverage_blocked
            ):
                tracker["blocked_keys"].setdefault((key, epoch), turn_id)

            if exact_blocked:
                ok = False
                unchanged_from_prev = last_step is not None and last_step[2] == digest
                notice = (
                    f"[loop-guard BLOCKED] You already ran {name} with identical results {count} times "
                    f"without modifying files. Output suppressed — the identical output is already above; "
                    f"act on it now: take the next step toward the goal with a different call (or "
                    f"edit/create the deliverable). Only finalize if the goal's deliverables are "
                    f"complete and verified.{offset_hint}"
                )
                text = notice if (unchanged_from_prev or ro) else f"{text}\n{notice}"
                images = []
            elif repeat_mut_blocked:
                count = max(count, immediate_repeat)
                ok = False
                text = (
                    f"[loop-guard BLOCKED] You already ran {name} with identical results {immediate_repeat} times "
                    f"back-to-back. Output suppressed — the identical output is already in the conversation above; "
                    f"take the next step toward the goal instead of re-running it."
                )
            elif consec_blocked:
                count = max(count, consec_same_key)
                ok = False
                text = (
                    f"{text}\n[loop-guard BLOCKED] The same inspection call ran {consec_same_key} times in a row "
                    f"without an intervening change. Act on the output above and take the next step toward the "
                    f"goal with a different call."
                )
                images = []
            elif coverage_blocked:
                count = max(count, target_redundant_count)
                ok = False
                text = (
                    f"{text}\n[loop-guard BLOCKED] These lines of {coarse.split(':', 1)[-1]} are already "
                    f"in context ({target_redundant_count} redundant inspections without modifying the file). "
                    f"Act on them: edit/write the file, or inspect a different target. Reading different "
                    f"lines of the file would be fine — repeating lines you already hold is not."
                )
            elif param_blocked:
                count = max(count, param_count)
                ok = False
                text = (
                    f"{text}\n[loop-guard BLOCKED] The same call parameters ran {param_count} times "
                    f"without an intervening file change. Act on the output above and take the next step "
                    f"toward the goal with a different call (edit/create the deliverable)."
                )
                images = []
            elif digest_blocked:
                count = max(count, target_digest_count)
                ok = False
                text = (
                    f"{text}\n[loop-guard BLOCKED] This target already returned identical output "
                    f"{target_digest_count} times (under varying call spellings). The output is already "
                    f"above; take the next step toward the goal instead of re-checking it."
                )
                images = []
            elif osc_blocked:
                count = max(count, osc_cycles)
                ok = False
                text = (
                    f"{text}\n[loop-guard BLOCKED] Detected a repeating {osc_period}-step cycle "
                    f"({osc_cycles}x) without progress. Change strategy: take the next goal step with a "
                    f"different call, or finalize only if deliverables are complete and verified."
                )
                images = []
            elif err_blocked:
                count = max(count, tracker["error_count"])
                ok = False
                text = (
                    f"{text}\n[loop-guard BLOCKED] The same error repeated {tracker['error_count']} times "
                    f"without resolving the cause. Fix the underlying issue or give your final answer."
                )
            elif empty_blocked:
                count = max(count, tracker["empty_count"])
                ok = False
                text = (
                    f"{text}\n[loop-guard BLOCKED] {tracker['empty_count']} consecutive inspection calls "
                    f"returned empty output. Change strategy: inspect a different target/source, or finalize "
                    f"only if deliverables are complete and verified."
                )
            elif ok:
                obs_changed = prev_digest is None or prev_digest != digest
                nothing_happened = text.strip().lower().startswith("nothing happens")
                if workspace_mutated or file_mutated:
                    tracker["progress_made"] = True
                elif (
                    not ro
                    and name not in BOOKKEEPING_TOOLS
                    and not noop_probe
                    and not nothing_happened
                    and (count == 1 or obs_changed)
                ):
                    tracker["progress_made"] = True
                elif (
                    ro
                    and not empty_inspect
                    and not noop_probe
                    and obs_changed
                    and not coverage_redundant
                    and target_digest_count <= 1
                ):
                    tracker["progress_made"] = True

            # Duplicate warnings before blocking.
            if not blocked and ro and count >= 2 and prev_digest == digest and not empty_inspect:
                text += (
                    "\n[duplicate warning: this call just returned output identical to its "
                    "previous run. Do not re-run it — act on the output already above and "
                    f"take the next step toward the goal.{offset_hint}]"
                )
            if not blocked and name in BASH_TOOLS and workspace_mutated and immediate_repeat == 2:
                text = (
                    "[duplicate warning: identical bash command just ran back-to-back with "
                    "identical result. Do not re-run it — move to the next step.]\n" + text
                )
            if not blocked and ro and "[duplicate warning" not in text:
                if coverage_redundant and target_redundant_count >= 1:
                    text += (
                        "\n[duplicate warning: the lines this call returned are already in "
                        "context. Do not re-read them — act on them (edit/write the file or "
                        f"verify a different target). Reading different lines is fine.{offset_hint}]"
                    )
                elif param_count == 2 and prev_digest != digest:
                    text += (
                        "\n[duplicate warning: this call ran again with the same parameters. "
                        "If the target file has not changed, its output above is current — "
                        f"act on it instead of re-running.{offset_hint}]"
                    )
                elif target_digest_count == 2:
                    text += (
                        "\n[duplicate warning: this target already returned this identical "
                        "output. Do not re-check it — act on the output above.]"
                    )
                elif osc_warned:
                    text += (
                        "\n[duplicate warning: a repeating cycle was detected. Change "
                        "strategy on the next step instead of continuing the cycle.]"
                    )
            if not blocked and osc_warned and "[duplicate warning" not in text:
                text += (
                    "\n[duplicate warning: a repeating cycle was detected. Change "
                    "strategy on the next step instead of continuing the cycle.]"
                )
            if not blocked and ledger_warn and "[duplicate warning" not in text:
                text += f"\n[duplicate warning: {ledger_warn}]"

            # Image-eviction loop guard (survives clear_images() epoch bumps).
            if not blocked and name == "view_image" and ok and item.img_ver is not None:
                img_counts = tracker.setdefault("image_views_exact", {})
                img_key = (key, item.img_ver)
                img_total = int(img_counts.get(img_key, 0)) + 1
                img_counts[img_key] = img_total
                img_warn_at = max(self.warn_at + 1, 4)
                img_block_at = max(self.stop_at, 5)
                if img_total >= img_block_at:
                    blocked = True
                    stop_hit = True
                    count = max(count, img_total)
                    ok = False
                    images = []
                    text = (
                        f"[loop-guard BLOCKED] You already viewed this exact image/region {img_total} times "
                        f"in this turn (including across context clears). Save key facts with save_note, "
                        f"crop a specific region (x, y, w, h) or change detail, or answer from what you already saw."
                    )
                elif img_total == img_warn_at and "[duplicate warning" not in text:
                    text += (
                        f"\n[duplicate warning: you have already viewed this exact image/region {img_total} times "
                        f"this turn across context clears. Call save_note to record key facts or use a tighter crop "
                        f"instead of re-viewing the same full image.]"
                    )

        if stop_hit:
            self.loop_stop = True

        status = "blocked" if blocked else ("ok" if ok else "failed")
        if status == "blocked":
            note = f"BLOCKED · repeated {count}x"
        elif status == "ok":
            note = f"OK · {len(text)} chars"
        else:
            note = "FAILED"

        if blocked:
            step_outcome, step_delta = "blocked", f"repeated {count}x"
        elif partial_mutation:
            step_outcome = "partial"
            step_delta = f"modified {len(changed_candidates)} file(s) before error"
        elif meta.get("benign_exit1"):
            step_outcome, step_delta = "done-negative", "no matches/diff"
        elif not ok:
            step_outcome = "failed"
            first_err = next((ln.strip() for ln in text.splitlines() if ln.strip()), "error")
            step_delta = clip(first_err, 80)
        elif noop_probe or empty_inspect:
            step_outcome, step_delta = "no-op", "empty/no-op"
        else:
            step_outcome = "done"
            step_delta = "modified file" if file_mutated else f"{len(text)} chars"

        if self.state is not None and hasattr(self.state, "record_step"):
            try:
                cur_step = step_number or int(getattr(self.state, "step", 0) or 0)
                self.state.record_step(cur_step, name, coarse, step_outcome, step_delta)
            except Exception:
                logger.debug("Ignored exception in logicore/agent/semantic_loop_guard.py:%d", 1431, exc_info=True)

        meta["ok"] = ok
        if blocked:
            meta["loop_blocked"] = True

        return FinalizeOutcome(
            ok=ok,
            text=text,
            meta=meta,
            images=images,
            blocked=blocked,
            stop_hit=stop_hit,
            status=status,
            note=note,
            count=count,
            file_mutated=file_mutated,
            real_file_mutated=real_file_mutated,
            workspace_mutated=workspace_mutated,
            progress_made=bool(tracker.get("progress_made")),
            terminal_reason=str(tracker.get("terminal_reason") or ""),
            terminal_attempts=list(tracker.get("terminal_attempts") or []),
            step_outcome=step_outcome,
            step_delta=step_delta,
        )


__all__ = [
    "READ_ONLY_TOOLS",
    "WORKSPACE_WRITE_TOOLS",
    "BOOKKEEPING_TOOLS",
    "STATE_BOOKKEEPING_TOOLS",
    "SCREENSHOT_TOOLS",
    "UI_MUTATION_TOOLS",
    "PrescreenResult",
    "FinalizeOutcome",
    "SemanticLoopGuard",
    "is_read_only_tool",
    "loop_key",
    "coarse_target",
    "output_line_numbers",
    "result_digest",
    "error_signature",
    "file_content_version",
    "file_lines_version",
    "ranges_cover",
    "detect_oscillation",
]
