import logging
logger = logging.getLogger(__name__)
import ast
import difflib
import json
import os
import re
import fnmatch
import shutil
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Literal, Set, Tuple, Union
from pydantic import BaseModel, Field
from .base import BaseTool, ToolResult, get_tool_context
from .dedup import file_state_cache
from logicore.utilities.file_text import decode_text_file, encode_text_file, TextFileError
from logicore.utils.files import (
    atomic_write_bytes,
    file_version,
    path_key,
)
from logicore.utils.text import clip, extract_think


def _fmt_size(n: int) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KiB"
    return f"{n / (1024 * 1024):.1f} MiB"


def _note_tracker_write(abs_path: str, version: str, total_lines: int, *, created: bool, edit: bool, read_range=None) -> None:
    try:
        tctx = get_tool_context()
        tracker = getattr(tctx, "file_tracker", None) if tctx is not None else None
        if tracker is not None and hasattr(tracker, "note_write"):
            tracker.note_write(abs_path, version, total_lines, created=created, edit=edit, read_range=read_range)
    except Exception:
        logger.debug("Ignored exception in logicore/tools/filesystem.py:%d", 40, exc_info=True)


def _note_tracker_read(abs_path: str, first: int, last: int, total: int, version: str) -> bool:
    try:
        tctx = get_tool_context()
        tracker = getattr(tctx, "file_tracker", None) if tctx is not None else None
        if tracker is not None and hasattr(tracker, "note_read"):
            return bool(tracker.note_read(abs_path, first, last, total, version))
    except Exception:
        logger.debug("Ignored exception in logicore/tools/filesystem.py:%d", 50, exc_info=True)
    return False

# --- Workspace Boundary ---
# Set via set_workspace_root() to enable path traversal protection.
# When set, all file operations are confined to this directory.
_workspace_root: Optional[str] = None

# System directories that should never be accessed
if os.name == 'nt':
    # Windows
    _BLOCKED_PATHS = [
        'C:\\Windows', 'C:\\Windows\\System32', 'C:\\Windows\\SysWOW64',
        'C:\\Program Files', 'C:\\Program Files (x86)',
        'C:\\Boot', 'C:\\Recovery',
    ]
else:
    # Unix/Linux/macOS
    _BLOCKED_PATHS = [
        '/etc', '/boot', '/sys', '/proc', '/dev',
        '/usr/sbin', '/sbin', '/root',
    ]

def set_workspace_root(root: str):
    """Set the workspace root for path traversal protection."""
    global _workspace_root
    # realpath (not abspath): macOS tmp dirs are symlinked (/var -> /private/var),
    # and abspath-only comparison then rejects every relative path as "outside".
    _workspace_root = os.path.realpath(root) if root else None

def get_workspace_root() -> Optional[str]:
    """Get the current workspace root."""
    return _workspace_root

def validate_path(file_path: str) -> tuple[bool, str]:
    """Validate that a path is safe to access.
    
    Returns (is_valid, error_message).
    Checks:
      1. Path is not within blocked system directories
      2. Path stays within workspace root (if set)
    """
    abs_path = os.path.realpath(file_path)

    # Check blocked system paths
    for blocked in _BLOCKED_PATHS:
        try:
            if os.path.commonpath([abs_path, os.path.realpath(blocked)]) == os.path.realpath(blocked):
                return False, f"Access denied: path is within system directory '{blocked}'"
        except (ValueError, OSError):
            logger.debug("Ignored exception in logicore/tools/filesystem.py:%d", 100, exc_info=True)

    # Check workspace boundary: prefer request-scoped ToolContext.workspace_root
    # over module-global _workspace_root so concurrent agents/tests stay isolated.
    ctx = get_tool_context()
    effective_root = (
        os.path.realpath(ctx.workspace_root)
        if ctx is not None and ctx.workspace_root
        else _workspace_root
    )
    if effective_root:
        try:
            if os.path.commonpath([abs_path, effective_root]) != effective_root:
                return False, f"Access denied: path '{file_path}' is outside workspace root"
        except (ValueError, OSError):
            return False, f"Access denied: cannot resolve path '{file_path}'"

    return True, ""

# --- Shared State ---
global_read_files_tracker: Set[str] = set()
_READ_TRACKER_MAX = 1000
_read_tracker_order: deque = deque(maxlen=_READ_TRACKER_MAX)

def validate_read_before_edit(file_path: str) -> bool:
    return os.path.abspath(file_path) in global_read_files_tracker

def get_read_before_edit_error(file_path: str) -> str:
    return f"File must be read before editing. Use read_file tool first: {file_path}"

# --- Schemas ---

class ReadFileParams(BaseModel):
    file_path: str = Field(..., description='Path to file.')
    start_line: Optional[int] = Field(None, description='Starting line number (1-indexed, optional)', ge=1)
    end_line: Optional[int] = Field(None, description='Ending line number (1-indexed, optional)', ge=1)
    offset: Optional[int] = Field(None, description='Alias for start_line (1-indexed, optional)', ge=1)
    limit: Optional[int] = Field(None, description='Optional maximum number of lines to return', ge=1, le=5000)
    start_char: int = Field(0, description='Optional character offset within long lines', ge=0)

class WriteChunkSectionParams(BaseModel):
    title: str = Field(..., description='Short section title')
    instructions: str = Field(..., description='Detailed instructions for generating this section')
    target_lines: Optional[int] = Field(None, description='Approximate target line count')
    starts_with: Optional[str] = Field(None, description='Optional boundary marker this section starts with')
    ends_with: Optional[str] = Field(None, description='Optional boundary marker this section ends with')

class WriteFileParams(BaseModel):
    file_path: str = Field(..., description='Path for new file/directory.')
    content: Optional[str] = Field(None, description='File content (required for single-shot writes; use "" for directories). Omit when using sections for chunked writes.')
    file_type: Literal['file', 'directory'] = Field('file', description='Create file or directory')
    overwrite: bool = Field(False, description='Overwrite existing file')
    append: bool = Field(False, description='Append content to existing file (creates if missing)')
    contract: str = Field('', description='Chunked mode only: shared contract (imports, names, styles, schemas) every section follows')
    sections: Optional[List[WriteChunkSectionParams]] = Field(None, description='Chunked mode: ordered list of sections to generate across requests and stitch atomically into file_path')
    parallel: bool = Field(True, description='Chunked mode only: generate sections concurrently (default True)')
    max_workers: int = Field(4, description='Chunked mode only: maximum parallel section workers (1-6)', ge=1, le=6)

class EditFileParams(BaseModel):
    file_path: str = Field(..., description='Path to file to edit.')
    old_text: Optional[str] = Field(None, description='Exact text to replace. Required if start_line/end_line not provided.')
    new_text: str = Field(..., description='Replacement text.')
    replace_all: bool = Field(False, description='Replace all occurrences (only for text matching).')
    start_line: Optional[int] = Field(None, description='Start line for replacement (1-indexed).')
    end_line: Optional[int] = Field(None, description='End line for replacement (1-indexed).')

class DeleteFileParams(BaseModel):
    file_path: str = Field(..., description='Path to file/directory to delete.')
    recursive: bool = Field(False, description='Delete directories and their contents.')

class ListFilesParams(BaseModel):
    directory: str = Field('.', description='Directory path to list.')
    pattern: str = Field('*', description='File pattern filter.')
    recursive: bool = Field(False, description='List subdirectories recursively.')
    show_hidden: bool = Field(False, description='Include hidden files (starting with .).')
    tree: bool = Field(False, description='Return output as a visual tree structure (like unix tree command).')
    ignore_patterns: List[str] = Field(
        default=['__pycache__', '.git', 'node_modules', '*.pyc', 'venv', '.env'], 
        description='List of patterns to ignore.'
    )

