from typing import Dict, Any, List, Optional
import json
import logging
import threading

from .base import BaseTool, ToolResult

logger = logging.getLogger(__name__)
from .filesystem import (
    ReadFileTool, WriteFileTool, EditFileTool, DeleteFileTool,
    ListFilesTool, SearchFilesTool, SearchTextTool
)
from .memory import (
    UpdatePlanTool, MarkMilestoneTool, SaveNoteTool, SearchHistoryTool, ReadHistoryTool
)
from .web import WebSearchTool, UrlFetchTool
from .datetime import DateTimeTool
from .bash import BashTool
from .skill_loader import LoadSkillTool
from .vision import ViewImageTool

_SMART_CORE_TOOLS = [
    # Filesystem (safe read/search + controlled write/edit)
    "read_file", "write_file", "edit_file",
    "list_files", "search_files", "search_text",
    # Execution
    "bash",
    # Web & Vision
    "web_search", "url_fetch", "view_image",
    # Unified Compaction-Proof Planning & Working Memory
    "update_plan", "mark_milestone", "save_note", "search_history", "read_history",
    # Skill Management
    "load_skill",
]

# Tool presets for different use cases (single source of truth)
TOOL_PRESETS = {
    "chatbot": [
        # BasicAgent - lightweight QA & live lookup (3 tools)
        "web_search", "url_fetch", "datetime",
    ],
    "smart": list(_SMART_CORE_TOOLS),  # 16 tools
    "copilot": [
        # CopilotAgent - SmartAgent core + destructive file deletion for full codebase CRUD (17 tools)
        *_SMART_CORE_TOOLS,
        "delete_file",
    ],
    "mcp": list(_SMART_CORE_TOOLS),  # SmartAgent parity (16 tools) + dynamic MCP server tools
    "minimal": [
        # Bare coding/automation kernel for custom Agent() (5 tools)
        "read_file", "write_file", "edit_file", "list_files", "bash",
    ],
    "full": "__all__",  # All remaining registered built-in tools
}

# Tool categories — maps a category name to the list of tool names it contains.
# Used by Agent._resolve_tools() so users can pass e.g. tools=["filesystem"]
# to load all filesystem tools at once.
TOOL_CATEGORIES = {
    "filesystem": [
        "read_file", "write_file", "edit_file", "delete_file",
        "list_files", "search_files", "search_text",
    ],
    "memory": [
        "update_plan", "mark_milestone", "save_note", "search_history", "read_history",
    ],
    "execution": ["bash"],
    "web": ["web_search", "url_fetch"],
    "vision": ["view_image"],
    "datetime": ["datetime"],
    "skill": ["load_skill"],
}


def _all_tool_classes() -> Dict[str, Any]:
    """Map of built-in tool name -> tool class (no instances created)."""
    return {
        # Filesystem
        "read_file": ReadFileTool,
        "write_file": WriteFileTool,
        "edit_file": EditFileTool,
        "delete_file": DeleteFileTool,
        "list_files": ListFilesTool,
        "search_files": SearchFilesTool,
        "search_text": SearchTextTool,
        # Compaction-proof Working Memory (unified planning + recall)
        "update_plan": UpdatePlanTool,
        "mark_milestone": MarkMilestoneTool,
        "save_note": SaveNoteTool,
        "search_history": SearchHistoryTool,
        "read_history": ReadHistoryTool,
        # Execution
        "bash": BashTool,
        # Web
        "web_search": WebSearchTool,
        "url_fetch": UrlFetchTool,
        # Vision
        "view_image": ViewImageTool,
        # DateTime
        "datetime": DateTimeTool,
        # Skill Management
        "load_skill": LoadSkillTool,
    }


def get_tool_class(name: str):
    """Return the built-in tool class for ``name`` without building a registry."""
    return _all_tool_classes().get(name)


def builtin_tool_names() -> List[str]:
    """Return all built-in tool names without instantiating any tool."""
    return list(_all_tool_classes().keys())


