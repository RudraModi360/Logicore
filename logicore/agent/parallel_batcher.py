"""Parallel read-only tool-call batcher for Logicore's async orchestrator.

Directly adapted from ``context_agent/agent.py``'s ``_partition_call_batches`` and
``_execute_calls`` logic, running contiguous distinct parallel-safe calls via
``asyncio.gather`` (bounded by ``parallel_read_workers``) while preserving:

- Approval-prompt serialization (any call requiring uncached approval runs sequentially
  so interactive prompts never overlap and ``ALLOW_SESSION`` propagates immediately).
- Key-collision splitting (two identical-key calls in one message never race past
  the semantic loop guard).
- Per-call ``ToolContext`` / ``cap`` isolation and exception isolation.
- Deterministic original-order result finalization.
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import asyncio
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from logicore.agent.semantic_loop_guard import loop_key
from logicore.agent.shell_classifier import BASH_TOOLS, bash_command, is_read_only_bash

# Stateless read-only tools safe to execute concurrently when no uncached approval is needed.
# (P4 will also set BaseTool.is_concurrency_safe() = True on all read-only tools.)
PARALLEL_SAFE_READ_ONLY_TOOLS = frozenset({
    "read_file",
    "search_text",
    "search_files",
    "list_files",
    "view_image",
    "web_search",
    "url_fetch",
    "fetch_url",
    "image_search",
    "read_document",
    "media_search",
    "list_processes",
    "get_process_info",
    "get_process_output",
    "tail_process_output",
    "datetime",
    "search_history",
    "read_history",
})


def compute_tool_caps(
    num_calls: int,
    *,
    prompt_limit: int = 128000,
    max_tool_chars: int = 24000,
    max_unit_ratio: float = 0.18,
) -> Tuple[int, int]:
    """Compute ``(cap, read_cap)`` character budgets for a batch of tool calls."""
    n = max(1, int(num_calls or 1))
    unit_chars = int(prompt_limit * max_unit_ratio * 3.2)
    cap = max(800, min(int(max_tool_chars), unit_chars // n))
    read_cap = min(
        int(max_tool_chars),
        max(cap, max(2400, int(prompt_limit * 0.4 * 3.2) // n)),
    )
    return cap, read_cap


def is_parallel_safe(
    name: str,
    args: Any,
    *,
    tool_lookup: Optional[Callable[[str], Any]] = None,
    needs_approval: bool = False,
) -> bool:
    """Whether ``(name, args)`` performs independent read-only work safe to batch."""
    if needs_approval:
        return False
    safe_args = args if isinstance(args, dict) else {}
    if callable(tool_lookup):
        try:
            tool = tool_lookup(name)
            if tool is not None and hasattr(tool, "is_concurrency_safe"):
                # Honor explicit False instead of falling through to allow-list.
                return bool(tool.is_concurrency_safe(safe_args))
        except Exception:
            logger.debug("Ignored exception in logicore/agent/parallel_batcher.py:%d", 83, exc_info=True)
    if name in PARALLEL_SAFE_READ_ONLY_TOOLS:
        return True
    if name in BASH_TOOLS:
        return is_read_only_bash(bash_command(name, safe_args))
    return False


def _call_name_args(call: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    fn = (call or {}).get("function") or {}
    if isinstance(fn, dict) and fn.get("name"):
        args = fn.get("arguments")
        return str(fn["name"]), args if isinstance(args, dict) else {}
    name = str((call or {}).get("name") or (call or {}).get("tool_name") or (call or {}).get("tool") or "")
    args = (call or {}).get("arguments")
    if args is None:
        args = (call or {}).get("args", {})
    return name, args if isinstance(args, dict) else {}


def partition_call_batches(
    calls: List[Dict[str, Any]],
    *,
    tool_lookup: Optional[Callable[[str], Any]] = None,
    approval_checker: Optional[Callable[[str, Dict[str, Any]], bool]] = None,
) -> List[Tuple[bool, List[Dict[str, Any]]]]:
    """Group contiguous distinct parallel-safe calls into ``(is_parallel, batch)`` tuples."""
    batches: List[Tuple[bool, List[Dict[str, Any]]]] = []
    current_parallel: List[Dict[str, Any]] = []
    current_keys: set[str] = set()

    for call in calls or []:
        name, args = _call_name_args(call)
        needs_approval = False
        if callable(approval_checker):
            try:
                needs_approval = bool(approval_checker(name, args))
            except Exception:
                needs_approval = True
        if name and is_parallel_safe(
            name, args, tool_lookup=tool_lookup, needs_approval=needs_approval
        ):
            key = loop_key(name, args)
            if key in current_keys:
                batches.append((True, current_parallel))
                current_parallel = []
                current_keys = set()
            current_parallel.append(call)
            current_keys.add(key)
        else:
            if current_parallel:
                batches.append((True, current_parallel))
                current_parallel = []
                current_keys = set()
            batches.append((False, [call]))

    if current_parallel:
        batches.append((True, current_parallel))
    return batches


async def execute_batch_parallel(
    items: List[Any],
    run_one: Callable[[Any], Awaitable[Dict[str, Any]]],
    *,
    max_workers: int = 4,
    is_runnable: Optional[Callable[[Any], bool]] = None,
) -> Dict[int, Dict[str, Any]]:
    """Execute runnable items concurrently with bounded concurrency and exception isolation.

    Returns a mapping ``{index: result_dict}`` preserving the caller's original order.
    """
    to_run = [
        (idx, item)
        for idx, item in enumerate(items)
        if (is_runnable(item) if callable(is_runnable) else True)
    ]
    results_by_idx: Dict[int, Dict[str, Any]] = {}
    if not to_run:
        return results_by_idx

    workers = max(1, int(max_workers or 1))
    if len(to_run) == 1 or workers == 1:
        for idx, item in to_run:
            try:
                results_by_idx[idx] = await run_one(item)
            except Exception as exc:
                results_by_idx[idx] = {
                    "success": False,
                    "error": f"Error: parallel tool execution failed: {type(exc).__name__}: {exc}",
                }
        return results_by_idx

    sem = asyncio.Semaphore(min(len(to_run), workers))

    async def _guarded(idx: int, item: Any) -> Tuple[int, Dict[str, Any]]:
        async with sem:
            try:
                res = await run_one(item)
                return idx, res
            except Exception as exc:  # one failing worker must not abort the batch
                return idx, {
                    "success": False,
                    "error": f"Error: parallel tool execution failed: {type(exc).__name__}: {exc}",
                }

    gathered = await asyncio.gather(*(_guarded(idx, item) for idx, item in to_run))
    for idx, res in gathered:
        results_by_idx[idx] = res
    return results_by_idx


__all__ = [
    "PARALLEL_SAFE_READ_ONLY_TOOLS",
    "compute_tool_caps",
    "is_parallel_safe",
    "partition_call_batches",
    "execute_batch_parallel",
]
