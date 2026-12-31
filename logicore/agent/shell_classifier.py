"""OS-agnostic shell command classification, range extraction, and output normalization.

Directly adapted from ``context_agent/agent.py`` and extended per the merge plan's
OS-agnostic contract to classify POSIX (bash/zsh/sh), PowerShell, and cmd commands
uniformly across macOS, Linux, and Windows.
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import os
import re
import tempfile
from typing import Any, List, Optional, Tuple

from logicore.runtime.context.experiment.utilities.files import path_key

# Read-only command verbs across POSIX, PowerShell (incl. standard aliases), and cmd.
_INSPECT_SHELL_RE = re.compile(
    r"^\s*(?:"
    # POSIX
    r"ls|pwd|cat|head|tail|find|grep|egrep|fgrep|rg|wc|file|echo|printf|sed|awk|sort|uniq|stat|"
    r"which|type|id|whoami|uname|ps|df|du|free|w|who|users|env|printenv|date|uptime|"
    r"diff|cmp|readlink|realpath|basename|dirname|cut|tr|jq|"
    r"command\s+-[vV]\b|"
    # PowerShell cmdlets & read-only aliases
    r"Get-Content|gc|Get-ChildItem|gci|Select-String|sls|Get-Location|gl|Get-Command|gcm|"
    r"Test-Path|Measure-Object|Get-Item|Get-ItemProperty|Get-Process|Get-Date|Get-Host|"
    r"Get-Variable|Get-Module|Write-Output|Select-Object|Where-Object|Sort-Object|"
    r"Format-Table|Format-List|Out-String|Resolve-Path|Split-Path|Join-Path|ConvertFrom-Json|"
    # cmd basics
    r"dir|findstr|where|ver|hostname|more"
    r")\b",
    re.I,
)

# File-descriptor redirections (e.g. `2>&1`, `2>/dev/null`) are not mutations.
_SHELL_FD_REDIR_RE = re.compile(r"\b[12]?>(?:&[12]|/dev/null|\$null|NUL)\b", re.I)

# Mutations across POSIX, PowerShell, and cmd.
_SHELL_MUTATION_RE = re.compile(
    # Redirection must be a shell operator (whitespace/digit before `>`, or attached
    # to a word like `cat x>out`) — a bare `>` inside quoted replacements or `->` arrows
    # is not a write. Callers additionally strip quoted text before searching.
    r"(?:(?:^|\s)\d*>>?\s*\S+|\w>+\s*\S+"
    # POSIX mutations
    r"|\|\s*tee\b|\bsed\s+(?:-i\b|--in-place\b)"
    r"|\b(?:mkdir|rm|mv|cp|chmod|chown|chgrp|setfacl|touch|ln|install|apt(?:-get)?|dpkg|"
    r"useradd|usermod|groupadd|tee)\b"
    # PowerShell mutations & side-effecting cmdlets
    r"|\b(?:Set-Content|Add-Content|Out-File|Remove-Item|New-Item|Copy-Item|Move-Item|"
    r"Rename-Item|Clear-Content|Tee-Object|Invoke-Expression|iex|Start-Process|"
    r"Invoke-WebRequest|Invoke-RestMethod|Install-Module|Install-Package)\b"
    # cmd mutations (command-position only so extensions like `README.md` never false-match)
    r"|(?:^|[;&|]\s*)(?:del|erase|rd|rmdir|md|copy|xcopy|move|ren|robocopy)\b"
    # Cross-OS package managers & mutating git commands
    r"|\b(?:pip3?|uv\s+pip|npm|brew|choco|winget|scoop)\s+install\b"
    r"|\bgit\s+(?:commit|checkout|reset|clean|apply|merge|rebase)\b)",
    re.I,
)

_NOOP_ENV_PROBE_RE = re.compile(
    r"^\s*(?:pip3?\s+(?:show|list|freeze|check)|conda\s+list|npm\s+list|"
    r"(?:which|type|where|command\s+-[vV])\b|"
    r"Get-Command\b|Get-Module\s+[^\n|;&]*-ListAvailable\b|"
    r"(?:python3?|py(?:\s+-\d+(?:\.\d+)?)?)\s+--version)\b",
    re.I,
)

_INSTALL_RE = re.compile(r"\b(?:pip3?|uv\s+pip)\s+install\b", re.I)

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_UNC_PATH_RE = re.compile(r"^\\\\[^\\]+\\[^\\]+")
_CMD_SWITCH_RE = re.compile(r"^/[A-Za-z?]{1,3}$")
_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")

BASH_TOOLS = frozenset({"bash", "bash_action"})


def canonical_path(raw: Any, base_dir: Optional[str] = None) -> str:
    """Canonical cross-OS spelling of a path arg (collapses spill aliases & Windows case)."""
    text = str(raw or "").strip().strip("'\"")
    if not text:
        return text
    norm_slash = text.replace("\\", "/")
    m = re.search(r"/spill/([^/\s'\"]+)$", norm_slash)
    if m:
        return "spill/" + m.group(1)
    if norm_slash.startswith(("spill/", "./spill/", "/workspace/spill/")):
        return "spill/" + norm_slash.split("spill/", 1)[1].lstrip("/")
    if base_dir and not os.path.isabs(text) and not _WIN_DRIVE_RE.match(text) and not _UNC_PATH_RE.match(text):
        return path_key(os.path.join(base_dir, text))
    return path_key(text)


def bash_command(name: str, args: Any) -> str:
    """Extract the command string from a bash/bash_action tool call."""
    if not isinstance(args, dict) or name not in BASH_TOOLS:
        return ""
    raw = args.get("command") if name == "bash" else args.get("script")
    return raw if isinstance(raw, str) else ""


def strip_quoted(command: str) -> str:
    """Blank same-line quoted spans so `>`/keywords inside strings don't look like operators."""
    return re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", "''", command or "")


