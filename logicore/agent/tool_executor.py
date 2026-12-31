"""
ToolExecutor: Handles all tool execution logic extracted from Agent.

Consolidates tool dispatch (custom, skill, MCP, internal) into a single
execution path, replacing the dual execution pattern.
"""

import sys
import os
import re
import time
import json
import asyncio
import contextvars
import inspect
import threading
from enum import Enum
from typing import Dict, Any, Callable, List, Optional, Tuple
import logging

from logicore.tools.registry import execute_tool, SAFE_TOOLS, DANGEROUS_TOOLS, APPROVAL_REQUIRED_TOOLS
from logicore.tools.dedup import result_cache, semantic_analyzer, hash_tool_call
from logicore.utils.colors import (
    colored, success, error, warning, info, bold, label, 
    tool_call, tool_result, step, section, banner, header, DIM, RESET,
    BLUE, GREEN, RED, YELLOW
)

logger = logging.getLogger(__name__)


class ApprovalDecision(Enum):
    """
    Return value contract for an ``on_tool_approval`` callback.

    Callbacks may return:
    - ``ApprovalDecision.DENY``          -> block this call
    - ``ApprovalDecision.ALLOW_ONCE``   -> allow this call only (re-prompt next time)
    - ``ApprovalDecision.ALLOW_SESSION`` -> allow and cache for the rest of the session

    For backward compatibility a callback may also return a plain ``bool``
    (``True`` == ALLOW_ONCE, ``False`` == DENY) or a ``dict`` of mutated args
    (interpreted as ALLOW_ONCE with the returned args substituted).
    """

    DENY = "deny"
    ALLOW_ONCE = "allow_once"
    ALLOW_SESSION = "allow_session"


# Tools that share a single trust boundary: they all send data to a
# third-party API (network egress). Approving one of them for a session
# implies consent for the others, so they are gated by a single
# per-session decision rather than a per-call prompt.
_NETWORK_EGRESS_TOOLS = {
    "web_search",
    "image_search",
    "url_fetch",
}

# Tools that must NEVER be session-cached as approved. These are
# destructive/mutating and must re-prompt on every invocation regardless
# of any earlier decision in the session.
_NON_CACHABLE_TOOLS = {
    "delete_file",
    "bash",
    "git_command"
}

# Read-only or filesystem tools whose outputs are bound to per-session storage,
# live frames, or mutable disk state (eviction/mtime) and must not be reused from
# the cross-session, mtime-blind global result cache.
_SESSION_SCOPED_TOOLS = {
    "view_image",
    "read_file",
    "write_file",
    "write_file_chunked",
    "edit_file",
    "list_files",
    "search_files",
    "search_text",
}


_CRITICAL_RISK_RE = re.compile(
    r"(?:^|[_\-\s])("
    r"delete|remove|destroy|drop|wipe|truncate|purge|erase|rm|unlink|"
    r"kill|terminate|shutdown|reboot|format|reset|overwrite|"
    r"exec|execute|shell|bash|powershell|cmd|eval|run_command|system|subprocess|"
    r"sudo|chmod|chown|sql|migrate|deploy|publish|release|"
    r"pay|charge|refund|transfer|withdraw|billing|purchase|buy"
    r")(?:$|[_\-\s])",
    re.I,
)

_APPROVAL_RISK_RE = re.compile(
    r"(?:^|[_\-\s])("
    r"write|create|edit|update|patch|modify|append|save|put|post|insert|upsert|"
    r"send|email|mail|sms|message|notify|tweet|slack|webhook|"
    r"upload|install|uninstall|move|rename|copy|archive|extract|"
    r"book|order|submit|approve|grant|revoke|invite|share|"
    r"fetch|http|curl|request|scrape|crawl|download|clone|push|commit|merge"
    r")(?:$|[_\-\s])",
    re.I,
)

_READ_ONLY_RISK_RE = re.compile(
    r"(?:^|[_\-\s])("
    r"get|list|read|search|find|lookup|query|check|view|show|describe|inspect|"
    r"count|sum|calc|calculate|compute|parse|format|validate|verify|status|"
    r"info|ping|echo|health|version|time|date|weather|diff|stat|exists|preview"
    r")(?:$|[_\-\s])",
    re.I,
)

_DEFAULT_TOOL_TIMEOUT = float(os.environ.get("LOGICORE_TOOL_TIMEOUT", "30") or 30)
_MAX_TOOL_TIMEOUT = float(os.environ.get("LOGICORE_TOOL_TIMEOUT_MAX", "300") or 300)


