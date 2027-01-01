import contextvars
import json
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel


@dataclass
class ToolContext:
    """Request-scoped execution context passed to tools when supported."""
    session_id: str = "default"
    workspace_root: Optional[str] = None
    cwd: Optional[str] = None
    os_info: Optional[Dict[str, Any]] = None
    session_store: Any = None
    file_tracker: Any = None
    visual_memory: Any = None
    cap: Optional[int] = None
    llm_factory: Any = None
    extras: Dict[str, Any] = field(default_factory=dict)


_ACTIVE_TOOL_CONTEXT: contextvars.ContextVar[Optional[ToolContext]] = contextvars.ContextVar(
    "logicore_active_tool_context", default=None
)


def set_tool_context(ctx: Optional[ToolContext]) -> contextvars.Token:
    """Bind the active request-scoped ToolContext for the current async/thread context."""
    return _ACTIVE_TOOL_CONTEXT.set(ctx)


def reset_tool_context(token: contextvars.Token) -> None:
    """Restore the previous ToolContext."""
    _ACTIVE_TOOL_CONTEXT.reset(token)


def get_tool_context() -> Optional[ToolContext]:
    """Return the active request-scoped ToolContext, if any."""
    return _ACTIVE_TOOL_CONTEXT.get()


_SAFE_CHILD_ENV_KEYS = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL",
    "TMPDIR", "TEMP", "TMP",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ",
    "TERM", "COLORTERM",
    "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC",
    "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8", "VIRTUAL_ENV", "CONDA_PREFIX",
    "NODE_PATH",
    "LOGICORE_ALLOW_TOOLS", "LOGICORE_APPROVAL_TIMEOUT",
})


def child_process_env() -> Dict[str, str]:
    """Build a minimal subprocess-scoped environment for child processes.

    Starts from an explicit allow-list of safe baseline variables from
    ``os.environ`` (never leaking API keys or other secrets into ``bash``
    or background subprocesses, and never mutating the process-global env).

    Callers that need specific extra variables can opt in via
    ``ToolContext.extras["passthrough_env"]`` (iterable of env var names to
    copy from ``os.environ``) or ``ToolContext.extras["env"]`` (explicit
    key/value dict).

    Also propagates the active agent's ``approval_timeout`` / ``allow_tools``
    from ``ToolContext.extras`` when present, so a bash-spawned Agent
    inherits those settings without cross-instance leakage.
    """
    env = {
        k: v for k, v in os.environ.items()
        if k.upper() in _SAFE_CHILD_ENV_KEYS
    }
    ctx = get_tool_context()
    extras = ctx.extras if ctx is not None and isinstance(ctx.extras, dict) else {}
    passthrough = extras.get("passthrough_env")
    if passthrough:
        for key in passthrough:
            if isinstance(key, str) and key in os.environ:
                env[key] = os.environ[key]
    extra_env = extras.get("env")
    if isinstance(extra_env, dict):
        for key, value in extra_env.items():
            if isinstance(key, str) and value is not None:
                env[key] = str(value)
    if "approval_timeout" in extras:
        approval_timeout = extras["approval_timeout"]
        if approval_timeout is None:
            env.pop("LOGICORE_APPROVAL_TIMEOUT", None)
        else:
            env["LOGICORE_APPROVAL_TIMEOUT"] = str(approval_timeout)
    if "allow_tools" in extras:
        env["LOGICORE_ALLOW_TOOLS"] = json.dumps(sorted(extras["allow_tools"] or []))
    return env


class ToolResult(dict):
    def __init__(
        self,
        success: bool,
        content: Any = None,
        error: str = None,
        *,
        meta: Optional[Dict[str, Any]] = None,
        capped: bool = False,
        images: Optional[List[Dict[str, Any]]] = None,
        **extra,
    ):
        super().__init__()
        self['success'] = bool(success)
        if content is not None:
            self['content'] = content
        if error is not None:
            self['error'] = error
        # Structured sidecar metadata & image descriptors live cleanly alongside
        # content without forcing callers to wrap text in a JSON envelope.
        self.meta: Dict[str, Any] = dict(meta) if meta else {}
        self.capped: bool = bool(capped)
        self.images: List[Dict[str, Any]] = list(images) if images else []
        if self.meta:
            self['meta'] = self.meta
        if self.capped:
            self['capped'] = True
        if self.images:
            self['images'] = self.images
        # Extra structured fields (e.g. error_category, retryable,
        # should_rotate_credential) are preserved verbatim so tool-execution
        # consumers can make autonomous recovery decisions.
        for key, value in extra.items():
            self[key] = value

    @property
    def ok(self) -> bool:
        return bool(self.get('success', False))

    @property
    def text(self) -> str:
        if self.get('content') is not None:
            return str(self['content'])
        if self.get('error') is not None:
            return str(self['error'])
        return ""

    def to_dict(self):
        return dict(self)

class BaseTool(ABC):
    """
    Base class for all tools in Logicore.
    
    Based on Claude Code's Tool.ts pattern:
    - is_read_only(): Whether tool only reads data (no writes)
    - is_destructive(): Whether tool performs irreversible operations
    - interrupt_behavior(): What happens on interrupt ('cancel' or 'block')
    """
    name: str
    description: str
    args_schema: Type[BaseModel]

    @abstractmethod
    def run(self, **kwargs) -> ToolResult:
        """Execute the tool logic."""
        pass

    def is_read_only(self, args: Optional[Dict[str, Any]] = None) -> bool:
        """
        Whether this tool only reads data (no writes).
        
        Based on Claude Code's Tool.ts pattern:
        - Returns True for tools that only read data (no side effects)
        - Returns False for tools that write/modify data (fail-closed)
        
        Default: False (assume writes - fail-closed)
        """
        return False

    def is_destructive(self, args: Optional[Dict[str, Any]] = None) -> bool:
        """
        Whether this tool performs irreversible operations.
        
        Based on Claude Code's Tool.ts pattern:
        - Returns True for tools that perform irreversible operations (delete, overwrite)
        - Returns False for reversible operations
        
        Default: False (not destructive)
        """
        return False

    def interrupt_behavior(self) -> str:
        """
        What happens on interrupt.
        
        Based on Claude Code's Tool.ts pattern:
        - 'cancel': Tool execution is cancelled
        - 'block': Tool execution blocks until complete
        
        Default: 'block' (matches reference default for safer behavior)
        """
        return 'block'

    def is_concurrency_safe(self, args: Optional[Dict[str, Any]] = None) -> bool:
        """
        Whether this tool can run concurrently with other tools.
        
        Based on Claude Code's Tool.ts pattern:
        - Returns True for read-only tools that can run in parallel
        - Returns False for tools that modify state (fail-closed)
        
        Default: False (assume not safe - fail-closed)
        """
        return False

    def is_enabled(self) -> bool:
        """
        Whether this tool is enabled.
        
        Based on Claude Code's Tool.ts pattern:
        - Returns True if tool is available
        - Returns False if tool is disabled (e.g., feature-gated)
        
        Default: True
        """
        return True

    @property
    def schema(self) -> Dict[str, Any]:
        """Return the JSON schema for the tool."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args_schema.model_json_schema()
            }
        }