def split_shell_segments(command: str) -> Optional[List[str]]:
    """Split ``command`` on unquoted ``&&``, ``||``, ``;``, ``|``, and newlines.

    Returns ``None`` if command substitution (``$(...)`` or backticks) or backgrounding
    (single ``&``) appears outside single quotes, because nested/background commands
    cannot be assumed read-only.
    """
    text = command or ""
    segments: List[str] = []
    buf: List[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_single:
            buf.append(ch)
            if ch == "'":
                in_single = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(text[i + 1])
            i += 2
            continue
        if ch == "`":
            return None
        if ch == "$" and i + 1 < n and text[i + 1] == "(":
            return None
        if in_double:
            buf.append(ch)
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == '"':
            in_double = True
            buf.append(ch)
            i += 1
            continue
        if ch == "\n" or ch == ";":
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            i += 1
            continue
        if ch in ("&", "|"):
            if i + 1 < n and text[i + 1] == ch:
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 2
                continue
            if ch == "|":
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 1
                continue
            # Single unquoted '&' backgrounds a command; do not treat as read-only.
            return None
        buf.append(ch)
        i += 1
    if in_single or in_double:
        return None
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def is_inspect_bash(command: str) -> bool:
    """Whether every segment of a shell command performs read-only inspection."""
    cmd = (command or "").strip()
    if not cmd:
        return False
    # Strip benign fd redirections (e.g. `2>&1`, `2>/dev/null`, `2>$null`) BEFORE
    # splitting so `&` inside `2>&1` is not mistaken for a background operator.
    segments = split_shell_segments(_SHELL_FD_REDIR_RE.sub("", cmd))
    if not segments:
        return False
    for seg in segments:
        if not _INSPECT_SHELL_RE.match(seg):
            return False
        stripped = strip_quoted(_SHELL_FD_REDIR_RE.sub("", seg))
        if _SHELL_MUTATION_RE.search(stripped):
            return False
        if re.match(r"^\s*find\b", seg, re.I) and re.search(
            r"(?:^|\s)['\"]?-(?:delete|exec|execdir|ok|okdir|fprint|fprint0|fprintf|fls)['\"]?(?:\s|$|=)",
            seg,
            re.I,
        ):
            return False
        if re.match(r"^\s*sed\b", seg, re.I):
            if re.search(r"(?:^|\s)(?:['\"]?-i['\"]?(?:\S*)?|['\"]?--in-place\b)", seg, re.I):
                return False
            # Reject GNU sed `e` (execute) or `w` (write file) script flags.
            if re.search(r"(?:^|[;}\s])[ew](?:\s|$|/)", seg):
                return False
        if re.match(r"^\s*awk\b", seg, re.I) and re.search(
            r"\bsystem\s*\(|>\s*[\"']?|\|\s*[\"']", seg
        ):
            return False
    return True


def _extract_python_source(command: str) -> Optional[str]:
    """Extract inline Python source from ``python -c ...`` or ``python - <<EOF``."""
    cmd = (command or "").strip()
    m_here = re.match(
        r"^(?:python3?(?:\.exe)?|py(?:\s+-\d+(?:\.\d+)?)?)\s+(?:-\s*)?<<-?\s*['\"]?([A-Za-z_][A-Za-z0-9_]*)['\"]?\s*\n(.*?)\n\1\s*$",
        cmd,
        re.I | re.S,
    )
    if m_here:
        return m_here.group(2)
    m_c = re.match(
        r"^(?:python3?(?:\.exe)?|py(?:\s+-\d+(?:\.\d+)?)?)\s+-c\s+(.+)$",
        cmd,
        re.I | re.S,
    )
    if not m_c:
        return None
    raw = m_c.group(1).strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
        return raw[1:-1]
    return raw


def _is_safe_python_read_ast(src: str) -> bool:
    """Strictly verify via AST that a Python probe performs only read-only inspection."""
    import ast

    try:
        tree = ast.parse(src)
    except SyntaxError:
        return False

    blocked_imports = {
        "os", "shutil", "subprocess", "socket", "urllib", "requests", "http",
        "ctypes", "importlib", "runpy", "multiprocessing", "tempfile", "pickle",
    }
    blocked_calls = {
        "exec", "eval", "compile", "__import__", "getattr", "setattr", "delattr",
        "globals", "locals", "vars", "system", "popen", "remove", "unlink",
        "rename", "replace", "mkdir", "makedirs", "rmdir", "rmtree",
        "write", "writelines", "write_text", "write_bytes", "truncate",
    }
    saw_read = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] in blocked_imports for a in node.names):
                return False
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".")[0]
            if mod in blocked_imports:
                return False
        elif isinstance(node, ast.Call):
            fname = None
            if isinstance(node.func, ast.Name):
                fname = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fname = node.func.attr
            if fname in blocked_calls:
                return False
            if fname == "open":
                saw_read = True
                # Only allow default (read) or explicit read-only literal modes.
                mode_node = node.args[1] if len(node.args) >= 2 else None
                for kw in node.keywords:
                    if kw.arg == "mode":
                        mode_node = kw.value
                if mode_node is not None:
                    if not (isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str)):
                        return False
                    if any(ch in mode_node.value for ch in "wax+"):
                        return False
            elif fname in ("read_text", "read_bytes", "read", "readlines"):
                saw_read = True
    return saw_read


