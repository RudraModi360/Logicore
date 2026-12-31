from typing import Dict, Any, List, Optional, Set
import json
import logging
import threading

from .base import BaseTool, ToolResult

logger = logging.getLogger(__name__)
from .filesystem import (
    ReadFileTool, WriteFileTool, WriteFileChunkedTool, EditFileTool, DeleteFileTool,
    ListFilesTool, SearchFilesTool, SearchTextTool
)
from .memory import (
    UpdatePlanTool, MarkMilestoneTool, SaveNoteTool, SearchHistoryTool, ReadHistoryTool
)
from .execution import (
    ListProcessesTool, KillProcessTool, GetProcessInfoTool,
    GetProcessOutputTool, TailProcessOutputTool, WatchProcessTool
)
from .web import WebSearchTool, UrlFetchTool, ImageSearchTool
from .git import GitCommandTool
from .document import ReadDocumentTool
from .convert import ConvertDocumentTool
from .notes import NotesTool
from .datetime import DateTimeTool
from .think import ThinkTool
from .bash import BashTool
from .media import MediaSearchTool
from .cron import AddCronJobTool, ListCronJobsTool, RemoveCronJobTool, GetCronsTool
from .plan import (
    EnterPlanModeTool, SubmitPlanTool, ExitPlanModeTool,
    UpdatePlanProgressTool, ViewPlanTool
)
from .skill_loader import LoadSkillTool
from .vision import ViewImageTool

# Tool presets for different use cases
TOOL_PRESETS = {
    "lightweight": [
        "read_file", "write_file", "write_file_chunked", "edit_file", "list_files",
        "search_files", "search_text", "view_image", "bash",
        "list_processes", "kill_process", "get_process_info",
        "get_process_output", "tail_process_output", "watch_process",
        "web_search", "git_command"
    ],
    "smart": [
        # SmartAgent core tools - essential agentic toolkit
        "bash", "datetime", "notes", "think",
        # Filesystem & Vision
        "read_file", "write_file", "write_file_chunked", "edit_file", "delete_file",
        "list_files", "search_files", "search_text", "view_image",
        # Execution (bash is in the core list above; Python code is
        # auto-detected by bash — there is no separate python-execution tool)
        # Process management
        "list_processes", "kill_process", "get_process_output",
        # Web
        "web_search", "image_search",
        # Cron
        "add_cron_job", "list_cron_jobs", "remove_cron_job", "get_crons",
        # Document
        "read_document", "convert_document",
        # Git
        "git_command",
        # Media
        "media_search",
        # V2 Task Management
        "task_create", "task_get", "task_update", "task_list", "task_next",
        # Compaction-proof Working Memory
        "update_plan", "mark_milestone", "save_note", "search_history", "read_history",
        # Plan
        "enter_plan_mode", "submit_plan", "view_plan",
        # Skill Management
        "load_skill",
    ],
    "copilot": [
        # Copilot - coding focused with filesystem, vision and execution
        "read_file", "write_file", "write_file_chunked", "edit_file", "delete_file",
        "list_files", "search_files", "search_text", "view_image",
        "bash",
        "list_processes", "kill_process", "get_process_output",
        "git_command",
        "web_search", "url_fetch",
        # V2 Task Management
        "task_create", "task_get", "task_update", "task_list", "task_next",
        # Compaction-proof Working Memory
        "update_plan", "mark_milestone", "save_note", "search_history", "read_history",
        # Plan
        "enter_plan_mode", "submit_plan", "view_plan",
        # Skill Management
        "load_skill",
    ],
    "chatbot": [
        # Chatbot - general purpose QA with web + datetime + plan + skills
        "web_search", "datetime",
        # V2 Task Management
        "task_create", "task_get", "task_update", "task_list", "task_next",
        # Plan
        "enter_plan_mode", "submit_plan", "view_plan",
        # Skill Management
        "load_skill",
    ],
    "full": "__all__",  # Load all tools
    "minimal": [
        "read_file", "write_file", "edit_file", "list_files",
        "bash"
    ],
    "webdev": [
        "read_file", "write_file", "edit_file", "list_files",
        "search_files", "search_text", "bash",
        "list_processes", "kill_process", "get_process_output",
        "web_search", "url_fetch"
    ],
}

