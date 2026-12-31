"""ToolRegistrar: tool resolution, preset/default/structural loading, callable
schema introspection, and prompt-tool drift verification extracted from ``Agent``.
"""

from __future__ import annotations

import inspect
import logging
import re
from typing import Any, Callable, Dict, List, Optional, get_type_hints

from logicore.tools.registry import ALWAYS_ON_TOOLS, TOOL_PRESETS

logger = logging.getLogger(__name__)


def verify_prompt_tools(agent: Any, tool_schemas: list, prompt_text: str) -> List[str]:
    """Verify prompt-documented tools are actually executable (soft check)."""
    executable = set(agent.tool_executor.get_registered_tool_names())

    schema_phantoms: set = set()
    for t in (tool_schemas or []):
        name = t.get("function", {}).get("name") if isinstance(t, dict) else None
        if name and name not in executable:
            schema_phantoms.add(name)

    call_refs = set(re.findall(r"`([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", prompt_text or ""))
    ref_phantoms = {n for n in call_refs if n not in executable}

    if schema_phantoms:
        logger.warning(
            "[Agent] System prompt lists tools with no registered executor "
            "(phantom tools): %s", sorted(schema_phantoms),
        )
    if ref_phantoms:
        logger.debug(
            "[Agent] Prompt references tool-like names with no executor "
            "(review for drift): %s", sorted(ref_phantoms),
        )
    return sorted(schema_phantoms | ref_phantoms)


def resolve_tools(tools: list) -> list:
    """Expand toolset category names (e.g. ``"filesystem"``) to individual tool names."""
    from logicore.tools.registry import TOOL_CATEGORIES

    resolved = []
    for item in tools:
        if isinstance(item, str) and item in TOOL_CATEGORIES:
            resolved.extend(TOOL_CATEGORIES[item])
        else:
            resolved.append(item)
    return resolved


def register_tool_by_name(agent: Any, tool_name: str) -> None:
    """Register a single built-in tool by its name from the global registry."""
    from logicore.tools.registry import ToolRegistry

    temp = ToolRegistry(enabled_tools=[tool_name])
    if temp.schemas:
        agent.internal_tools.extend(temp.schemas)
        tool = temp.get_tool(tool_name)
        if tool:
            agent.tool_executor.register_custom_tool(
                tool_name,
                tool.run,
                description=getattr(tool, "description", ""),
                schema=getattr(tool, "schema", None),
            )


def load_plan_tools_only(agent: Any) -> None:
    """Load plan + task tools without skills or other internals."""
    from logicore.tasks import get_task_tools, get_task_tools_with_context
    from logicore.tools.registry import TOOL_CATEGORIES, ToolRegistry

    agent._ensure_task_manager()
    tools = (
        get_task_tools_with_context(agent._task_tool_context)
        if agent._task_tool_context else get_task_tools()
    )
    for tool in tools:
        agent.tool_executor.register_custom_tool(tool.name, tool.run)

    plan_names = TOOL_CATEGORIES["task"] + TOOL_CATEGORIES["plan"]
    existing_names = {
        t.get("function", {}).get("name") for t in agent.internal_tools
        if isinstance(t, dict)
    }
    temp = ToolRegistry(enabled_tools=[n for n in plan_names if n not in existing_names])
    agent.internal_tools.extend(temp.schemas)
    if not agent.supports_tools:
        agent.supports_tools = True
    agent._rebuild_system_prompt_with_tools()


def load_structural_tools(
    agent: Any,
    *,
    load_planning: bool = False,
    load_skills: bool = False,
    include_always_on: bool = False,
) -> None:
    """Register task/plan executors and optional planning/skill/always-on tools."""
    from logicore.tasks import get_task_tools, get_task_tools_with_context
    from logicore.tools.registry import ToolRegistry

    agent._ensure_task_manager()
    task_tools = (
        get_task_tools_with_context(agent._task_tool_context)
        if agent._task_tool_context else get_task_tools()
    )
    for tool in task_tools:
        agent.tool_executor.register_custom_tool(tool.name, tool.run)

    if load_planning:
        load_plan_tools_only(agent)

    if include_always_on:
        existing = {
            t.get("function", {}).get("name")
            for t in agent.internal_tools
            if isinstance(t, dict)
        }
        missing = [n for n in ALWAYS_ON_TOOLS if n not in existing]
        if missing:
            temp = ToolRegistry(enabled_tools=missing)
            agent.internal_tools.extend(temp.schemas)
            agent.supports_tools = True

    if load_skills:
        agent._load_default_skills()
        agent._load_workspace_skills()

    agent._rebuild_system_prompt_with_tools()