class SearchFilesParams(BaseModel):
    pattern: str = Field(..., description='Text to search for.')
    file_pattern: str = Field('*', description='File pattern filter (e.g., "*.py").')
    directory: str = Field('.', description='Directory to search in.')
    case_sensitive: bool = Field(False, description='Case-sensitive search.')
    pattern_type: Literal['substring', 'regex', 'exact', 'fuzzy'] = Field('substring', description='Match type.')
    file_types: Optional[Union[str, List[str]]] = Field(None, description='File extensions to include (list or comma-separated string).')
    exclude_dirs: Optional[Union[str, List[str]]] = Field(None, description='Directories to skip (list or comma-separated string).')
    exclude_files: Optional[Union[str, List[str]]] = Field(None, description='File patterns to skip (list or comma-separated string).')
    max_results: int = Field(100, description='Maximum results to return (1-1000)', ge=1, le=1000)
    context_lines: int = Field(0, description='Lines of context around matches (0-10)', ge=0, le=10)
    group_by_file: bool = Field(False, description='Group results by filename.')

class SearchTextParams(BaseModel):
    keyword: str = Field(..., description='The keyword or regex pattern to search for.')
    directory: str = Field('.', description='The directory to search in.')
    file_pattern: Optional[str] = Field(None, description='Glob pattern to filter files to be searched (e.g., "*.py", "**/*.js").')

# --- Tools ---