def is_python_read_probe(command: str) -> bool:
    """Whether a standalone python/py -c or heredoc command only reads files and prints."""
    cmd = (command or "").strip()
    if not cmd:
        return False
    # Reject chained shell commands (`&&`, `||`, `;`, `|`, `&`) unless it's a pure heredoc.
    src = _extract_python_source(cmd)
    if src is None:
        return False
    return _is_safe_python_read_ast(src)


def is_read_only_bash(command: str) -> bool:
    """Read-only shell command: POSIX/PowerShell/cmd inspect verbs or a python read probe."""
    return is_inspect_bash(command) or is_python_read_probe(command)


def _temp_prefixes() -> Tuple[str, ...]:
    prefixes = ["/tmp/"]
    try:
        td = tempfile.gettempdir().replace("\\", "/").rstrip("/") + "/"
        if td not in prefixes:
            prefixes.append(td)
    except Exception:
        logger.debug("Ignored exception in logicore/agent/shell_classifier.py:%d", 324, exc_info=True)
    return tuple(prefixes)


def candidate_files(command: str, base_dir: Optional[str] = None) -> List[str]:
    """Explicit file paths mentioned in a shell command (cross-OS; globs kept as-is).

    Route-like tokens (e.g. ``"/api/chat"`` inside a grep pattern) and cmd switches
    (e.g. ``/s``) are ignored so single-target coverage accounting stays accurate.
    """
    out: List[str] = []
    temp_prefixes = _temp_prefixes()
    for tok in re.findall(r"'([^']+)'|\"([^\"]+)\"|([^\s|;&<>]+)", command or ""):
        raw = next(g for g in tok if g)
        raw = raw.strip().rstrip(",")
        if not raw or raw.startswith(("-", "http://", "https://", "/dev/", "$")):
            continue
        if _CMD_SWITCH_RE.match(raw):
            continue
        is_win = bool(_WIN_DRIVE_RE.match(raw) or _UNC_PATH_RE.match(raw))
        has_ext = bool(_EXT_RE.search(raw))
        norm = raw.replace("\\", "/")
        if norm.startswith("/") and not is_win and not has_ext:
            if not any(norm.startswith(p) for p in temp_prefixes) and not os.path.exists(raw):
                continue
        if is_win or "/" in raw or "\\" in raw or has_ext:
            canon = canonical_path(raw, base_dir=base_dir)
            if canon not in out:
                out.append(canon)
    return out