def classify_tool_risk(
    name: str,
    args: Optional[Dict[str, Any]] = None,
    *,
    tool_obj: Any = None,
    description: str = "",
    schema: Any = None,
    explicit_requires_approval: Optional[bool] = None,
    explicit_is_read_only: Optional[bool] = None,
    explicit_is_destructive: Optional[bool] = None,
) -> Tuple[str, str]:
    """Classify a tool call into ``('safe' | 'approval' | 'critical', reason)``.

    Resolution order:
    1. Explicit caller/tool metadata (`explicit_*` or `BaseTool.is_destructive()` /
       `is_read_only()`).
    2. Built-in sets (`SAFE_TOOLS`, `DANGEROUS_TOOLS`, `APPROVAL_REQUIRED_TOOLS`).
    3. Heuristic classification over name, description, and schema/args for
       unannotated user-defined, skill, and MCP tools. Ambiguous tools fail
       closed to ``'approval'``.
    """
    if explicit_is_destructive is True:
        return "critical", "tool declared destructive"
    if explicit_requires_approval is False:
        return "safe", "tool declared no approval required"
    if explicit_requires_approval is True:
        return "approval", "tool declared approval required"
    if explicit_is_read_only is True:
        return "safe", "tool declared read-only"

    if tool_obj is not None:
        try:
            if hasattr(tool_obj, "is_destructive") and tool_obj.is_destructive(args):
                return "critical", "BaseTool.is_destructive() returned True"
        except Exception:
            logger.debug("Ignored exception in logicore/agent/tool_executor.py:%d", 155, exc_info=True)

    # Built-in dangerous / approval-gated lists MUST take precedence over
    # heuristic BaseTool.is_read_only() so bash and network_egress tools
    # (web_search, url_fetch, image_search) can never bypass approval gates.
    if name in DANGEROUS_TOOLS:
        return "critical", "built-in DANGEROUS_TOOLS"
    if name in APPROVAL_REQUIRED_TOOLS:
        return "approval", "built-in APPROVAL_REQUIRED_TOOLS"

    if tool_obj is not None:
        try:
            if hasattr(tool_obj, "is_read_only") and tool_obj.is_read_only(args):
                return "safe", "BaseTool.is_read_only() returned True"
        except Exception:
            logger.debug("Ignored exception in logicore/agent/tool_executor.py:%d", 170, exc_info=True)

    if name in SAFE_TOOLS:
        return "safe", "built-in SAFE_TOOLS"

    # Build text corpus from tool name + description + schema summary
    parts = [name.replace(".", " ").replace(":", " ").replace("/", " ")]
    if description:
        parts.append(str(description))
    elif tool_obj is not None and getattr(tool_obj, "description", None):
        parts.append(str(tool_obj.description))
    if isinstance(schema, dict):
        fn = schema.get("function") if isinstance(schema.get("function"), dict) else schema
        if fn.get("description") and not description:
            parts.append(str(fn["description"]))
    corpus = " ".join(parts)

    # Check tool name first for crisp verb matching, then full description
    if _CRITICAL_RISK_RE.search(parts[0]) or _CRITICAL_RISK_RE.search(corpus):
        return "critical", "heuristic matched destructive/execution verb"
    if _APPROVAL_RISK_RE.search(parts[0]) or _APPROVAL_RISK_RE.search(corpus):
        return "approval", "heuristic matched mutating/external-action verb"
    if _READ_ONLY_RISK_RE.search(parts[0]):
        return "safe", "heuristic matched read-only verb with no mutating signals"

    return "approval", "unannotated tool defaults to approval (fail-closed)"