# Tool categories — maps a category name to the list of tool names it contains.
# Used by Agent._resolve_tools() so users can pass e.g. tools=["filesystem"]
# to load all filesystem tools at once.
TOOL_CATEGORIES = {
    "filesystem": [
        "read_file", "write_file", "write_file_chunked", "edit_file", "delete_file",
        "list_files", "search_files", "search_text",
    ],
    "memory": [
        "update_plan", "mark_milestone", "save_note", "search_history", "read_history",
    ],
    "execution": ["bash"],
    "process": [
        "list_processes", "kill_process", "get_process_info",
        "get_process_output", "tail_process_output", "watch_process",
    ],
    "web": ["web_search", "image_search", "url_fetch"],
    "git": ["git_command"],
    "document": ["read_document", "convert_document"],
    "vision": ["view_image"],
    "media": ["media_search"],
    "cron": ["add_cron_job", "list_cron_jobs", "remove_cron_job", "get_crons"],
    "smart": ["bash", "datetime", "notes", "think"],
    "plan": [
        "enter_plan_mode", "submit_plan", "exit_plan_mode",
        "update_plan_progress", "view_plan",
    ],
    "task": ["task_create", "task_get", "task_update", "task_list", "task_next"],
    "skill": ["load_skill"],
}

def _all_tool_classes() -> Dict[str, Any]:
    """Map of built-in tool name -> tool class (no instances created)."""
    # Import task tools from the tasks module
    from logicore.tasks.tools import TaskCreateTool, TaskGetTool, TaskUpdateTool, TaskListTool, TaskNextTool

    return {
        # Task Management (registered first for prompt priority)
        "task_create": TaskCreateTool,
        "task_get": TaskGetTool,
        "task_update": TaskUpdateTool,
        "task_list": TaskListTool,
        "task_next": TaskNextTool,
        # Filesystem
        "read_file": ReadFileTool,
        "write_file": WriteFileTool,
        "write_file_chunked": WriteFileChunkedTool,
        "edit_file": EditFileTool,
        "delete_file": DeleteFileTool,
        "list_files": ListFilesTool,
        "search_files": SearchFilesTool,
        "search_text": SearchTextTool,
        # Compaction-proof Working Memory
        "update_plan": UpdatePlanTool,
        "mark_milestone": MarkMilestoneTool,
        "save_note": SaveNoteTool,
        "search_history": SearchHistoryTool,
        "read_history": ReadHistoryTool,
        # Execution: only `bash` (BashTool) is registered.
        # execution.py's _BashEngine is its internal engine,
        # not a separately exposed tool.
        # Process management
        "list_processes": ListProcessesTool,
        "kill_process": KillProcessTool,
        "get_process_info": GetProcessInfoTool,
        "get_process_output": GetProcessOutputTool,
        "tail_process_output": TailProcessOutputTool,
        "watch_process": WatchProcessTool,
        # Web
        "web_search": WebSearchTool,
        "image_search": ImageSearchTool,
        "url_fetch": UrlFetchTool,
        # Git
        "git_command": GitCommandTool,
        # Document & Vision
        "read_document": ReadDocumentTool,
        "convert_document": ConvertDocumentTool,
        "view_image": ViewImageTool,
        # Media
        "media_search": MediaSearchTool,
        # Cron
        "add_cron_job": AddCronJobTool,
        "list_cron_jobs": ListCronJobsTool,
        "remove_cron_job": RemoveCronJobTool,
        "get_crons": GetCronsTool,
        # SmartAgent specific tools
        "bash": BashTool,
        "datetime": DateTimeTool,
        "notes": NotesTool,
        "think": ThinkTool,
        # Plan
        "enter_plan_mode": EnterPlanModeTool,
        "submit_plan": SubmitPlanTool,
        "exit_plan_mode": ExitPlanModeTool,
        "update_plan_progress": UpdatePlanProgressTool,
        "view_plan": ViewPlanTool,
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
            preset: Use a predefined tool preset ("lightweight", "smart", "copilot", "full", "minimal", "webdev")
            enabled_tools: List of tool names to enable (overrides preset)
            disabled_tools: List of tool names to disable (applied after preset/enabled_tools)
        """
        self._tools: Dict[str, BaseTool] = {}
        
        all_tool_classes = _all_tool_classes()

        # Determine which tools to register
        if enabled_tools is not None:
            # Explicit list of tools to enable
            tools_to_register = set(enabled_tools)
        elif preset and preset in TOOL_PRESETS:
            preset_value = TOOL_PRESETS[preset]
            if preset_value == "__all__":
                tools_to_register = set(all_tool_classes.keys())
            else:
                tools_to_register = set(preset_value)
        else:
            # Default: register all tools (backward compatibility)
            tools_to_register = set(all_tool_classes.keys())
        
        # Apply disabled_tools filter
        if disabled_tools:
            tools_to_register -= set(disabled_tools)
        
        # Register the selected tools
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
            # Unknown-tool failures are deterministic — never retryable.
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

        # Normalize arguments: direct callers may pass a JSON string or
        # None; **unpacking those into the params model failed with an
        # opaque "argument after ** must be a mapping" TypeError.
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
            # Pydantic validation
            validated_args = tool.args_schema(**tool_args).model_dump()
            return tool.run(**validated_args)
        except Exception as e:
            # Mirror the hermes-agent parent's structured tool-error taxonomy so
            # the agent loop can retry transient failures / rotate credentials.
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
    "lightweight_registry": {"preset": "lightweight"},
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

def execute_tool_lightweight(tool_name: str, tool_args: Dict[str, Any]) -> ToolResult:
    return _get_lazy_registry("lightweight_registry").execute_tool(tool_name, tool_args)

def execute_tool_smart(tool_name: str, tool_args: Dict[str, Any]) -> ToolResult:
    return _get_lazy_registry("smart_registry").execute_tool(tool_name, tool_args)

# Tool categories
SAFE_TOOLS = [
    'read_file', 'list_files', 'search_files', 'search_text', 'view_image', 
    'read_document', 'media_search', 'list_cron_jobs', 'get_crons',
    # Task management tools (safe, internal bookkeeping - no approval needed)
    'task_create', 'task_get', 'task_update', 'task_list', 'task_next',
    # Compaction-proof working memory (safe, session-internal)
    'update_plan', 'mark_milestone', 'save_note', 'search_history', 'read_history',
    # Skill management (read-only, loads instructions into context)
    'load_skill',
]
APPROVAL_REQUIRED_TOOLS = [
    'write_file', 'write_file_chunked', 'edit_file', 'web_search', 'image_search', 'url_fetch', 'convert_document',
    'add_cron_job', 'remove_cron_job'
]
DANGEROUS_TOOLS = ['delete_file', 'bash', 'git_command']

# Tools that must ALWAYS be available regardless of `tools=[]` or other
# opt-out flags.  These give the agent the minimum ability to decompose
# complex work (task management), plan multi-step flows, and discover
# skills on demand.
ALWAYS_ON_TOOLS = [
    # Task management — agent needs these to track work
    "task_create", "task_get", "task_update", "task_list", "task_next",
    # Planning — agent needs these for complex multi-step tasks
    "enter_plan_mode", "submit_plan", "exit_plan_mode",
    "update_plan_progress", "view_plan",
    # Skill loading — agent needs this to load skills on demand
    "load_skill",
]