def single_file_candidate(
    cmd: str,
    resolve_fn=None,
    base_dir: Optional[str] = None,
) -> Optional[str]:
    """The one concrete file a shell command operates on, if unambiguous."""
    files: List[str] = []
    for cand in candidate_files(cmd, base_dir=base_dir):
        if "*" in cand or "?" in cand:
            continue
        resolved = resolve_fn(cand) if callable(resolve_fn) else cand
        if _EXT_RE.search(cand) or os.path.isfile(resolved):
            if cand not in files:
                files.append(cand)
    return files[0] if len(files) == 1 else None


def bash_reads_file(cmd: str, path: str, base_dir: Optional[str] = None) -> bool:
    """Whether this shell command actually reads ``path`` (POSIX, PowerShell, or cmd)."""
    target = canonical_path(path, base_dir=base_dir)
    if is_python_read_probe(cmd) and target in candidate_files(cmd, base_dir=base_dir):
        return True
    for seg in re.split(r"\s*(?:&&|\|\||;|\|)\s*", cmd or ""):
        vm = re.match(
            r"\s*(cat|sed|head|tail|grep|egrep|fgrep|rg|awk|type|more|findstr|"
            r"Get-Content|gc|Select-String|sls)\b",
            seg,
            re.I,
        )
        if not vm:
            continue
        if target in candidate_files(strip_quoted(seg), base_dir=base_dir):
            return True
        verb = vm.group(1).lower()
        if verb in ("cat", "sed", "head", "tail", "type", "more", "get-content", "gc"):
            if target in candidate_files(seg, base_dir=base_dir):
                return True
    return False


def is_noop_env_probe(command: str, output: str) -> bool:
    """Whether a shell command only probed env state or ran a no-op package install."""
    cmd = (command or "").strip()
    if not cmd:
        return False
    if _NOOP_ENV_PROBE_RE.match(cmd):
        return True
    if _INSTALL_RE.search(cmd) and "Successfully installed" not in (output or ""):
        return True
    return False


def bash_modifies_files(command: str, output: str) -> bool:
    """Whether a passing shell command actually wrote files or installed packages."""
    cmd = (command or "").strip()
    if not cmd or is_read_only_bash(cmd) or is_noop_env_probe(cmd, output):
        return False
    stripped = strip_quoted(_SHELL_FD_REDIR_RE.sub("", cmd))
    return bool(_SHELL_MUTATION_RE.search(stripped))


def normalize_bash_output(text: str) -> str:
    """Strip transient noise (durations, timestamps, hex pointers, PIDs) from shell output."""
    norm = re.sub(r"\|\s*\d+(?:\.\d+)?s\s*\|", "|", text or "")
    norm = re.sub(r"(\b(?:in|after|took|elapsed)\s+)\d+(?:\.\d+)?\s*(?:ms|s)\b", r"\1<DUR>", norm, flags=re.I)
    norm = re.sub(
        r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b",
        "<TS>",
        norm,
    )
    norm = re.sub(r"\b\d{2}:\d{2}:\d{2}(?:\.\d+)?\b", "<TIME>", norm)
    norm = re.sub(
        r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+\d{2}:\d{2}\b",
        "<DATETIME>",
        norm,
    )
    norm = re.sub(r"\bload average:\s*[\d.,\s]+", "load average: <LOAD>", norm)
    norm = re.sub(r"\bup\s+\d+\s+(?:min|days?|hours?)\b", "up <UP>", norm)
    norm = re.sub(r"\b0x[0-9a-fA-F]{6,}\b", "<HEX>", norm)
    norm = re.sub(r"(?i)\b(pid\s*[=:]\s*)\d+", r"\1<PID>", norm)
    norm = re.sub(r"/proc/\d+/", "/proc/<PID>/", norm)
    if re.search(r"(?m)^\s*(?:\S+\s+){0,2}PID\b", norm):
        pid_col: Optional[int] = None
        out_lines: List[str] = []
        for ln in norm.splitlines():
            if not ln.strip() or ln.strip() == "---":
                pid_col = None
                out_lines.append(ln)
                continue
            if re.match(r"^\s*(?:\S+\s+){0,2}PID\b", ln):
                toks = ln.split()
                pid_col = toks.index("PID") if "PID" in toks else 0
                out_lines.append(ln)
                continue
            if pid_col is not None:
                ln = re.sub(
                    rf"^(\s*(?:\S+\s+){{{pid_col}}})\d+(?=\s|$)",
                    r"\1<PID>",
                    ln,
                )
            out_lines.append(ln)
        norm = "\n".join(out_lines)
    return norm