class ToolExecutor:
    """
    Unified tool execution engine.
    
    Consolidates execution of:
    - Custom tools (user-provided executors)
    - Skill tools (from loaded skills)
    - MCP tools (from connected MCP servers)
    - Internal tools (built-in logicore tools)
    
    Also handles:
    - Tool approval checks
    - Result caching and deduplication
    - Auto-heal for common tool errors
    """
    
    def __init__(
        self,
        debug: bool = False,
        approval_timeout: Optional[float] = None,
        allow_tools: Optional[set] = None,
        default_tool_timeout: Optional[float] = None,
        max_tool_timeout: Optional[float] = None,
        workspace_root: Optional[str] = None,
    ):
        self.debug = debug
        self.workspace_root: Optional[str] = os.path.realpath(workspace_root) if workspace_root else None
        
        # Tool registries
        self.custom_tool_executors: Dict[str, Callable] = {}
        self.custom_tool_metadata: Dict[str, Dict[str, Any]] = {}
        self.skill_tool_executors: Dict[str, Callable] = {}
        self.mcp_managers: List[Any] = []  # MCPClientManager instances

        # Dual-layer execution timeouts (matches context_agent defaults: 30s default, 300s hard cap).
        self.max_tool_timeout: float = float(
            max_tool_timeout if max_tool_timeout is not None else _MAX_TOOL_TIMEOUT
        )
        self.default_tool_timeout: float = min(
            float(default_tool_timeout if default_tool_timeout is not None else _DEFAULT_TOOL_TIMEOUT),
            self.max_tool_timeout,
        )
        
        # Approval settings
        self.auto_approve_all = False
        # Sessions where the user explicitly chose "All" (ALLOW_SESSION), suppressing
        # subsequent permission prompts for the rest of that session.
        self._session_allow_all: set = set()
        # Set of tool names that are pre-approved and skip the approval check
        # entirely.  Useful for delegating authority to child processes: the
        # parent pre-authorises specific tools, the child picks them up and
        # can execute them without prompting.
        if allow_tools is not None:
            self.allow_tools: set = set(allow_tools)
        else:
            # Fall back to env var so child subprocesses inherit the parent's
            # allow-list without explicit wiring.
            _env_allow = os.environ.get("LOGICORE_ALLOW_TOOLS")
            if _env_allow:
                try:
                    self.allow_tools = set(json.loads(_env_allow))
                except (json.JSONDecodeError, TypeError):
                    self.allow_tools = set()
            else:
                self.allow_tools = set()
        # Maximum seconds to wait for an approval decision before returning a
        # structured "needs_approval" result.  ``None`` means wait forever
        # (backward-compatible default for interactive sessions).
        if approval_timeout is None:
            _env_appr = os.environ.get("LOGICORE_APPROVAL_TIMEOUT")
            if _env_appr:
                try:
                    approval_timeout = float(_env_appr)
                except ValueError:
                    approval_timeout = None
        self.approval_timeout: Optional[float] = approval_timeout

        # NOTE: approval_timeout is deliberately NOT written to os.environ
        # (process-global state leaks across Agent instances/sessions).
        # Child subprocesses receive it via a subprocess-scoped env dict
        # built from the active ToolContext at spawn time (see
        # logicore.tools.base.child_process_env), so a bash-spawned Agent
        # still inherits the timeout without mutating global state.

        # Session-scoped approval cache: session_id -> {group_key: decision(bool)}.
        # Lets a single per-session grant (e.g. "allow internet access") cover
        # all subsequent calls in that session without re-prompting.
        self._approval_cache: Dict[str, Dict[str, bool]] = {}

        # Callbacks
        self.callbacks = {
            "on_tool_start": None,
            "on_tool_end": None,
            "on_tool_approval": None,
        }

        # Names of tools deferred by the last budget assembly (for discovery).
        self.last_deferred_tools: List[str] = []
    
    def register_custom_tool(
        self,
        name: str,
        executor: Callable,
        *,
        description: str = "",
        schema: Any = None,
        is_read_only: Optional[bool] = None,
        is_destructive: Optional[bool] = None,
        requires_approval: Optional[bool] = None,
    ):
        """Register a custom tool executor with optional risk metadata."""
        self.custom_tool_executors[name] = executor
        self.custom_tool_metadata[name] = {
            "description": description or getattr(executor, "__doc__", "") or "",
            "schema": schema,
            "is_read_only": is_read_only,
            "is_destructive": is_destructive,
            "requires_approval": requires_approval,
        }
    
    def unregister_custom_tool(self, name: str):
        """Remove a custom tool executor + metadata (plugin detach, e.g. read_memory)."""
        self.custom_tool_executors.pop(name, None)
        self.custom_tool_metadata.pop(name, None)

    def register_skill_tool(self, name: str, executor: Callable):
        """Register a skill tool executor."""
        self.skill_tool_executors[name] = executor
    
    def unregister_skill_tool(self, name: str):
        """Unregister a skill tool executor."""
        self.skill_tool_executors.pop(name, None)
    
    def add_mcp_manager(self, manager):
        """Add an MCP client manager."""
        self.mcp_managers.append(manager)
    
    def set_auto_approve(self, enabled: bool):
        """Enable/disable auto-approval for all tools."""
        self.auto_approve_all = enabled

    def set_allow_tools(self, tools: set):
        """Set tools that are pre-approved and skip the approval check.

        Instance-local only: ``os.environ`` is never mutated (that leaked
        permissions across Agent instances). Child subprocesses receive the
        allow-list via a subprocess-scoped env dict built from the active
        ToolContext at spawn time (see ``logicore.tools.base.child_process_env``),
        so a bash-spawned Agent still inherits the same allow-list.
        """
        self.allow_tools = set(tools) if tools else set()
    
    def set_callbacks(self, **kwargs):
        """Set execution callbacks."""
        self.callbacks.update(kwargs)
    
    @staticmethod
    def _normalize_approval(result, args: Dict[str, Any]) -> tuple:
        """
        Normalize a callback return value into (approved, approve_all, args).

        Fails closed on ambiguous/negative values (e.g. ``"deny"``,
        ``{"approved": False}``, ``None``).
        """
        if isinstance(result, ApprovalDecision):
            if result is ApprovalDecision.DENY:
                return False, False, args
            if result is ApprovalDecision.ALLOW_SESSION:
                return True, True, args
            return True, False, args
        if isinstance(result, bool):
            return result, False, args
        if isinstance(result, str):
            norm = result.strip().lower()
            if norm in ("allow_session", "all", "always"):
                return True, True, args
            if norm in ("y", "yes", "true", "allow", "approve", "approved", "ok", "1"):
                return True, False, args
            return False, False, args
        if isinstance(result, dict):
            if "approved" in result:
                ok = bool(result["approved"])
                new_args = result.get("args", args) if isinstance(result.get("args"), dict) else args
                return ok, bool(ok and result.get("approve_all", False)), new_args
            # Backward-compatible: a plain args override dict means "allow once with these args".
            return True, False, result
        return False, False, args

    @staticmethod
    def _needs_approval_result(
        tool_name: str,
        tool_args: Dict[str, Any],
        reason: str,
        timed_out: bool = False,
    ) -> Dict[str, Any]:
        """Return a structured result when approval cannot be obtained.

        The result is shaped so that the supervising agent (LLM) can reason
        about *why* the tool call did not execute and report back to the user.
        Key fields:

        - ``needs_approval``: always ``True`` — signals that the tool requires
          a human approval that was not granted.
        - ``timed_out``: ``True`` when the approval window expired (vs. an
          immediate deny from a headless guard).
        - ``approval_timeout_seconds``: the configured timeout value (``None``
          means "no timeout was configured, but approval still wasn't received",
          which can happen in headless contexts).
        """
        return {
            "success": False,
            "error": reason,
            "needs_approval": True,
            "timed_out": timed_out,
            "tool_name": tool_name,
            "tool_args": tool_args,
        }

    async def _default_approval_callback(
        self,
        session_id: str,
        tool_name: str,
        args: Dict[str, Any],
        group: Optional[str] = None,
    ) -> ApprovalDecision:
        """
        Default approval callback that prompts user in terminal.

        Used when no on_tool_approval callback is configured. Offers three
        choices:

        - ``y``  allow this single call (re-prompt next time)
        - ``a``  allow and remember for the rest of the session (no re-prompt)
        - ``n``  deny

        When ``group`` is the network-egress group the grant is inherently
        session-scoped, so ``y`` maps to a session grant (it will not ask
        again this session) and only yes/no is offered.
        """
        # Headless guard: in autonomous / non-interactive contexts there is no
        # human to answer the prompt.  Calling input() here would block forever
        # (or raise EOFError on a closed pipe).  Fail-fast with DENY so the
        # supervising agent gets a clear "Denied by user" result instead of
        # hanging indefinitely.
        if not sys.stdin.isatty():
            logger.info(
                f"{warning('[headless]')} Auto-denying approval for '{tool_name}' (no TTY)"
            )
            return ApprovalDecision.DENY

        args_preview = json.dumps(args, default=str)[:200] if args else "{}"

        if group == "network_egress":
            print(f"\n{banner('='*60)}")
            print(f"{warning('INTERNET ACCESS REQUESTED')} (session: {session_id})")
            print(f"{banner('='*60)}")
            print(f"The agent wants to use web tools (e.g. `{tool_name}`) which send")
            print("your query to a third-party API. Allow this for the rest of the")
            print("current session? It will not ask again this session.")
            print(f"Args: {DIM}{args_preview}{RESET}")
            print(f"{banner('='*60)}")
            prompt = "Allow internet access for this session? (yes/no): "
            while True:
                try:
                    response = input(prompt).strip().lower()
                    if response in ('yes', 'y'):
                        return ApprovalDecision.ALLOW_SESSION
                    elif response in ('no', 'n'):
                        return ApprovalDecision.DENY
                    else:
                        print(warning("Please enter 'yes' or 'no'"))
                except (EOFError, KeyboardInterrupt):
                    print(f"\n{error('Approval denied (no input)')}")
                    return ApprovalDecision.DENY

        print(f"\n{banner('='*60)}")
        print(f"{warning('TOOL APPROVAL REQUIRED')}")
        print(f"{banner('='*60)}")
        print(f"Tool: {colored(tool_name, BLUE)}")
        print(f"Args: {DIM}{args_preview}{RESET}")
        print(f"  {colored('[y]', GREEN)} Yes            - allow just this call")
        print(f"  {colored('[a]', YELLOW)} All (session)  - allow all future tool calls this session")
        print(f"  {colored('[n]', RED)} No             - deny")
        print(f"{banner('='*60)}")
        prompt = "Approve? (y/a/n): "

        while True:
            try:
                response = input(prompt).strip().lower()
                if response in ('yes', 'y'):
                    return ApprovalDecision.ALLOW_ONCE
                elif response in ('all', 'a'):
                    return ApprovalDecision.ALLOW_SESSION
                elif response in ('no', 'n'):
                    return ApprovalDecision.DENY
                else:
                    print(warning("Please enter 'y', 'a', or 'n'"))
            except (EOFError, KeyboardInterrupt):
                print(f"\n{error('Approval denied (no input)')}")
                return ApprovalDecision.DENY

    def _approval_group(self, name: str) -> Optional[str]:
        """
        Return the session-cache group for a tool, or None if the tool must
        re-prompt on every call.

        Network-egress tools share one group so a single per-session decision
        covers all of them. Destructive/mutating tools return None and are
        never session-cached.
        """
        if name in _NON_CACHABLE_TOOLS:
            return None
        if name in _NETWORK_EGRESS_TOOLS:
            return "network_egress"
        return None

    def clear_session_approvals(self, session_id: str) -> None:
        """Forget any cached approval decisions (including Allow-All) for a session."""
        self._approval_cache.pop(session_id, None)
        self._session_allow_all.discard(session_id)

    def _lookup_tool_object(self, name: str) -> Any:
        try:
            # Instantiate only the requested tool; building the full
            # global registry just for a risk lookup is wasteful.
            from logicore.tools.registry import get_tool_class
            tool_class = get_tool_class(name)
            if tool_class is not None:
                return tool_class()
        except Exception:
            logger.debug("Ignored exception in logicore/agent/tool_executor.py:%d", 528, exc_info=True)
        return None

    def get_tool_risk(self, name: str, args: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
        """Classify risk level ('safe', 'approval', 'critical') and reason for a tool call."""
        meta = self.custom_tool_metadata.get(name) or {}
        tool_obj = self._lookup_tool_object(name)
        description = meta.get("description") or ""
        schema = meta.get("schema")
        if not description:
            for manager in self.mcp_managers:
                if hasattr(manager, "server_tools_map") and name in manager.server_tools_map:
                    description = str(getattr(manager, "tool_descriptions", {}).get(name, ""))
                    break
        return classify_tool_risk(
            name,
            args=args,
            tool_obj=tool_obj,
            description=description,
            schema=schema,
            explicit_requires_approval=meta.get("requires_approval"),
            explicit_is_read_only=meta.get("is_read_only"),
            explicit_is_destructive=meta.get("is_destructive"),
        )
    
    def requires_approval(
        self,
        name: str,
        args: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> bool:
        """Check if a tool call requires user approval."""
        if self.auto_approve_all:
            return False
        if session_id is not None and session_id in self._session_allow_all:
            return False
        if name in self.allow_tools:
            return False
        risk, _reason = self.get_tool_risk(name, args=args)
        return risk != "safe"
    
    def get_registered_tool_names(self) -> set:
        """Return the set of tool names that can actually be executed.

        Covers custom tools, skill tools, MCP tools, and internal registry
        tools. Used by the prompt-verification gate to detect "phantom" tools
        that are documented in the system prompt but have no executor.
        """
        names = set(self.custom_tool_executors) | set(self.skill_tool_executors)
        try:
            from logicore.tools.registry import builtin_tool_names
            names |= set(builtin_tool_names())
        except Exception:
            logger.debug("Ignored exception in logicore/agent/tool_executor.py:%d", 581, exc_info=True)
        for manager in self.mcp_managers:
            if hasattr(manager, "server_tools_map"):
                names |= set(manager.server_tools_map.keys())
        return names

    def parse_tool_arguments(self, name: str, raw_args: Any) -> tuple[Dict[str, Any], Optional[str]]:
        """Parse tool-call arguments into a JSON object."""
        if raw_args is None:
            return {}, None
        if isinstance(raw_args, dict):
            return raw_args, None
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args)
            except json.JSONDecodeError as exc:
                return {}, f"Tool '{name}' received invalid JSON arguments: {str(exc)}"
            if not isinstance(parsed, dict):
                return {}, f"Tool '{name}' arguments must be a JSON object, got {type(parsed).__name__}."
            return parsed, None
        return {}, f"Tool '{name}' arguments must be a dict or JSON object string, got {type(raw_args).__name__}."
    
    def normalize_tool_result(self, tool_name: str, result: Any) -> Dict[str, Any]:
        """Normalize all tool outputs while preserving structured meta/images/capped."""
        if isinstance(result, dict):
            if "success" in result:
                normalized: Dict[str, Any] = {"success": bool(result.get("success"))}
                if "content" in result:
                    normalized["content"] = result.get("content")
                if "error" in result and result.get("error") is not None:
                    normalized["error"] = str(result.get("error"))
                elif not normalized["success"]:
                    exception_text = result.get("exception")
                    normalized["error"] = str(exception_text) if exception_text else f"Tool '{tool_name}' failed without an explicit error message."
                if normalized["success"] and "content" not in normalized and "message" in result:
                    normalized["content"] = result.get("message")
                if result.get("meta"):
                    normalized["meta"] = dict(result["meta"])
                if result.get("capped"):
                    normalized["capped"] = True
                if result.get("images"):
                    normalized["images"] = list(result["images"])
                return normalized
            if result.get("error") is not None or result.get("exception") is not None:
                normalized = {"success": False, "error": str(result.get("error") or result.get("exception"))}
                if result.get("meta"):
                    normalized["meta"] = dict(result["meta"])
                return normalized
            if "content" in result:
                normalized = {"success": True, "content": result.get("content")}
                if result.get("meta"):
                    normalized["meta"] = dict(result["meta"])
                if result.get("capped"):
                    normalized["capped"] = True
                if result.get("images"):
                    normalized["images"] = list(result["images"])
                return normalized
            return {"success": True, "content": result}
        return {"success": True, "content": result}
    
    def compute_tool_signature(self, name: str, args: Dict[str, Any]) -> str:
        """Create a stable SHA-256 signature for tool deduplication."""
        return hash_tool_call(name, args)
    
    async def execute(
        self,
        name: str,
        args: Dict[str, Any],
        session_id: str,
        local_result_cache: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Execute a tool with all layers: cache check, approval, dispatch.
        
        Returns normalized tool result.
        """
        signature = self.compute_tool_signature(name, args)
        from logicore.tools.base import ToolContext, get_tool_context, reset_tool_context, set_tool_context
        _tctx = get_tool_context()
        _ws_scope = (_tctx.workspace_root if _tctx and _tctx.workspace_root else (self.workspace_root or ""))
        cache_signature = f"{session_id}::{_ws_scope}::{signature}"
        from dataclasses import replace
        extras = dict(_tctx.extras) if _tctx else {}
        extras.update(approval_timeout=self.approval_timeout, allow_tools=set(self.allow_tools))
        if _tctx is None:
            scoped = ToolContext(session_id=session_id, workspace_root=self.workspace_root, extras=extras)
        else:
            scoped = replace(_tctx, workspace_root=_tctx.workspace_root or self.workspace_root, extras=extras)
        _ctx_token = set_tool_context(scoped)
        try:
            return await self._execute_with_context(
                name, args, session_id, signature, cache_signature, local_result_cache
            )
        finally:
            reset_tool_context(_ctx_token)

    async def _execute_with_context(
        self,
        name: str,
        args: Dict[str, Any],
        session_id: str,
        signature: str,
        cache_signature: str,
        local_result_cache: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        result = None
        reused_cached_result = False

        if self.debug:
            args_preview = json.dumps(args, default=str)[:300] if args else "{}"
            logger.debug(f"{tool_call(name)} {DIM}args={args_preview}{RESET}")
        
        # Check approval
        approved = True
        if self.requires_approval(name, args=args, session_id=session_id):
            group = self._approval_group(name)
            risk_level, risk_reason = self.get_tool_risk(name, args=args)
            cache_key = group if group is not None else f"tool:{name}"
            session_cache = self._approval_cache.get(session_id)
            cached = session_cache.get(cache_key) if session_cache is not None else None

            if cached is not None:
                approved = cached
                if self.debug:
                    logger.debug(
                        f"{info('[cached]')} Reusing session approval={approved} for '{cache_key}'"
                    )
            elif self.callbacks.get("on_tool_approval"):
                cb = self.callbacks["on_tool_approval"]
                risk_info = {"risk": risk_level, "reason": risk_reason, "group": group}
                try:
                    sig = inspect.signature(cb)
                    params = list(sig.parameters.values())
                    accepts_extra = (
                        len(params) >= 4
                        or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
                    )
                    coro = cb(session_id, name, args, risk_info) if accepts_extra else cb(session_id, name, args)
                    if not inspect.isawaitable(coro):
                        approval_result = coro
                    elif self.approval_timeout is not None:
                        approval_result = await asyncio.wait_for(coro, timeout=self.approval_timeout)
                    else:
                        approval_result = await coro
                except asyncio.TimeoutError:
                    logger.warning(
                        f"{warning('[timeout]')} Approval timed out ({self.approval_timeout}s) for '{name}'"
                    )
                    return self._needs_approval_result(
                        name, args,
                        reason=(
                            f"Approval timed out for tool '{name}' after {self.approval_timeout}s. "
                            f"The tool call requires user approval but no decision was received in time."
                        ),
                        timed_out=True,
                    )
                approved, approve_all, args = self._normalize_approval(approval_result, args)
                if approved and approve_all:
                    if group == "network_egress":
                        self._approval_cache.setdefault(session_id, {})[cache_key] = True
                    else:
                        # Explicit "All" decision grants all future tool calls in this session.
                        self._session_allow_all.add(session_id)
                elif group is not None and not approved:
                    self._approval_cache.setdefault(session_id, {})[cache_key] = False
            else:
                try:
                    if self.approval_timeout is not None:
                        approval_result = await asyncio.wait_for(
                            self._default_approval_callback(session_id, name, args, group),
                            timeout=self.approval_timeout,
                        )
                    else:
                        approval_result = await self._default_approval_callback(session_id, name, args, group)
                except asyncio.TimeoutError:
                    logger.warning(
                        f"{warning('[timeout]')} Approval timed out ({self.approval_timeout}s) for '{name}'"
                    )
                    return self._needs_approval_result(
                        name, args,
                        reason=(
                            f"Approval timed out for tool '{name}' after {self.approval_timeout}s. "
                            f"The tool call requires user approval but no decision was received in time."
                        ),
                        timed_out=True,
                    )
                approved, approve_all, _ = self._normalize_approval(approval_result, args)
                if approved and approve_all:
                    if group == "network_egress":
                        self._approval_cache.setdefault(session_id, {})[cache_key] = True
                    else:
                        self._session_allow_all.add(session_id)
                elif group is not None and not approved:
                    self._approval_cache.setdefault(session_id, {})[cache_key] = False
        
        if not approved:
            return result or self.normalize_tool_result(name, {"success": False, "error": "Denied by user"})
        
        # Skip cache for stateful/dynamic/session-scoped tools
        if name in _NON_CACHABLE_TOOLS or name in _SESSION_SCOPED_TOOLS:
            reused_cached_result = False
        else:
            # Check persistent cache (scoped to session + workspace root)
            cached_result = result_cache.get(cache_signature)
            reused_cached_result = bool(cached_result and cached_result.get("success"))
            
            # Semantic fallback
            if not reused_cached_result and local_result_cache is not None:
                semantic_key = semantic_analyzer.get_semantic_key(name, args)
                if semantic_key:
                    for cached_sig, cached_val in local_result_cache.items():
                        if (
                            cached_val.get("success")
                            and semantic_analyzer.get_semantic_key(name, cached_val.get("_args", {})) == semantic_key
                        ):
                            cached_result = cached_val
                            reused_cached_result = True
                            if self.debug:
                                logger.debug(f"{info('[dedup]')} Semantic: '{name}' matches earlier call")
                            break
        
        if reused_cached_result:
            return cached_result
        
        # Execute tool
        start_time = time.time()
        try:
            result = self.normalize_tool_result(name, await self._run_with_timeout(name, args, session_id))
            duration_ms = (time.time() - start_time) * 1000

            # Structured tool-error recovery (mirrors the hermes-agent parent's
            # error_classifier failover path). Uses the RecoveryAction enum to
            # determine the right recovery strategy for each error type.
            if isinstance(result, dict) and not result.get("success", True):
                from logicore.tools.error_classifier import classify_tool_error, RecoveryAction
                classified = classify_tool_error(
                    Exception(result.get("error", "Unknown error")),
                    tool_name=name,
                    is_credentialed=self._has_credential_backend(name),
                )
                
                # Only auto-retry read-only/idempotent calls, with capped backoff.
                _retry_risk, _ = self.get_tool_risk(name, args=args)
                is_idempotent = (_retry_risk == "safe") and (name not in _NON_CACHABLE_TOOLS)

                # Apply recovery based on the classified action
                if is_idempotent and classified.recovery_action == RecoveryAction.ROTATE_CREDENTIAL:
                    if self._rotate_credentials(name):
                        logger.info(f"{success('[rotate]')} Credentials rotated, retrying '{name}'")
                        result = self.normalize_tool_result(name, await self._run_with_timeout(name, args, session_id))
                        duration_ms = (time.time() - start_time) * 1000
                
                elif is_idempotent and classified.recovery_action == RecoveryAction.RETRY_SAME:
                    if classified.should_backoff:
                        logger.info(f"{info('[retry]')} Retrying '{name}' (transient error)")
                        await asyncio.sleep(0.5)
                        result = self.normalize_tool_result(name, await self._run_with_timeout(name, args, session_id))
                        duration_ms = (time.time() - start_time) * 1000
                
                elif is_idempotent and classified.recovery_action == RecoveryAction.BACKOFF_AND_RETRY:
                    backoff_time = classified.error_context.get("retry_after_seconds")
                    if backoff_time is None:
                        if classified.status_code == 429:
                            backoff_time = 5.0
                        elif classified.status_code and classified.status_code >= 500:
                            backoff_time = 1.0
                        else:
                            backoff_time = 1.0
                    backoff_time = min(max(float(backoff_time), 0.1), 15.0)
                    logger.info(f"{warning('[backoff]')} Waiting {backoff_time}s then retrying '{name}'")
                    await asyncio.sleep(backoff_time)
                    result = self.normalize_tool_result(name, await self._run_with_timeout(name, args, session_id))
                    duration_ms = (time.time() - start_time) * 1000
                
                # Store classification metadata in result for downstream consumers
                result["_classification"] = classified.to_dict()

            
            # Auto-heal for edit_file read-before-edit error
            if (
                name == "edit_file"
                and not bool(result.get("success", True))
                and isinstance(args, dict)
                and args.get("file_path")
                and "file must be read before editing" in str(result.get("error", "")).lower()
            ):
                file_path = args.get("file_path")
                if self.debug:
                    logger.debug(f"[ToolExecutor] Auto-recovery: read_file before edit_file for '{file_path}'")
                _ = self.normalize_tool_result(
                    "read_file",
                    await self._run_with_timeout("read_file", {"file_path": file_path}, session_id),
                )
                _prior_classification = result.get("_classification")
                result = self.normalize_tool_result(name, await self._run_with_timeout(name, args, session_id))
                if _prior_classification is not None:
                    result["_classification"] = _prior_classification
            
            # Store in caches (scoped to session + workspace root)
            if name not in _NON_CACHABLE_TOOLS and name not in _SESSION_SCOPED_TOOLS:
                result_cache.set(cache_signature, result)
            if local_result_cache is not None:
                local_result_cache[signature] = {**result, "_args": args}

            if self.debug:
                ok = bool(result.get("success", True))
                preview = str(result.get("content") or result.get("error") or "")[:200]
                status_str = success("OK") if ok else error("FAILED")
                logger.debug(
                    f"{tool_result(ok, '')} {status_str} "
                    f"{DIM}({duration_ms:.0f}ms){RESET}: {preview}"
                )

            return result
            
        except Exception as e:
            logger.error(f"{error('[failed]')} Tool execution failed: {name} | {e}")
            return {"success": False, "error": f"Tool execution failed: {str(e)}"}
    
    def _effective_timeout(self, name: str, args: Dict[str, Any]) -> Optional[float]:
        """Compute dual-layer execution timeout capped by ``self.max_tool_timeout``.

        For ``bash`` with ``background=True``, launching returns immediately so
        only the default launch cap applies. Otherwise any tool-supplied
        ``timeout`` parameter is clamped to ``[1, max_tool_timeout]``, with a
        small grace buffer added for tools that implement their own internal
        process-tree kill (so their clean timeout result wins).
        """
        hard_cap = self.max_tool_timeout
        req = None
        if isinstance(args, dict) and args.get("timeout") is not None:
            try:
                req = float(args["timeout"])
            except (TypeError, ValueError):
                req = None
        if name == "bash" and isinstance(args, dict) and args.get("background"):
            return min(self.default_tool_timeout, hard_cap)
        if req is not None:
            clamped = max(1.0, min(req, hard_cap))
        else:
            clamped = min(self.default_tool_timeout, hard_cap)
        # Allow bash's internal process-tree killer to fire cleanly before wait_for cuts it off.
        if name == "bash":
            return clamped + 5.0
        return clamped

    async def _run_with_timeout(self, name: str, args: Dict[str, Any], session_id: str) -> Any:
        timeout = self._effective_timeout(name, args)
        if timeout is None or timeout <= 0:
            return await self._dispatch(name, args, session_id)
        try:
            return await asyncio.wait_for(
                self._dispatch(name, args, session_id),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            hint = (
                " For long-running servers or watchers, run with background=True."
                if name == "bash" else ""
            )
            return {
                "success": False,
                "error": f"Tool '{name}' timed out after {timeout:.1f}s (hard cap {self.max_tool_timeout:.0f}s).{hint}",
                "meta": {"timed_out": True, "timeout": timeout, "max_timeout": self.max_tool_timeout},
            }

    async def _dispatch(self, name: str, args: Dict[str, Any], session_id: str) -> Any:
        """Dispatch tool execution to the appropriate handler (non-blocking for sync tools)."""
        async def _call_sync(fn, *pos_args, **kw):
            # Run sync tools on a daemon thread so a hung tool never starves
            # the event loop's default executor or blocks asyncio.run() exit
            # after a timeout cancels wait_for.
            loop = asyncio.get_running_loop()
            fut = loop.create_future()
            ctx = contextvars.copy_context()

            def _runner():
                try:
                    val = ctx.run(fn, *pos_args, **kw)
                except BaseException as exc:
                    if not fut.done():
                        loop.call_soon_threadsafe(fut.set_exception, exc)
                else:
                    if not fut.done():
                        loop.call_soon_threadsafe(fut.set_result, val)

            t = threading.Thread(target=_runner, name=f"logicore-tool-{name}", daemon=True)
            t.start()
            return await fut

        # 1. Custom tools
        if name in self.custom_tool_executors:
            executor = self.custom_tool_executors[name]
            if inspect.iscoroutinefunction(executor):
                return await executor(**args)
            return await _call_sync(executor, **args)
        
        # 2. Skill tools
        if name in self.skill_tool_executors:
            executor = self.skill_tool_executors[name]
            if inspect.iscoroutinefunction(executor):
                return await executor(**args)
            return await _call_sync(executor, **args)
        
        # 3. MCP tools
        for manager in self.mcp_managers:
            if hasattr(manager, 'server_tools_map') and name in manager.server_tools_map:
                return await manager.execute_tool(name, args)
        
        # 4. Internal tools (fallback)
        return await _call_sync(execute_tool, name, args)

    def _has_credential_backend(self, name: str) -> bool:
        """Check if a tool is backed by external credentials (MCP/OAuth).

        Returns True if the tool is managed by an MCP server or OAuth provider
        that could rotate credentials. Used by the error classifier to determine
        whether auth errors should trigger credential rotation.
        """
        for manager in self.mcp_managers:
            if hasattr(manager, "server_tools_map") and name in manager.server_tools_map:
                return True
        return False

    def _rotate_credentials(self, name: str) -> bool:
        """Attempt to rotate credentials for an MCP/OAuth-backed tool.

        Returns True if a rotation was attempted (caller should retry), False
        if the tool has no credentialed backend. Mirrors the parent's
        ``should_rotate_credential`` failover hint for the LLM-call path.
        """
        for manager in self.mcp_managers:
            if hasattr(manager, "server_tools_map") and name in manager.server_tools_map:
                rotate = getattr(manager, "rotate_credentials", None)
                if callable(rotate):
                    try:
                        ok = rotate()
                        if isinstance(ok, bool):
                            return ok
                        return bool(ok)
                    except Exception as e:
                        logger.warning(f"{error('[rotate]')} Credential rotation failed for '{name}': {e}")
                        return False
                # No explicit rotate hook — treat as attempted (manager may
                # refresh lazily on next call).
                return True
        return False
    
    async def get_all_tools(
        self,
        internal_tools: List[Dict[str, Any]],
        disabled_tools: set,
        context_length: Optional[int] = None,
        budget_config: Any = None,
    ) -> List[Dict[str, Any]]:
        """Aggregate all tools from all sources, filtering out disabled ones.

        When ``budget_config`` is provided, the aggregated tool set is passed
        through ``logicore.tools.tool_budget.assemble_tool_defs`` so that
        deferrable (MCP/plugin) tools are dropped when their schema cost would
        exceed the per-turn budget — keeping the "narrow waist" of core tools
        always available. Deferred tool names are recorded on
        ``self.last_deferred_tools`` so a discovery bridge can re-surface them.
        """
        seen_names = set()
        filtered_tools = []

        # Internal tools
        for tool in internal_tools:
            name = tool.get("function", {}).get("name")
            if name and name not in disabled_tools and f"builtin:{name}" not in disabled_tools:
                if name not in seen_names:
                    seen_names.add(name)
                    filtered_tools.append(tool)

        # MCP tools
        for manager in self.mcp_managers:
            mcp_tools = await manager.get_tools()
            for tool in mcp_tools:
                name = tool.get("function", {}).get("name")
                server_name = "unknown"
                if hasattr(manager, 'server_tools_map'):
                    server_name = manager.server_tools_map.get(name, "unknown")
                if server_name not in disabled_tools and f"mcp_server:{server_name}" not in disabled_tools:
                    tool_id = f"mcp:{server_name}:{name}"
                    if tool_id not in disabled_tools and name not in disabled_tools:
                        if name not in seen_names:
                            seen_names.add(name)
                            filtered_tools.append(tool)

        if budget_config is not None:
            from logicore.tools.tool_budget import assemble_tool_defs
            assembly = assemble_tool_defs(
                filtered_tools, context_length=context_length, config=budget_config,
            )
            # Record deferred names for discovery without recomputing.
            visible_names = {
                (t.get("function") or {}).get("name")
                for t in assembly.tool_defs
                if isinstance((t.get("function") or {}).get("name"), str)
            }
            self.last_deferred_tools = [
                str((t.get("function") or {}).get("name"))
                for t in filtered_tools
                if (t.get("function") or {}).get("name") not in visible_names
            ]
            if assembly.activated and self.debug:
                logger.debug(
                    "[ToolExecutor] tool_budget deferred %d tools (kept %d)",
                    assembly.deferred_count, len(assembly.tool_defs),
                )
            return assembly.tool_defs

        self.last_deferred_tools = []
        return filtered_tools