def load_default_tools(agent: Any) -> None:
    from logicore.tools import ALL_TOOL_SCHEMAS
    from logicore.tasks import get_task_tool_schemas, get_task_tools, get_task_tools_with_context

    agent._ensure_task_manager()
    tools = (
        get_task_tools_with_context(agent._task_tool_context)
        if agent._task_tool_context else get_task_tools()
    )
    for tool in tools:
        agent.tool_executor.register_custom_tool(tool.name, tool.run)
    loaded_names = {t.get("function", {}).get("name") for t in ALL_TOOL_SCHEMAS}
    task_schemas = get_task_tool_schemas()
    if not any(s.get("function", {}).get("name") in loaded_names for s in task_schemas):
        agent.internal_tools.extend(task_schemas)
    agent.internal_tools.extend(ALL_TOOL_SCHEMAS)
    agent.supports_tools = True
    agent._load_default_skills()
    agent._rebuild_system_prompt_with_tools()


def load_tools_preset(agent: Any, preset: str) -> None:
    if preset == "full":
        load_default_tools(agent)
        return
    if preset not in TOOL_PRESETS:
        return
    preset_tools = TOOL_PRESETS[preset]
    from logicore.tasks import get_task_tool_schemas, get_task_tools, get_task_tools_with_context
    from logicore.tools.registry import ToolRegistry

    agent._ensure_task_manager()
    tools = (
        get_task_tools_with_context(agent._task_tool_context)
        if agent._task_tool_context else get_task_tools()
    )
    for tool in tools:
        agent.tool_executor.register_custom_tool(tool.name, tool.run)
    temp_registry = ToolRegistry(enabled_tools=preset_tools)
    loaded_names = {t.get("function", {}).get("name") for t in temp_registry.schemas}
    task_schemas = get_task_tool_schemas()
    if not any(s.get("function", {}).get("name") in loaded_names for s in task_schemas):
        agent.internal_tools.extend(task_schemas)
    agent.internal_tools.extend(temp_registry.schemas)
    agent.supports_tools = True
    agent._load_default_skills_for_preset(preset)
    agent._rebuild_system_prompt_with_tools()


def add_custom_tool(
    agent: Any,
    schema: Dict[str, Any],
    executor: Callable,
    *,
    is_read_only: Optional[bool] = None,
    is_destructive: Optional[bool] = None,
    requires_approval: Optional[bool] = None,
) -> None:
    agent.internal_tools.append(schema)
    fn = schema.get("function") if isinstance(schema.get("function"), dict) else {}
    tool_name = fn.get("name")
    if tool_name:
        agent.tool_executor.register_custom_tool(
            tool_name,
            executor,
            description=str(fn.get("description") or getattr(executor, "__doc__", "") or ""),
            schema=schema,
            is_read_only=is_read_only,
            is_destructive=is_destructive,
            requires_approval=requires_approval,
        )
        agent.supports_tools = True
        agent._rebuild_system_prompt_with_tools()


def register_tool_from_function(agent: Any, func: Callable) -> None:
    name = func.__name__
    raw_doc = func.__doc__ or "No description provided."

    doc_lines = raw_doc.strip().split("\n")
    description_lines = []
    param_docs: Dict[str, str] = {}

    in_args_section = False
    for line in doc_lines:
        stripped = line.strip()
        sphinx_match = re.match(r":param\s+(\w+)\s*:(.*)", stripped)
        if sphinx_match:
            param_docs[sphinx_match.group(1)] = sphinx_match.group(2).strip()
            continue
        if stripped.lower() in ("args:", "arguments:", "parameters:", "params:"):
            in_args_section = True
            continue
        if stripped.lower().rstrip(":") in ("returns", "raises", "yields", "examples", "note", "notes"):
            in_args_section = False
            continue
        if in_args_section and stripped:
            arg_match = re.match(r"(\w+)\s*(?:\([^)]*\))?\s*:(.*)", stripped)
            if arg_match:
                param_docs[arg_match.group(1)] = arg_match.group(2).strip()
            continue
        if not in_args_section and stripped:
            description_lines.append(stripped)

    description = " ".join(description_lines) if description_lines else raw_doc.strip()

    sig = inspect.signature(func)
    type_hints = get_type_hints(func)

    parameters: Dict[str, Any] = {"type": "object", "properties": {}, "required": []}
    for param_name, param in sig.parameters.items():
        if param_name == "self":
            continue
        py_type = type_hints.get(param_name, str)
        json_type = "string"
        if py_type == int:
            json_type = "integer"
        elif py_type == float:
            json_type = "number"
        elif py_type == bool:
            json_type = "boolean"
        elif py_type == list:
            json_type = "array"
        elif py_type == dict:
            json_type = "object"
        pdesc = param_docs.get(param_name, f"The {param_name.replace('_', ' ')} value")
        parameters["properties"][param_name] = {"type": json_type, "description": pdesc}
        if param.default == inspect.Parameter.empty:
            parameters["required"].append(param_name)

    schema = {
        "type": "function",
        "function": {"name": name, "description": description.strip(), "parameters": parameters},
    }
    add_custom_tool(agent, schema, func)