def extract_shell_read_ranges(
    cmd: str,
    get_total_lines,
    base_dir: Optional[str] = None,
) -> List[Tuple[str, int, int]]:
    """Parse explicit ``(file, start, end)`` ranges read by POSIX, PowerShell, or cmd segments."""
    out: List[Tuple[str, int, int]] = []
    if not cmd:
        return out
    segments = re.split(r"\s*(?:&&|\|\||;|\|)\s*", cmd)
    for seg in segments:
        seg_files = [f for f in candidate_files(seg, base_dir=base_dir) if "*" not in f and "?" not in f]
        if not seg_files:
            continue
        target = seg_files[0]
        # POSIX sed -n 1,80p
        m = re.search(r"\bsed\s+-n\s+'?\"?(\d+)(?:,(\d+|\$))?p\b", seg)
        if m:
            start = int(m.group(1))
            end_s = m.group(2)
            total = get_total_lines(target)
            if end_s in (None, "$"):
                end = total if end_s == "$" and total else start
            else:
                end = int(end_s)
            if total:
                end = min(end, total)
            out.append((target, start, max(start, end)))
            continue
        # POSIX head
        m = re.search(r"\bhead\s+(?:-n\s+|\-)(\d+)\b", seg)
        if m:
            total = get_total_lines(target)
            end = int(m.group(1))
            if total:
                end = min(end, total)
            out.append((target, 1, end))
            continue
        # POSIX tail
        m = re.search(r"\btail\s+(?:-n\s+|\-)?(\d+)\b", seg)
        if m:
            total = get_total_lines(target)
            if total:
                out.append((target, max(1, total - int(m.group(1)) + 1), total))
            continue
        # PowerShell Get-Content -TotalCount / -Head / -Tail
        m_ps_head = re.search(r"\b(?:Get-Content|gc)\b[^\n|;&]*-(?:TotalCount|Head|First)\s+(\d+)\b", seg, re.I)
        if m_ps_head:
            total = get_total_lines(target)
            end = int(m_ps_head.group(1))
            if total:
                end = min(end, total)
            out.append((target, 1, end))
            continue
        m_ps_tail = re.search(r"\b(?:Get-Content|gc)\b[^\n|;&]*-Tail\s+(\d+)\b", seg, re.I)
        if m_ps_tail:
            total = get_total_lines(target)
            if total:
                out.append((target, max(1, total - int(m_ps_tail.group(1)) + 1), total))
            continue
        # Full-file reads: POSIX cat, PowerShell Get-Content/gc (no -TotalCount/-Tail), cmd type
        if (
            (re.search(r"\bcat\b", seg) and not re.search(r"\bcat\b[^|;&]*>", seg))
            or (re.search(r"^\s*(?:Get-Content|gc)\b", seg, re.I) and not re.search(r"\bOut-File|Set-Content|Add-Content|>", seg, re.I))
            or (re.search(r"^\s*type\b", seg, re.I) and not re.search(r">", seg))
        ):
            for f in seg_files:
                total = get_total_lines(f)
                if total:
                    out.append((f, 1, total))
            continue
    return out


__all__ = [
    "BASH_TOOLS",
    "canonical_path",
    "bash_command",
    "strip_quoted",
    "split_shell_segments",
    "is_inspect_bash",
    "is_python_read_probe",
    "is_read_only_bash",
    "candidate_files",
    "single_file_candidate",
    "bash_reads_file",
    "is_noop_env_probe",
    "bash_modifies_files",
    "normalize_bash_output",
    "extract_shell_read_ranges",
]