class ToolRegistry:
    def __init__(self, preset: Optional[str] = None, enabled_tools: Optional[List[str]] = None, disabled_tools: Optional[List[str]] = None):
        """
        Initialize ToolRegistry with optional tool filtering.

        Args:
            preset: Use a predefined tool preset ("chatbot", "smart", "copilot", "mcp", "minimal", "full")
            enabled_tools: List of tool names to enable (overrides preset)
            disabled_tools: List of tool names to disable (applied after preset/enabled_tools)
        """
        self._tools: Dict[str, BaseTool] = {}

        all_tool_classes = _all_tool_classes()

        if enabled_tools is not None:
            tools_to_register = set(enabled_tools)
        elif preset and preset in TOOL_PRESETS:
            preset_value = TOOL_PRESETS[preset]
            if preset_value == "__all__":
                tools_to_register = set(all_tool_classes.keys())
            else:
                tools_to_register = set(preset_value)
        else:
            tools_to_register = set(all_tool_classes.keys())

        if disabled_tools:
            tools_to_register -= set(disabled_tools)

        for tool_name in tools_to_register:
            if tool_name in all_tool_classes:
                self.register_tool(all_tool_classes[tool_name]())

    def register_tool(self, tool: BaseTool):
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name} already registered.")
        self._tools[tool.name] = tool

    def get_tool(self, name: str) -> BaseTool:
        return self._tools.get(name)

    def execute_tool(self, tool_name: str, tool_args: Dict[str, Any]) -> ToolResult:
        tool = self.get_tool(tool_name)
        if tool is None:
            from logicore.tools.error_classifier import (
                ClassifiedToolError, RecoveryAction, ToolFailoverReason,
            )
            classified = ClassifiedToolError(
                reason=ToolFailoverReason.not_found,
                recovery_action=RecoveryAction.INJECT_SIGNAL,
                message=f"Unknown tool: {tool_name}",
                tool_name=tool_name,
                retryable=False,
            )
            return ToolResult(
                success=False, error=classified.message,
                **{"error_category": classified.reason.value,
                   "recovery_action": classified.recovery_action.value,
                   "retryable": classified.retryable,
                   "should_rotate_credential": classified.should_rotate_credential},
            )

        if tool_args is None:
            tool_args = {}
        elif isinstance(tool_args, str):
            try:
                parsed_args = json.loads(tool_args) if tool_args.strip() else {}
            except (ValueError, TypeError):
                return ToolResult(
                    success=False,
                    error=f"Tool '{tool_name}' received invalid JSON arguments: {tool_args[:200]!r}",
                )
            if not isinstance(parsed_args, dict):
                return ToolResult(
                    success=False,
                    error=f"Tool '{tool_name}' arguments must be a JSON object, got {type(parsed_args).__name__}.",
                )
            tool_args = parsed_args
        elif not isinstance(tool_args, dict):
            return ToolResult(
                success=False,
                error=f"Tool '{tool_name}' arguments must be a dict or JSON object string, got {type(tool_args).__name__}.",
            )

        try:
            validated_args = tool.args_schema(**tool_args).model_dump()
            return tool.run(**validated_args)
        except Exception as e:
            from logicore.tools.error_classifier import classify_tool_error
            classified = classify_tool_error(e, tool_name=tool_name, is_credentialed=False)
            logger.warning(
                "Tool %s execution failed [%s, recovery=%s, retryable=%s]: %s",
                tool_name, classified.reason.value, classified.recovery_action.value,
                classified.retryable, e,
            )
            return ToolResult(
                success=False, error=classified.message,
                **{"error_category": classified.reason.value,
                   "recovery_action": classified.recovery_action.value,
                   "retryable": classified.retryable,
                   "should_rotate_credential": classified.should_rotate_credential},
            )

    @property
    def schemas(self) -> List[Dict[str, Any]]:
        return [tool.schema for tool in self._tools.values()]

    @property
    def tool_names(self) -> List[str]:
        return list(self._tools.keys())

    def has_tool(self, name: str) -> bool:
        return name in self._tools


# Global registries are created lazily on first access (PEP 562) so that
# importing this module — and therefore `import logicore` — instantiates
# no tools and triggers no tool-constructor side effects.
_LAZY_REGISTRIES: Dict[str, Optional[Dict[str, Any]]] = {
    "registry": None,
    "smart_registry": {"preset": "smart"},
    "copilot_registry": {"preset": "copilot"},
}
_registry_instances: Dict[str, ToolRegistry] = {}
_registry_lock = threading.Lock()


def _get_lazy_registry(name: str) -> ToolRegistry:
    with _registry_lock:
        instance = _registry_instances.get(name)
        if instance is None:
            kwargs = _LAZY_REGISTRIES[name] or {}
            instance = ToolRegistry(**kwargs)
            _registry_instances[name] = instance
        globals()[name] = instance
        return instance


def __getattr__(name: str):
    if name in _LAZY_REGISTRIES:
        return _get_lazy_registry(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def execute_tool(tool_name: str, tool_args: Dict[str, Any]) -> ToolResult:
    return _get_lazy_registry("registry").execute_tool(tool_name, tool_args)


def execute_tool_smart(tool_name: str, tool_args: Dict[str, Any]) -> ToolResult:
    return _get_lazy_registry("smart_registry").execute_tool(tool_name, tool_args)


# Permission tiers (every built-in tool belongs to exactly one tier)
SAFE_TOOLS = [
    "read_file", "list_files", "search_files", "search_text",
    "view_image", "datetime",
    # Compaction-proof working memory (safe, session-internal)
    "update_plan", "mark_milestone", "save_note", "search_history", "read_history",
    # Skill management (read-only, loads instructions into context)
    "load_skill",
]
APPROVAL_REQUIRED_TOOLS = [
    "write_file", "edit_file", "web_search", "url_fetch",
]
DANGEROUS_TOOLS = ["delete_file", "bash"]

# Tools loaded only when `include_always_on=True` is explicitly passed.
ALWAYS_ON_TOOLS = [
    "load_skill",
]
