from .registry import (
    execute_tool,
    execute_tool_lightweight,
    execute_tool_smart,
    ToolRegistry,
    TOOL_PRESETS,
    TOOL_CATEGORIES,
    SAFE_TOOLS,
    DANGEROUS_TOOLS,
    APPROVAL_REQUIRED_TOOLS,
    ALWAYS_ON_TOOLS,
)
from .base import (
    ToolResult,
    BaseTool,
    ToolContext,
    get_tool_context,
    set_tool_context,
    reset_tool_context,
)
from .vision import ViewImageTool
from .notes import NotesTool
from .datetime import DateTimeTool, get_smart_agent_tools, get_smart_agent_tool_schemas
from .think import ThinkTool
from .bash import BashTool
from .execution import ListProcessesTool, KillProcessTool, GetProcessInfoTool, GetProcessOutputTool, TailProcessOutputTool, WatchProcessTool, background_manager
from .filesystem import validate_path, set_workspace_root, get_workspace_root

# Plan tools
from .plan import (
    EnterPlanModeTool,
    SubmitPlanTool,
    ExitPlanModeTool,
    UpdatePlanProgressTool,
    ViewPlanTool,
    get_plan_tools,
    get_plan_tool_schemas,
)

# Global registries and their schemas are built lazily on first access
# (PEP 562) so importing logicore.tools instantiates no tools.
_LAZY = {
    "registry": None,
    "lightweight_registry": None,
    "smart_registry": None,
    "copilot_registry": None,
    "ALL_TOOL_SCHEMAS": "registry",
    "LIGHTWEIGHT_TOOL_SCHEMAS": "lightweight_registry",
    "SMART_TOOL_SCHEMAS": "smart_registry",
    "COPILOT_TOOL_SCHEMAS": "copilot_registry",
}


def __getattr__(name: str):
    if name in _LAZY:
        import importlib

        registry_module = importlib.import_module(".registry", __name__)
        registry_name = _LAZY[name] or name
        value = getattr(registry_module, registry_name)
        if _LAZY[name] is not None:
            value = value.schemas
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    'registry', 
    'lightweight_registry',
    'smart_registry',
    'copilot_registry',
    'execute_tool', 
    'execute_tool_lightweight',
    'execute_tool_smart',
    'ToolRegistry',
    'TOOL_PRESETS',
    'TOOL_CATEGORIES',
    'ToolResult', 
    'BaseTool',
    'ToolContext',
    'get_tool_context',
    'set_tool_context',
    'reset_tool_context',
    'ViewImageTool',
    'SAFE_TOOLS',
    'DANGEROUS_TOOLS',
    'APPROVAL_REQUIRED_TOOLS',
    'ALWAYS_ON_TOOLS',
    'ALL_TOOL_SCHEMAS',
    'LIGHTWEIGHT_TOOL_SCHEMAS',
    'SMART_TOOL_SCHEMAS',
    'COPILOT_TOOL_SCHEMAS',
    # Process Management
    'ListProcessesTool',
    'KillProcessTool',
    'GetProcessInfoTool',
    'GetProcessOutputTool',
    'TailProcessOutputTool',
    'WatchProcessTool',
    'background_manager',
    # Smart Agent Tools
    'DateTimeTool',
    'NotesTool', 
    'BashTool',
    'ThinkTool',
    'get_smart_agent_tools',
    'get_smart_agent_tool_schemas',
    # Plan Tools
    'EnterPlanModeTool',
    'SubmitPlanTool',
    'ExitPlanModeTool',
    'UpdatePlanProgressTool',
    'ViewPlanTool',
    'get_plan_tools',
    'get_plan_tool_schemas',
]