class ReadFileTool(BaseTool):
    name = "read_file"
    description = "Read file contents with optional line range. REQUIRED before edit_file."
    args_schema = ReadFileParams

    def is_read_only(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def is_concurrency_safe(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def run(
        self,
        file_path: str,
        start_line: int = None,
        end_line: int = None,
        offset: int = None,
        limit: int = None,
        start_char: int = 0,
    ) -> ToolResult:
        try:
            if not isinstance(file_path, str) or not file_path.strip():
                return ToolResult(
                    success=False,
                    error="read_file requires a non-empty 'file_path' argument. "
                          "Provide the path of the file to read, e.g. {\"file_path\": \"logicore/agent/base.py\"}.",
                )
            is_valid, err = validate_path(file_path)
            if not is_valid:
                return ToolResult(success=False, error=err)

            abs_path = os.path.realpath(file_path)
            if not os.path.exists(abs_path):
                return ToolResult(success=False, error="File not found")
            if not os.path.isfile(abs_path):
                return ToolResult(success=False, error="Path is not a file")
            if os.path.getsize(abs_path) > 50 * 1024 * 1024: # 50MB limit
                return ToolResult(success=False, error="File too large (max 50MB)")

            # Normalize alias params (offset/limit alongside start_line/end_line)
            if start_line is None and offset is not None:
                start_line = offset
            if end_line is None and limit is not None:
                base = start_line if start_line is not None else 1
                end_line = base + max(1, int(limit)) - 1

            # Reject binary files cleanly without corrupting output
            with open(abs_path, "rb") as probe:
                if b"\x00" in probe.read(8192):
                    return ToolResult(
                        success=False,
                        error=f"'{file_path}' looks binary ({_fmt_size(os.path.getsize(abs_path))}); cannot read as text. For images, use view_image.",
                    )

            start_idx = max(0, start_line - 1) if start_line is not None else None
            end_limit = end_line
            version = file_version(abs_path) or ""

            # Bypass the [FILE_READ_CACHED] stub if this file's previous read was
            # evicted from context (clear/compact), so post-eviction re-reads return
            # real content instead of pointing at a cleared message.
            _evicted = False
            try:
                _tctx = get_tool_context()
                if _tctx is not None and _tctx.file_tracker is not None:
                    _evicted = _tctx.file_tracker.eviction_epoch(abs_path) > 0
            except Exception:
                _evicted = False

            cached_entry = None if (_evicted or start_char) else file_state_cache.get(abs_path, offset=start_idx, limit=end_limit)
            if cached_entry is not None:
                global_read_files_tracker.add(abs_path)
                _read_tracker_order.append(abs_path)
                while len(global_read_files_tracker) > _READ_TRACKER_MAX:
                    oldest = _read_tracker_order.popleft()
                    global_read_files_tracker.discard(oldest)

                stub = (
                    f"[FILE_READ_CACHED] File unchanged since last read "
                    f"(mtime={cached_entry.mtime:.6f}, content_hash={cached_entry.content_hash[:8]}). "
                    f"The content from the earlier read_file tool_result in this conversation "
                    f"is still current — refer to that instead of re-reading."
                )
                return ToolResult(
                    success=True,
                    content=stub,
                    meta={"path": path_key(abs_path), "display": file_path, "version": version, "cached": True},
                )

            with open(abs_path, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()

            global_read_files_tracker.add(abs_path)
            _read_tracker_order.append(abs_path)
            while len(global_read_files_tracker) > _READ_TRACKER_MAX:
                oldest = _read_tracker_order.popleft()
                global_read_files_tracker.discard(oldest)
            lines = content.splitlines()
            total_lines = len(lines)

            if start_line is not None or end_line is not None:
                eff_start_idx = start_idx if start_idx is not None else 0
                eff_end = end_line if end_line is not None else total_lines
                if total_lines > 0 and eff_start_idx >= total_lines:
                    return ToolResult(success=False, error="Start line exceeds file length")
                slice_lines = lines[eff_start_idx:eff_end]
                if start_char:
                    slice_lines = [ln[start_char:] for ln in slice_lines]
                selected_content = "\n".join(slice_lines)
                first = eff_start_idx + 1 if slice_lines else 0
                last = eff_start_idx + len(slice_lines) if slice_lines else 0
                file_state_cache.set(abs_path, content, offset=start_idx, limit=end_limit)
                _note_tracker_read(abs_path, first, last, total_lines, version)
                return ToolResult(
                    success=True,
                    content=selected_content,
                    meta={
                        "path": path_key(abs_path),
                        "display": file_path,
                        "version": version,
                        "range": [first, last],
                        "start_char": int(start_char or 0),
                        "total_lines": total_lines,
                    },
                )
            else:
                if start_char:
                    selected_content = "\n".join(ln[start_char:] for ln in lines)
                else:
                    selected_content = content
                file_state_cache.set(abs_path, content, offset=None, limit=None)
                first = 1 if total_lines else 0
                _note_tracker_read(abs_path, first, total_lines, total_lines, version)
                return ToolResult(
                    success=True,
                    content=selected_content,
                    meta={
                        "path": path_key(abs_path),
                        "display": file_path,
                        "version": version,
                        "range": [first, total_lines],
                        "start_char": int(start_char or 0),
                        "total_lines": total_lines,
                    },
                )

        except Exception as e:
            return ToolResult(success=False, error=f"Failed to read file: {e}")

class WriteFileTool(BaseTool):
    name = "write_file"
    description = (
        "Create or overwrite files/directories. Pass 'content' for normal single-shot or append writes, "
        "or pass 'sections' (with optional 'contract') for chunked multi-section generation with automatic "
        "continuation, boundary stitching, syntax check (.py/.json), and atomic commit."
    )
    args_schema = WriteFileParams

    def __init__(self, llm_factory=None):
        self._llm_factory = llm_factory

    def _sanitize_content(self, content: str, file_path: str) -> str:
        """Sanitize file content to fix common LLM escaping issues.
        
        LLMs often generate content with:
        - Double-escaped backslashes: \\\\ instead of \\
        - Escaped quotes: \\" instead of "
        - Unnecessary escaping in string literals
        
        This method detects and fixes these patterns.
        """
        import re
        
        # Don't sanitize binary files or specific formats
        ext = os.path.splitext(file_path)[1].lower() if file_path else ''
        binary_extensions = {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.ico', '.pdf', '.zip', '.tar', '.gz'}
        if ext in binary_extensions:
            return content
        
        # Fix double-escaped backslashes (common in Windows paths)
        # Pattern: \\\\ followed by a letter (path separator)
        # Only fix if it looks like a path pattern, not intentional escaping
        if '\\\\' in content:
            # Count double backslashes vs single
            double_bs = content.count('\\\\')
            single_bs = content.count('\\') - (double_bs * 2)
            
            # If there are many double backslashes and few single, likely escaping issue
            if double_bs > 3 and single_bs < double_bs:
                content = content.replace('\\\\', '\\')
        
        # Fix escaped quotes in content
        # Pattern: \\" or \\'
        if '\\"' in content and content.count('\\"') > 2:
            content = content.replace('\\"', '"')
        if "\\'" in content and content.count("\\'") > 2:
            content = content.replace("\\'", "'")
        
        return content

    def run(
        self,
        file_path: str,
        content: Optional[str] = None,
        file_type: str = 'file',
        overwrite: bool = False,
        append: bool = False,
        contract: str = "",
        sections: Optional[List[Any]] = None,
        parallel: bool = True,
        max_workers: int = 4,
    ) -> ToolResult:
        if sections is not None:
            return self._run_chunked(
                file_path=file_path,
                sections=sections,
                contract=contract,
                overwrite=overwrite,
                parallel=parallel,
                max_workers=max_workers,
            )
        if content is None and file_type == 'file':
            return ToolResult(success=False, error="Provide either 'content' or 'sections' to write_file.")
        content = content or ""
        try:
            is_valid, err = validate_path(file_path)
            if not is_valid:
                return ToolResult(success=False, error=err)

            abs_path = os.path.abspath(file_path)
            if file_type == 'directory':
                os.makedirs(abs_path, exist_ok=True)
                return ToolResult(success=True, content=f"Directory created: {file_path}")
            if file_type != 'file':
                return ToolResult(success=False, error="Invalid file_type. Must be 'file' or 'directory'.")

            if os.path.isdir(abs_path):
                return ToolResult(success=False, error=f"'{file_path}' is a directory")

            existed = os.path.exists(abs_path)
            if existed and not overwrite and not append:
                return ToolResult(success=False, error="File already exists. Use overwrite=true or append=true.")

            newline, bom = "\n", False
            old_bytes = b""
            if existed:
                try:
                    with open(abs_path, "rb") as fh:
                        old_bytes = fh.read()
                except OSError:
                    old_bytes = b""
                try:
                    _, newline, bom = decode_text_file(abs_path)
                except TextFileError:
                    newline, bom = "\n", False

            # Sanitize content to fix common LLM escaping issues
            content = self._sanitize_content(content, file_path)
            text = content.replace("\r\n", "\n")

            if append and existed:
                chunk_bytes = encode_text_file(text, newline, False)
                new_bytes = old_bytes + chunk_bytes
                unchanged = len(chunk_bytes) == 0
                if not unchanged:
                    atomic_write_bytes(abs_path, new_bytes)
                    file_state_cache.invalidate(abs_path)
                version = file_version(abs_path) or ""
                full_text = new_bytes.decode("utf-8", "replace").replace("\r\n", "\n")
                total_lines = full_text.count("\n") + (0 if (full_text.endswith("\n") or not full_text) else 1)
                added_lines = text.count("\n") + (0 if (text.endswith("\n") or not text) else 1)
                _note_tracker_write(abs_path, version, total_lines, created=False, edit=False)
                return ToolResult(
                    success=True,
                    content=f"Appended to {file_path} (+{added_lines} lines, total {total_lines} lines, {_fmt_size(len(new_bytes))}, version {version}).",
                    meta={
                        "path": path_key(abs_path),
                        "display": file_path,
                        "version": version,
                        "unchanged": unchanged,
                        "appended": True,
                    },
                )

            new_bytes = encode_text_file(text, newline, bom)
            unchanged = existed and (old_bytes == new_bytes)
            if not unchanged:
                atomic_write_bytes(abs_path, new_bytes)
                file_state_cache.invalidate(abs_path)
            version = file_version(abs_path) or ""
            total_lines = text.count("\n") + (0 if (text.endswith("\n") or not text) else 1)
            _note_tracker_write(abs_path, version, total_lines, created=not existed, edit=False)
            verb = "Overwrote" if existed else "Created"
            return ToolResult(
                success=True,
                content=f"{verb} {file_path} ({total_lines} lines, {_fmt_size(len(new_bytes))}, version {version}).",
                meta={
                    "path": path_key(abs_path),
                    "display": file_path,
                    "version": version,
                    "unchanged": unchanged,
                    "appended": False,
                },
            )

        except Exception as e:
            return ToolResult(success=False, error=f"Failed to create file/directory: {e}")

    def _generate_section(
        self,
        factory,
        path: str,
        contract: str,
        sections: List[Dict[str, Any]],
        idx: int,
        ext: str,
        check_cancel=None,
    ) -> Dict[str, Any]:
        t0 = time.monotonic()
        llm, should_close = factory()
        accumulated = ""
        continuations = 0
        reasoning_override: Optional[str] = None
        force_direct = False
        try:
            for _attempt in range(_MAX_SECTION_CONTINUATIONS + 2):
                if check_cancel is not None:
                    check_cancel()
                tail = accumulated[-1200:] if accumulated else None
                messages = _build_section_messages(
                    path, contract, sections, idx,
                    continuation_tail=tail, force_direct=force_direct,
                )
                try:
                    raw, finish_reason = _invoke_chunk_llm(
                        llm, messages,
                        reasoning=reasoning_override,
                        check_cancel=check_cancel,
                    )
                except Exception as exc:
                    if type(exc).__name__ != "IncompleteOutput":
                        raise
                    partial_raw = str(getattr(exc, "partial_text", "") or "")
                    had_think = "<think>" in partial_raw.lower() or "</think>" in partial_raw.lower()
                    partial, _rz = extract_think(partial_raw)
                    if had_think and not accumulated:
                        partial = partial.lstrip("\r\n")
                    partial = _strip_outer_fence(partial, ext)
                    if had_think and not accumulated:
                        partial = partial.lstrip("\r\n")
                    if partial.strip():
                        accumulated = (accumulated + _stitch_overlap(accumulated, partial)) if accumulated else partial
                        continuations += 1
                        if continuations > _MAX_SECTION_CONTINUATIONS:
                            raise RuntimeError(
                                f"section {idx + 1} still hit output limit after {continuations} continuation(s)"
                            ) from exc
                        force_direct = True
                        continue
                    if not force_direct:
                        reasoning_override = "low"
                        force_direct = True
                        continue
                    raise RuntimeError(
                        f"section {idx + 1} hit output limit with no usable text ({exc})"
                    ) from exc

                had_think = "<think>" in raw.lower() or "</think>" in raw.lower()
                visible, _rz = extract_think(raw)
                if had_think and not accumulated:
                    visible = visible.lstrip("\r\n")
                visible = _strip_outer_fence(visible, ext)
                if had_think and not accumulated:
                    visible = visible.lstrip("\r\n")
                accumulated = (accumulated + _stitch_overlap(accumulated, visible)) if accumulated else visible
                if finish_reason in ("length", "max_tokens", "max_tokens_reached", "token_limit"):
                    continuations += 1
                    if continuations > _MAX_SECTION_CONTINUATIONS:
                        raise RuntimeError(
                            f"section {idx + 1} remained truncated after {continuations} continuation(s)"
                        )
                    force_direct = True
                    continue
                if not accumulated.strip():
                    raise RuntimeError(f"section {idx + 1} returned empty content")
                elapsed = round(time.monotonic() - t0, 2)
                lines = accumulated.count("\n") + (0 if accumulated.endswith("\n") else 1)
                return {
                    "index": idx,
                    "title": str(sections[idx].get("title") or f"Section {idx + 1}").strip(),
                    "text": accumulated,
                    "lines": lines,
                    "bytes": len(accumulated.encode("utf-8")),
                    "continuations": continuations,
                    "elapsed_s": elapsed,
                }
            raise RuntimeError(f"section {idx + 1} exceeded retry limit")
        finally:
            if should_close:
                close = getattr(llm, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        logger.debug("Ignored exception in logicore/tools/filesystem.py:%d", 754, exc_info=True)

    def _run_chunked(
        self,
        file_path: str,
        sections: List[Any],
        contract: str = "",
        overwrite: bool = False,
        parallel: bool = True,
        max_workers: int = 4,
    ) -> ToolResult:
        try:
            import json as _json  # noqa: F401
        except Exception:
            logger.debug("Ignored exception in logicore/tools/filesystem.py:%d", 768, exc_info=True)
        if not isinstance(sections, list) or not sections:
            return ToolResult(success=False, error="sections must be a non-empty array of section objects")
        if len(sections) > _MAX_CHUNK_SECTIONS:
            return ToolResult(success=False, error=f"too many sections ({len(sections)}); max is {_MAX_CHUNK_SECTIONS}")
        clean_sections: List[Dict[str, Any]] = []
        for i, item in enumerate(sections):
            if hasattr(item, "model_dump"):
                item = item.model_dump()
            if not isinstance(item, dict):
                return ToolResult(success=False, error=f"section {i + 1} must be an object with title/instructions")
            title = str(item.get("title") or f"Section {i + 1}").strip()
            instr = str(item.get("instructions") or "").strip()
            if not instr and not title:
                return ToolResult(success=False, error=f"section {i + 1} needs instructions")
            clean_sections.append({**item, "title": title, "instructions": instr})

        is_valid, err = validate_path(file_path)
        if not is_valid:
            return ToolResult(success=False, error=err)

        tctx = get_tool_context()
        factory = self._llm_factory or (getattr(tctx, "llm_factory", None) if tctx is not None else None)
        if factory is None:
            return ToolResult(success=False, error="write_file(sections=...) requires an active LLM caller (ToolContext.llm_factory)")
        check_cancel = (tctx.extras.get("check_cancel") if tctx is not None and isinstance(tctx.extras, dict) else None)

        abs_path = os.path.abspath(file_path)
        if os.path.isdir(abs_path):
            return ToolResult(success=False, error=f"'{file_path}' is a directory")
        existed = os.path.exists(abs_path)
        newline, bom = "\n", False
        old_bytes = b""
        if existed:
            if not overwrite:
                return ToolResult(
                    success=False,
                    error=f"'{file_path}' already exists. Call write_file with overwrite=true to replace it.",
                )
            try:
                with open(abs_path, "rb") as fh:
                    old_bytes = fh.read()
            except OSError:
                old_bytes = b""
            try:
                _, newline, bom = decode_text_file(abs_path)
            except TextFileError:
                newline, bom = "\n", False

        ext = os.path.splitext(abs_path)[1].lower()
        t_start = time.monotonic()
        workers = max(1, min(_MAX_CHUNK_WORKERS, int(max_workers or 4)))
        results: List[Optional[Dict[str, Any]]] = [None] * len(clean_sections)
        errors: List[str] = []

        if parallel and len(clean_sections) > 1 and workers > 1:
            with ThreadPoolExecutor(max_workers=min(len(clean_sections), workers)) as pool:
                futures = {
                    idx: pool.submit(
                        self._generate_section, factory, file_path, contract or "",
                        clean_sections, idx, ext, check_cancel,
                    )
                    for idx in range(len(clean_sections))
                }
                for idx, fut in futures.items():
                    try:
                        results[idx] = fut.result()
                    except Exception as exc:
                        errors.append(f"section {idx + 1} ({clean_sections[idx]['title']}): {exc}")
        else:
            for idx in range(len(clean_sections)):
                try:
                    results[idx] = self._generate_section(
                        factory, file_path, contract or "",
                        clean_sections, idx, ext, check_cancel,
                    )
                except Exception as exc:
                    errors.append(f"section {idx + 1} ({clean_sections[idx]['title']}): {exc}")

        if errors:
            return ToolResult(
                success=False,
                error=(
                    f"Chunked write to '{file_path}' aborted (file left unchanged). Failed section(s):\n"
                    + "\n".join(f"- {e}" for e in errors)
                    + "\nSplit failed section(s) smaller or retry with parallel=false / write_file(append=true)."
                ),
            )

        pieces: List[str] = []
        for item in results:
            assert item is not None
            chunk = item["text"].replace("\r\n", "\n")
            if pieces and not pieces[-1].endswith("\n") and not chunk.startswith("\n"):
                pieces.append("\n")
            pieces.append(chunk)
        full_text = "".join(pieces)
        if full_text and not full_text.endswith("\n"):
            full_text += "\n"
        new_bytes = encode_text_file(full_text, newline, bom)
        unchanged = existed and (old_bytes == new_bytes)
        if not unchanged:
            atomic_write_bytes(abs_path, new_bytes)
            file_state_cache.invalidate(abs_path)
        version = file_version(abs_path) or ""
        total_lines = full_text.count("\n") + (0 if (full_text.endswith("\n") or not full_text) else 1)
        _note_tracker_write(abs_path, version, total_lines, created=not existed, edit=False)
        wall_s = round(time.monotonic() - t_start, 2)
        sec_lines = []
        for item in results:
            assert item is not None
            cont_note = f", {item['continuations']} cont." if item["continuations"] else ""
            sec_lines.append(
                f"  - [{item['index'] + 1}] {item['title']}: {item['lines']} lines, "
                f"{_fmt_size(item['bytes'])}, {item['elapsed_s']}s{cont_note}"
            )
        syntax_warn = _syntax_check(abs_path, full_text)
        mode = f"parallel ({min(len(clean_sections), workers)} workers)" if (parallel and len(clean_sections) > 1 and workers > 1) else "sequential"
        msg = (
            f"{'Overwrote' if existed else 'Created'} {file_path} via {len(clean_sections)} {mode} "
            f"chunk(s) in {wall_s}s ({total_lines} lines, {_fmt_size(len(new_bytes))}, version {version}).\n"
            + "\n".join(sec_lines)
        )
        if syntax_warn:
            msg += f"\n{syntax_warn}"
        return ToolResult(
            success=True,
            content=msg,
            meta={
                "path": path_key(abs_path),
                "display": file_path,
                "version": version,
                "unchanged": unchanged,
                "chunked": True,
                "sections": len(clean_sections),
                "parallel": bool(parallel and len(clean_sections) > 1 and workers > 1),
            },
        )


# --- Chunked Parallel File Writer (ported from context_agent) ---

_MAX_CHUNK_SECTIONS = 20
_MAX_CHUNK_WORKERS = 6
_MAX_SECTION_CONTINUATIONS = 4
_NON_FENCED_EXTS = frozenset({".md", ".markdown", ".txt", ".rst"})


def _strip_outer_fence(text: str, ext: str) -> str:
    """Remove a single outer markdown code fence from non-markdown chunks."""
    if ext.lower() in _NON_FENCED_EXTS:
        return text
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        inner = "\n".join(lines[1:-1])
        return inner + ("\n" if text.endswith("\n") else "")
    return text


def _stitch_overlap(prefix: str, continuation: str) -> str:
    """Trim an exact suffix/prefix seam duplicate (>=20 chars) on continuation."""
    if not prefix or not continuation:
        return continuation
    max_len = min(len(prefix), len(continuation), 400)
    for size in range(max_len, 19, -1):
        if prefix.endswith(continuation[:size]):
            return continuation[size:]
    return continuation


def _syntax_check(path: str, text: str) -> str:
    """Fast stdlib sanity check for Python and JSON deliverables."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".py":
        try:
            ast.parse(text, filename=os.path.basename(path))
        except SyntaxError as exc:
            return f"SYNTAX WARNING (python): line {exc.lineno}: {exc.msg}. Fix with edit_file."
    elif ext == ".json":
        try:
            json.loads(text)
        except ValueError as exc:
            return f"SYNTAX WARNING (json): {exc}. Fix with edit_file."
    return ""


def _build_section_messages(
    path: str,
    contract: str,
    sections: List[Dict[str, Any]],
    idx: int,
    continuation_tail: Optional[str] = None,
    force_direct: bool = False,
) -> List[Dict[str, Any]]:
    total = len(sections)
    sec = sections[idx]
    outline = []
    for i, item in enumerate(sections):
        marker = "  <-- WRITE ONLY THIS SECTION" if i == idx else ""
        title = str(item.get("title") or f"Section {i + 1}").strip()
        target = item.get("target_lines")
        size_note = f" (~{target} lines)" if target else ""
        instr_brief = " ".join(str(item.get("instructions") or "").split())
        if i != idx and instr_brief:
            instr_brief = f" — {clip(instr_brief, 220)}"
        else:
            instr_brief = ""
        outline.append(f"{i + 1}. {title}{size_note}{instr_brief}{marker}")
    bounds = []
    starts = str(sec.get("starts_with") or "").strip()
    ends = str(sec.get("ends_with") or "").strip()
    if starts:
        bounds.append(f"- Must start with / right after: {starts}")
    if ends:
        bounds.append(f"- Must end with / right before: {ends}")
    if sec.get("target_lines"):
        bounds.append(f"- Target length: ~{sec['target_lines']} lines (stay concise and complete)")
    sys_msg = (
        "You are a precision code and document section generator. "
        "Output ONLY the exact raw text for the assigned section of the target file. "
        "Do NOT wrap output in markdown code fences, do NOT add preamble or closing notes, "
        "and do NOT repeat content belonging to other sections."
    )
    if force_direct:
        sys_msg += " Emit the section content immediately with minimal internal reasoning."
    user_parts = [
        f"Target file: {path} (section {idx + 1} of {total})",
        f"Shared contract (names, imports, styles, IDs, data, facts — follow EXACTLY):\n{contract.strip()}" if contract.strip() else "",
        "Full file outline:\n" + "\n".join(outline),
        f"Assigned section ({idx + 1}/{total}): {str(sec.get('title') or '').strip()}",
        str(sec.get("instructions") or "").strip(),
        "\n".join(bounds),
    ]
    user_text = "\n\n".join(p for p in user_parts if p)
    if continuation_tail is not None:
        return [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": continuation_tail},
            {"role": "user", "content": (
                "Your previous output for THIS section stopped before finishing. "
                "Continue EXACTLY from the very next character after the assistant text above "
                "to complete ONLY this section. Do NOT repeat lines already written, "
                "do NOT start the next section, and do NOT wrap in code fences."
            )},
        ]
    return [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": user_text},
    ]


def _invoke_chunk_llm(
    llm: Any,
    messages: List[Dict[str, Any]],
    *,
    reasoning: Optional[str] = None,
    check_cancel: Optional[Any] = None,
) -> Tuple[str, Optional[str]]:
    import inspect

    kwargs: Dict[str, Any] = {}
    if reasoning:
        kwargs["reasoning"] = reasoning
    stream_fn = getattr(llm, "chat_stream", None)
    use_stream = callable(stream_fn) and bool(getattr(llm, "supports_streaming", False))
    if use_stream:
        try:
            params = inspect.signature(stream_fn).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_var = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        call_kw = {k: v for k, v in kwargs.items() if accepts_var or k in params}
        if check_cancel is not None and (accepts_var or "check_cancel" in params):
            call_kw["check_cancel"] = check_cancel
        chunks: List[str] = []
        reply = stream_fn(messages, None, on_token=chunks.append, **call_kw)
        raw = str((getattr(reply, "message", None) or {}).get("content") or "") or "".join(chunks)
        return raw, getattr(reply, "finish_reason", None)
    chat_fn = getattr(llm, "chat")
    try:
        params = inspect.signature(chat_fn).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_var = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    call_kw = {k: v for k, v in kwargs.items() if accepts_var or k in params}
    reply = chat_fn(messages, None, **call_kw)
    if isinstance(reply, str):
        return reply, None
    if isinstance(reply, dict):
        msg = reply.get("message") if isinstance(reply.get("message"), dict) else {}
        return str(reply.get("content") or msg.get("content") or ""), reply.get("finish_reason")
    msg = getattr(reply, "message", None)
    if isinstance(msg, dict):
        raw = str(msg.get("content") or "")
    else:
        raw = str(getattr(reply, "content", "") or "")
    return raw, getattr(reply, "finish_reason", None)


class EditFileTool(BaseTool):
    name = "edit_file"
    description = "Modify EXISTING files with intelligent reasoning and logical explanations. Supports exact text match or line-based replacement with enhanced context awareness."
    args_schema = EditFileParams

    def _analyze_code_context(self, content: str, file_path: str) -> dict:
        """Analyze code context to understand file structure and syntax."""
        context = {
            'file_type': 'text',
            'language': None,
            'has_imports': False,
            'has_functions': False,
            'has_classes': False,
            'indentation_level': 0,
            'complexity_hints': []
        }
        
        # Determine file type and language
        ext = os.path.splitext(file_path)[1].lower()
        language_map = {
            '.py': 'python',
            '.js': 'javascript', 
            '.ts': 'typescript',
            '.java': 'java',
            '.cpp': 'cpp',
            '.c': 'c',
            '.cs': 'csharp',
            '.go': 'go',
            '.rs': 'rust',
            '.php': 'php',
            '.rb': 'ruby',
            '.sh': 'bash',
            '.html': 'html',
            '.css': 'css',
            '.json': 'json',
            '.yaml': 'yaml',
            '.yml': 'yaml',
            '.md': 'markdown'
        }
        
        context['language'] = language_map.get(ext, 'text')
        if context['language'] != 'text':
            context['file_type'] = 'code'
        
        # Analyze content for patterns
        lines = content.splitlines()
        
        # Check for imports/dependencies
        import_patterns = {
            'python': ['import ', 'from ', 'import '],
            'javascript': ['import ', 'require(', 'from '],
            'java': ['import ', 'package '],
            'go': ['import ', 'package ']
        }
        
        if context['language'] in import_patterns:
            for line in lines[:20]:  # Check first 20 lines
                for pattern in import_patterns[context['language']]:
                    if pattern in line and not line.strip().startswith('#'):
                        context['has_imports'] = True
                        break
                if context['has_imports']:
                    break
        
        # Check for functions/classes
        function_patterns = {
            'python': ['def ', 'class ', 'async def '],
            'javascript': ['function ', 'const ', 'let ', 'class ', '=>'],
            'java': ['public ', 'private ', 'class ', 'interface '],
            'cpp': ['void ', 'int ', 'class ', 'struct ', 'auto ']
        }
        
        if context['language'] in function_patterns:
            for line in lines:
                stripped = line.strip()
                if not stripped or stripped.startswith('#'):
                    continue
                for pattern in function_patterns[context['language']]:
                    if pattern in stripped:
                        if pattern in ['def ', 'function ', 'void ', 'int ']:
                            context['has_functions'] = True
                        elif pattern in ['class ', 'interface ']:
                            context['has_classes'] = True
                        break
                if context['has_functions'] or context['has_classes']:
                    break
        
        # Analyze indentation
        indented_lines = [line for line in lines if line.startswith('    ') or line.startswith('\t')]
        if indented_lines:
            context['indentation_level'] = 4 if '    ' in indented_lines[0] else 1
        
        return context

    def _generate_change_explanation(self, old_content: str, new_content: str, context: dict, 
                                   operation: str, details: dict) -> str:
        """Generate a logical explanation of what changed and why."""
        explanations = []
        
        if operation == "line_replacement":
            start_line = details.get('start_line')
            end_line = details.get('end_line')
            explanations.append(f"**Logical Change**: Replaced lines {start_line}-{end_line}")
            
            # Analyze what type of content was replaced
            old_lines = old_content.splitlines()
            if start_line and end_line:
                old_section = '\n'.join(old_lines[start_line-1:end_line])
                new_lines_count = len(new_content.splitlines())
                old_lines_count = end_line - start_line + 1
                
                if new_lines_count > old_lines_count:
                    explanations.append(f"**Impact**: Expanded section by {new_lines_count - old_lines_count} lines")
                elif new_lines_count < old_lines_count:
                    explanations.append(f"**Impact**: Compressed section by {old_lines_count - new_lines_count} lines")
                else:
                    explanations.append("**Impact**: Replaced content with same number of lines")
                    
        elif operation == "text_replacement":
            old_text = details.get('old_text', '')
            new_text = details.get('new_text', '')
            count = details.get('count', 1)
            
            explanations.append(f"**Logical Change**: Replaced '{old_text[:50]}...' with '{new_text[:50]}...'")
            
            if count > 1:
                explanations.append(f"**Scope**: Applied change to {count} occurrences")
            
            # Analyze content changes
            if context['file_type'] == 'code':
                if 'def ' in old_text and 'def ' in new_text:
                    explanations.append("**Code Pattern**: Function definition modified")
                elif 'class ' in old_text and 'class ' in new_text:
                    explanations.append("**Code Pattern**: Class definition modified")
                elif 'import ' in old_text and 'import ' in new_text:
                    explanations.append("**Code Pattern**: Import statement updated")
                elif context['has_functions'] and context['has_classes']:
                    explanations.append("**Code Context**: File contains functions and classes")
        
        # Add logical reasoning based on context
        if context['file_type'] == 'code':
            if context['has_imports'] and 'import' in str(details):
                explanations.append("**Reasoning**: Import changes may affect dependencies and module availability")
            
            if context['has_functions']:
                explanations.append("**Code Structure**: Function modifications maintain code structure integrity")
            
            if context['has_classes']:
                explanations.append("**Code Structure**: Class modifications preserve object-oriented design patterns")
                
        return '\n'.join(explanations)

    def _validate_change_logic(self, old_content: str, new_content: str, context: dict, 
                              operation: str, details: dict) -> tuple[bool, str]:
        """Validate that the change makes logical sense."""
        warnings = []
        
        if context['file_type'] == 'code':
            # Check for syntax preservation
            old_lines = old_content.splitlines()
            new_lines = new_content.splitlines()
            
            # Basic Python syntax validation
            if context['language'] == 'python':
                # Check for balanced parentheses, brackets, braces
                for line in new_lines:
                    parens = line.count('(') - line.count(')')
                    brackets = line.count('[') - line.count(']')
                    braces = line.count('{') - line.count('}')
                    
                    if parens != 0 or brackets != 0 or braces != 0:
                        # Only warn if this looks like a complete statement
                        stripped = line.strip()
                        if stripped and not stripped.endswith(('\\', ',', '(', '[', '{')):
                            warnings.append(f"Potential unbalanced brackets in line: {line.strip()[:50]}")
                
                # Check for consistent indentation
                if context['indentation_level'] > 0:
                    for i, line in enumerate(new_lines, 1):
                        if line.strip() and line.startswith('    ') and len(line) % context['indentation_level'] != 0:
                            if not line.startswith('    ' * (len(line) // context['indentation_level'])):
                                warnings.append(f"Inconsistent indentation at line {i}")
            
            # Check for critical pattern preservation
            if 'def ' in old_content and 'def ' not in new_content:
                warnings.append("Warning: Function definitions may have been removed")
            
            if 'class ' in old_content and 'class ' not in new_content:
                warnings.append("Warning: Class definitions may have been removed")
                
            # Check import integrity
            if context['has_imports']:
                old_imports = [line for line in old_lines if any(pattern in line for pattern in ['import ', 'from '])]
                new_imports = [line for line in new_lines if any(pattern in line for pattern in ['import ', 'from '])]
                
                if len(new_imports) < len(old_imports):
                    warnings.append("Warning: Some import statements may have been removed")
        
        # Check for logical content preservation
        if len(new_content) < len(old_content) * 0.1:
            warnings.append("Warning: Content reduced significantly (>90% reduction)")
        
        return len(warnings) == 0, '\n'.join(warnings) if warnings else "Change validated successfully"

    @staticmethod
    def _find_relaxed(lines: List[str], old_lines: List[str]) -> List[int]:
        """Start indexes where old_lines match, ignoring trailing whitespace."""
        target = [x.rstrip() for x in old_lines]
        n = len(target)
        return [i for i in range(len(lines) - n + 1) if [x.rstrip() for x in lines[i:i + n]] == target]

    def run(self, file_path: str, new_text: str, old_text: Optional[str] = None,
            replace_all: bool = False, start_line: Optional[int] = None, end_line: Optional[int] = None) -> ToolResult:

        if not validate_read_before_edit(file_path):
            return ToolResult(success=False, error=get_read_before_edit_error(file_path))

        is_valid, err = validate_path(file_path)
        if not is_valid:
            return ToolResult(success=False, error=err)

        try:
            abs_path = os.path.realpath(file_path)
            if not os.path.exists(abs_path):
                return ToolResult(success=False, error="File not found.")
            if os.path.isdir(abs_path):
                return ToolResult(success=False, error=f"'{file_path}' is a directory.")

            # Decode safely with CRLF/BOM preservation (refuses binary / invalid UTF-8)
            original_content, newline, bom = decode_text_file(abs_path)

            context = self._analyze_code_context(original_content, file_path)
            lines = original_content.splitlines(keepends=True)

            operation = None
            details: Dict[str, Any] = {}
            edit_span: Optional[List[int]] = None

            # MODE 1: Line-based replacement
            if start_line is not None and end_line is not None:
                operation = "line_replacement"
                if start_line < 1 or end_line < start_line:
                    return ToolResult(success=False, error=f"Invalid line range: {start_line}-{end_line}")

                start_idx = start_line - 1
                if start_idx >= len(lines):
                    return ToolResult(success=False, error=f"Start line {start_line} out of bounds (file has {len(lines)} lines)")

                details['start_line'] = start_line
                details['end_line'] = end_line
                norm_new = new_text.replace("\r\n", "\n")

                pre_content = "".join(lines[:start_idx])
                post_content = "" if end_line >= len(lines) else "".join(lines[end_line:])
                updated_content = pre_content + norm_new + post_content
                old_span_count = min(end_line, len(lines)) - start_idx
                new_span_count = norm_new.count("\n") + (0 if (norm_new.endswith("\n") or not norm_new) else 1)
                edit_span = [start_line, min(end_line, len(lines)), new_span_count - old_span_count]

            # MODE 2: Text-based replacement (with line-prefix stripping, relaxed WS, difflib hint)
            elif old_text is not None:
                operation = "text_replacement"
                old = old_text.replace("\r\n", "\n")
                new = new_text.replace("\r\n", "\n")
                details['old_text'] = old
                details['new_text'] = new

                if not old:
                    return ToolResult(success=False, error="old_text is empty.")

                spans: List[Tuple[int, int]] = []
                idx = original_content.find(old)
                while idx != -1:
                    spans.append((idx, idx + len(old)))
                    idx = original_content.find(old, idx + max(1, len(old)))

                # Model copied line-number prefixes like "12| code" — strip prefixes
                # before retrying exact OR trailing-whitespace-relaxed matching.
                if not spans and re.match(r"^\s*\d+\|", old):
                    stripped = "\n".join(re.sub(r"^\s*\d+\|\s?", "", ln) for ln in old.split("\n"))
                    if stripped:
                        old_cand = stripped
                        new_cand = (
                            "\n".join(re.sub(r"^\s*\d+\|\s?", "", ln) for ln in new.split("\n"))
                            if re.match(r"^\s*\d+\|", new) else new
                        )
                        idx = original_content.find(old_cand)
                        if idx != -1:
                            old, new = old_cand, new_cand
                            while idx != -1:
                                spans.append((idx, idx + len(old)))
                                idx = original_content.find(old, idx + max(1, len(old)))
                        else:
                            plain_lines = original_content.split("\n")
                            cand_lines = old_cand.split("\n")
                            starts = self._find_relaxed(plain_lines, cand_lines)
                            if starts:
                                old, new = old_cand, new_cand
                                offsets = [0]
                                for ln in plain_lines:
                                    offsets.append(offsets[-1] + len(ln) + 1)
                                n = len(cand_lines)
                                spans = [(offsets[i], offsets[i + n - 1] + len(plain_lines[i + n - 1])) for i in starts]

                # Trailing-whitespace tolerant line match
                if not spans:
                    plain_lines = original_content.split("\n")
                    old_lines = old.split("\n")
                    starts = self._find_relaxed(plain_lines, old_lines)
                    if starts:
                        offsets = [0]
                        for ln in plain_lines:
                            offsets.append(offsets[-1] + len(ln) + 1)
                        n = len(old_lines)
                        spans = [(offsets[i], offsets[i + n - 1] + len(plain_lines[i + n - 1])) for i in starts]

                if not spans:
                    first = old.split("\n")[0].strip()
                    stripped_lines = [ln.strip() for ln in original_content.split("\n")]
                    close = difflib.get_close_matches(first, stripped_lines, n=1, cutoff=0.6) if first else []
                    hint = (
                        f" Closest line is {stripped_lines.index(close[0]) + 1}: {clip(close[0], 120)!r}."
                        if close else ""
                    )
                    return ToolResult(
                        success=False,
                        error="old_text was not found in file." + hint + " Re-read relevant lines with read_file and copy exact text.",
                    )

                if len(spans) > 1 and not replace_all:
                    where = ", ".join(str(original_content.count("\n", 0, s) + 1) for s, _ in spans[:8])
                    return ToolResult(
                        success=False,
                        error=f"old_text matches {len(spans)} places (lines {where}). Add surrounding lines to make it unique, or set replace_all=true.",
                    )

                chosen = spans if replace_all else spans[:1]
                pieces: List[str] = []
                cursor = 0
                for start, end in chosen:
                    pieces.append(original_content[cursor:start])
                    pieces.append(new)
                    cursor = end
                pieces.append(original_content[cursor:])
                updated_content = "".join(pieces)
                details['count'] = len(chosen)

                if len(chosen) == 1:
                    first_line = original_content.count("\n", 0, chosen[0][0]) + 1
                    last_replaced_line = original_content.count("\n", 0, chosen[0][1]) + 1
                    old_span_lines = original_content[chosen[0][0]:chosen[0][1]].count("\n") + 1
                    new_span_lines = new.count("\n") + 1
                    edit_span = [first_line, last_replaced_line, new_span_lines - old_span_lines]
            else:
                return ToolResult(success=False, error="old_text is required if start_line/end_line are not provided.")

            unchanged = updated_content == original_content
            is_valid_change, validation_message = self._validate_change_logic(
                original_content, updated_content, context, operation, details
            )

            # Atomic write preserving original newline style & UTF-8 BOM
            if not unchanged:
                atomic_write_bytes(abs_path, encode_text_file(updated_content, newline, bom))
            version = file_version(abs_path) or ""
            new_lines_all = updated_content.split("\n")
            total_lines = len(new_lines_all) - (1 if updated_content.endswith("\n") else 0)
            read_range = None
            if edit_span is not None:
                read_range = [edit_span[0], min(max(edit_span[0], total_lines), edit_span[0] + max(0, (edit_span[1] - edit_span[0]) + edit_span[2]))]
            _note_tracker_write(abs_path, version, total_lines, created=False, edit=True, read_range=read_range)

            explanation = self._generate_change_explanation(
                original_content, updated_content, context, operation, details
            )
            lines_changed = len(updated_content.splitlines()) - len(original_content.splitlines())
            response_parts = [
                f"Successfully edited file: {file_path} (version {version}, {total_lines} lines)",
                explanation,
                f"Lines changed: {lines_changed:+d}",
                f"Validation: {validation_message}",
            ]
            if not is_valid_change:
                response_parts.append("Review the warnings above and verify the modified file.")

            file_state_cache.invalidate(abs_path)

            meta: Dict[str, Any] = {
                "path": path_key(abs_path),
                "display": file_path,
                "version": version,
                "unchanged": unchanged,
            }
            if edit_span is not None:
                meta["edit_span"] = edit_span
            return ToolResult(success=True, content="\n".join(response_parts), meta=meta)

        except TextFileError as e:
            return ToolResult(success=False, error=str(e))
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to edit file: {e}")

class DeleteFileTool(BaseTool):
    name = "delete_file"
    description = "Remove files or directories. Use with caution."
    args_schema = DeleteFileParams

    def is_destructive(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def run(self, file_path: str, recursive: bool = False) -> ToolResult:
        try:
            is_valid, err = validate_path(file_path)
            if not is_valid:
                return ToolResult(success=False, error=err)

            abs_path = os.path.realpath(file_path)
            if not os.path.exists(abs_path):
                return ToolResult(success=False, error="Path not found.")

            if os.path.isdir(abs_path):
                if recursive:
                    shutil.rmtree(abs_path)
                    file_state_cache.invalidate(abs_path)
                    return ToolResult(success=True, content=f"Recursively deleted directory: {file_path}")
                else:
                    if os.listdir(abs_path):
                        return ToolResult(success=False, error="Directory is not empty. Use recursive=true to delete.")
                    os.rmdir(abs_path)
                    return ToolResult(success=True, content=f"Deleted empty directory: {file_path}")
            else:
                os.remove(abs_path)
                file_state_cache.invalidate(abs_path)
                return ToolResult(success=True, content=f"Deleted file: {file_path}")

        except Exception as e:
            return ToolResult(success=False, error=f"Failed to delete: {e}")

class ListFilesTool(BaseTool):
    name = "list_files"
    description = "Browse directory contents and file structure. Supports tree view."
    args_schema = ListFilesParams

    def is_read_only(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def is_concurrency_safe(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def run(self, directory: str = '.', pattern: str = '*', recursive: bool = False, show_hidden: bool = False, tree: bool = False, ignore_patterns: List[str] = None) -> ToolResult:
        try:
            is_valid, err = validate_path(directory)
            if not is_valid:
                return ToolResult(success=False, error=err)

            abs_path = os.path.realpath(directory)
            if not os.path.isdir(abs_path):
                return ToolResult(success=False, error="Directory not found.")

            ignore_list = ignore_patterns if ignore_patterns else ['__pycache__', '.git', 'node_modules', '*.pyc', 'venv', '.env']
            
            def should_ignore(name):
                for pat in ignore_list:
                    if fnmatch.fnmatch(name, pat):
                        return True
                return False

            if tree:
                # Tree view generation
                tree_str = []
                base_depth = abs_path.count(os.sep)
                
                for root, dirs, files in os.walk(abs_path):
                    # Filter in-place
                    dirs[:] = [d for d in dirs if not (d.startswith('.') and not show_hidden) and not should_ignore(d)]
                    files = [f for f in files if not (f.startswith('.') and not show_hidden) and not should_ignore(f)]
                    
                    depth = root.count(os.sep) - base_depth
                    indent = "  " * depth
                    if depth > 0:
                         tree_str.append(f"{indent}📂 {os.path.basename(root)}/")
                    
                    subindent = "  " * (depth + 1)
                    
                    for f in files:
                         if fnmatch.fnmatch(f, pattern):
                            tree_str.append(f"{subindent}📄 {f}")
                
                if not tree_str:
                     return ToolResult(success=True, content=f"No files found in {directory}")
                
                return ToolResult(success=True, content="\n".join(tree_str))

            # Standard List View
            file_list = []
            if recursive:
                dir_file_counts = {}
                for root, dirs, files in os.walk(abs_path):
                    dirs[:] = [d for d in dirs if not (d.startswith('.') and not show_hidden) and not should_ignore(d)]
                    
                    rel_root = os.path.relpath(root, abs_path)
                    if rel_root == '.':
                        rel_root = ''
                    
                    count = 0
                    for file in files:
                        if not show_hidden and file.startswith('.'):
                            continue
                        if should_ignore(file):
                            continue
                        if fnmatch.fnmatch(file, pattern):
                             file_list.append(os.path.join(root, file))
                             count += 1
                    if count > 0:
                        dir_file_counts[rel_root or '.'] = count
                
                if len(file_list) > 200:
                    summary_lines = [f"Recursive listing found {len(file_list)} files across {len(dir_file_counts)} directories:"]
                    for d, c in sorted(dir_file_counts.items())[:30]:
                        summary_lines.append(f"  {d}/ : {c} files")
                    if len(dir_file_counts) > 30:
                        summary_lines.append(f"  ... and {len(dir_file_counts) - 30} more directories")
                    summary_lines.append("")
                    summary_lines.append("TIP: Use non-recursive list_files(directory='.') to see top-level, then drill into specific directories.")
                    return ToolResult(success=True, content="\n".join(summary_lines))
            else:
                for item in os.listdir(abs_path):
                    if not show_hidden and item.startswith('.'):
                        continue
                    if should_ignore(item):
                        continue
                    
                    if fnmatch.fnmatch(item, pattern):
                         file_list.append(os.path.join(abs_path, item))

            return ToolResult(success=True, content=file_list)

        except Exception as e:
            return ToolResult(success=False, error=f"Failed to list files: {e}")

class SearchFilesTool(BaseTool):
    name = "search_files"
    description = "Find text patterns in files across the codebase."
    args_schema = SearchFilesParams

    def is_read_only(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def is_concurrency_safe(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def run(self, pattern: str, file_pattern: str = '*', directory: str = '.', case_sensitive: bool = False,
            pattern_type: str = 'substring', file_types: Optional[Union[str, List[str]]] = None,
            exclude_dirs: Optional[Union[str, List[str]]] = None, exclude_files: Optional[Union[str, List[str]]] = None,
            max_results: int = 100, context_lines: int = 0, group_by_file: bool = False) -> ToolResult:
        try:
            from pathlib import Path
            import re, fnmatch, os

            is_valid, err = validate_path(directory)
            if not is_valid:
                return ToolResult(success=False, error=err)

            base_dir = Path(directory).resolve()
            if not base_dir.is_dir():
                return ToolResult(success=False, error="Directory not found.")

            # Normalizers
            def _norm(v):
                if v is None:
                    return []
                if isinstance(v, str):
                    return [x.strip() for x in v.split(',')]
                return list(v)

            excludes = set(_norm(exclude_dirs) + ['.git','__pycache__','node_modules','venv','.env','.idea','.vscode'])
            file_excludes = set(_norm(exclude_files))
            ftypes = set(v.lower().lstrip('.') for v in _norm(file_types)) if file_types else None

            if pattern_type == 'regex':
                try:
                    regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
                except re.error as e:
                    return ToolResult(success=False, error=f"Invalid regex: {e}")
            else:
                regex = None

            pat_cmp = pattern.lower() if not case_sensitive else pattern
            results, grouped = [], {} if group_by_file else None
            found = 0

            for root, dirs, files in os.walk(base_dir, topdown=True):
                dirs[:] = [d for d in dirs if d not in excludes]
                for f in files:
                    if found >= max_results:
                        break
                    if file_excludes and any(fnmatch.fnmatch(f, p) for p in file_excludes):
                        continue
                    if ftypes:
                        ext = f.rsplit(".", 1)[1].lower() if "." in f else ""
                        if ext not in ftypes:
                            continue
                    if file_pattern != '*' and not fnmatch.fnmatch(f, file_pattern):
                        continue

                    fp = os.path.join(root, f)
                    if os.path.islink(fp):
                        continue
                    try:
                        stat = os.stat(fp)
                        if stat.st_size > 10*1024*1024:
                            continue
                        with open(fp, 'r', encoding='utf-8', errors='ignore') as fh:
                            if context_lines:
                                lines = fh.readlines()
                                iter_lines = enumerate(lines, start=1)
                                use_buf = True
                            else:
                                iter_lines = enumerate(fh, start=1)
                                use_buf = False
                            for ln_num, line in iter_lines:
                                txt = line.rstrip('\n')
                                matched = False
                                if pattern_type == 'substring':
                                    matched = (pattern in txt) if case_sensitive else (pat_cmp in txt.lower())
                                elif pattern_type == 'regex':
                                    matched = bool(regex.search(txt))
                                elif pattern_type == 'exact':
                                    matched = (txt.strip() == pattern) if case_sensitive else (txt.strip().lower() == pat_cmp)
                                if matched:
                                    ctx = []
                                    if context_lines and use_buf:
                                        start = max(0, ln_num-context_lines-1)
                                        end = min(len(lines), ln_num+context_lines)
                                        ctx = [l.strip() for l in lines[start:end]]
                                    else:
                                        ctx = [txt.strip()]
                                    rec = {'file': fp, 'line_number': ln_num, 'line': txt[:200], 'context': ctx}
                                    if group_by_file:
                                        grouped.setdefault(fp, []).append(rec)
                                    else:
                                        results.append(rec)
                                    found += 1
                                    if found >= max_results:
                                        break
                    except Exception:
                        continue
                if found >= max_results:
                    break
            return ToolResult(success=True, content=grouped if group_by_file else results)
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to search files: {e}")

class SearchTextTool(BaseTool):
    name = "search_text"
    description = "Search for a keyword or regex pattern inside file contents in a directory."
    args_schema = SearchTextParams

    def is_read_only(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def is_concurrency_safe(self, args: Optional[Dict[str, Any]] = None) -> bool:
        return True

    def run(self, keyword: str, directory: str = '.', file_pattern: Optional[str] = None) -> ToolResult:
        is_valid, err = validate_path(directory)
        if not is_valid:
            return ToolResult(success=False, error=err)

        search_tool = SearchFilesTool()
        return search_tool.run(pattern=keyword, directory=directory, file_pattern=file_pattern or '*')
