"""SkillManager: skill root discovery, prompt-injection-safe prompt section building,
and skill registration/lifecycle helpers extracted from ``Agent`` for modularity.
"""

from __future__ import annotations

import logging
import os
import pathlib
from typing import Any, Dict, List

from logicore.skills import Skill, SkillLoader

logger = logging.getLogger(__name__)


def get_skill_roots(agent: Any) -> List[str]:
    """Return ordered, deduplicated skill roots (workspace, custom, home, defaults)."""
    from logicore.skills.installer import discover_skill_roots
    return discover_skill_roots(
        workspace_root=getattr(agent, "workspace_root", None),
        extra_roots=getattr(agent, "_extra_skill_roots", None),
        include_defaults=True,
        include_user_home=True,
    )


def build_skills_prompt_section(agent: Any) -> str:
    """Build a generic, prompt-injection-safe skills index for the system prompt."""
    from logicore.skills.installer import format_skills_prompt_lines

    records: List[Dict[str, str]] = []
    seen_ids: set[str] = set()
    for skill in (agent.skills or []):
        if not getattr(skill, "is_enabled", True):
            continue
        sid = getattr(skill, "name", "") or ""
        if not sid or sid in seen_ids:
            continue
        seen_ids.add(sid)
        records.append({
            "id": sid,
            "name": getattr(getattr(skill, "metadata", None), "name", sid) or sid,
            "description": getattr(skill, "description", "") or "",
        })

    if not records:
        return ""
    body = format_skills_prompt_lines(records)
    return f"\n\n## Skills\n{body}\n"


def load_default_skills(agent: Any) -> None:
    """Load skill metadata across registered roots. Tools are registered on-demand via load_skill."""
    if not hasattr(agent, "_skill_index_entries"):
        agent._skill_index_entries = {}
    for root_dir in get_skill_roots(agent):
        if not os.path.isdir(root_dir):
            continue
        index_entries, direct_skills = SkillLoader.discover_with_index(root_dir)
        for skill in direct_skills:
            agent._skill_index_entries.setdefault(skill.name, (root_dir, None))
            register_skill_metadata(agent, skill)
        for entry in index_entries:
            agent._skill_index_entries.setdefault(entry.name, (root_dir, entry))
            skill = SkillLoader.load_skill_by_index(root_dir, entry.name)
            if skill:
                register_skill_metadata(agent, skill)


def load_workspace_skills(agent: Any) -> None:
    """Auto-discover skills from workspace and home directories."""
    search_paths = []
    if agent.workspace_root:
        ws = pathlib.Path(agent.workspace_root)
        for sub in (".agents/skills", "_agents/skills", ".agent/skills", "_agent/skills"):
            search_paths.append(ws / sub)
    home = pathlib.Path.home()
    for sub in (".agents/skills", "_agents/skills"):
        search_paths.append(home / sub)

    loaded_names = {s.name for s in agent.skills}
    for skill_dir in search_paths:
        if skill_dir.exists():
            discovered = SkillLoader.discover(str(skill_dir))
            for skill in discovered:
                if skill.name not in loaded_names:
                    register_skill(agent, skill)
                    loaded_names.add(skill.name)


def load_default_skills_for_preset(agent: Any, preset: str) -> None:
    if preset in {"minimal", "lightweight"}:
        return
    load_default_skills(agent)


def load_skills(agent: Any, skills: list) -> None:
    defaults_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "skills",
        "defaults",
    )
    for item in skills:
        if isinstance(item, Skill):
            register_skill(agent, item)
        elif isinstance(item, str):
            if any(s.name == item for s in agent.skills):
                continue
            skill = None
            # Check explicit extra skill roots first so user-provided roots win
            for root_dir in (getattr(agent, "_extra_skill_roots", None) or []):
                candidate = os.path.join(root_dir, item)
                if os.path.isdir(candidate):
                    skill = SkillLoader.load(candidate)
                    if skill:
                        break
            if not skill:
                skill_path = os.path.join(defaults_dir, item)
                skill = SkillLoader.load(skill_path)
            if not skill and hasattr(agent, "_skill_index_entries") and item in agent._skill_index_entries:
                skill_dir, _entry = agent._skill_index_entries[item]
                skill = SkillLoader.load_skill_by_index(skill_dir, item)
            if not skill and agent.workspace_root:
                ws_skills = SkillLoader.discover_workspace_skills(agent.workspace_root)
                for ws_skill in ws_skills:
                    if ws_skill.name.lower() == item.lower():
                        skill = ws_skill
                        break
            if skill:
                register_skill(agent, skill)
    if agent.skills:
        agent._rebuild_system_prompt_with_tools()


def unload_skill(agent: Any, skill_name: str) -> bool:
    skill_to_remove = next((s for s in agent.skills if s.name == skill_name), None)
    if not skill_to_remove:
        return False
    skill_tool_names = {
        cap.name for cap in skill_to_remove.get_registered_capabilities()
        if cap.schema
    }
    agent.internal_tools = [
        t for t in agent.internal_tools
        if t.get("function", {}).get("name") not in skill_tool_names
    ]
    for tool_name in skill_tool_names:
        agent.tool_executor.unregister_skill_tool(tool_name)
    agent.skills.remove(skill_to_remove)
    agent._rebuild_system_prompt_with_tools()
    return True


def enable_skill(agent: Any, skill_name: str) -> bool:
    for skill in agent.skills:
        if skill.name == skill_name:
            skill.enable()
            agent._rebuild_system_prompt_with_tools()
            return True
    return False


def disable_skill(agent: Any, skill_name: str) -> bool:
    for skill in agent.skills:
        if skill.name == skill_name:
            skill.disable()
            agent._rebuild_system_prompt_with_tools()
            return True
    return False


def load_skill_from_index(agent: Any, skill_name: str) -> bool:
    if not hasattr(agent, "_skill_index_entries") or skill_name not in agent._skill_index_entries:
        return False
    skills_dir, _entry = agent._skill_index_entries[skill_name]
    skill = SkillLoader.load_skill_by_index(skills_dir, skill_name)
    if skill:
        register_skill(agent, skill)
        agent._rebuild_system_prompt_with_tools()
        return True
    return False


def list_available_skills(agent: Any) -> List[Dict[str, Any]]:
    result = []
    for skill in agent.skills:
        result.append({
            "name": skill.name,
            "description": skill.description,
            "status": "loaded",
            "capabilities": len(skill.capabilities),
            "examples": len(skill.examples),
            "templates": len(skill.templates),
            "validation_rules": len(skill.validation_rules),
            "enabled": skill.is_enabled,
        })
    if hasattr(agent, "_skill_index_entries"):
        loaded_names = {s.name for s in agent.skills}
        for name, (_skills_dir, entry) in agent._skill_index_entries.items():
            if name not in loaded_names and entry is not None:
                result.append({
                    "name": entry.name,
                    "description": entry.description,
                    "status": "indexed",
                    "trigger": entry.trigger,
                    "cost_tier": entry.cost_tier,
                })
    return result


def register_skill(agent: Any, skill: Skill) -> None:
    """Register a skill and its tool capabilities."""
    if any(s.name == skill.name for s in agent.skills):
        return
    agent.skills.append(skill)
    register_skill_tools(agent, skill)


def register_skill_metadata(agent: Any, skill: Skill) -> None:
    """Register a skill for metadata only (no tool registration)."""
    if any(s.name == skill.name for s in agent.skills):
        return
    agent.skills.append(skill)


def register_skill_tools(agent: Any, skill: Skill) -> None:
    """Register a skill's tool capabilities with the agent."""
    if skill.name in agent._skill_tools_registered:
        return
    agent._skill_tools_registered.add(skill.name)
    for cap in skill.get_registered_capabilities():
        if cap.schema:
            schema = dict(cap.schema)
            func = schema.get("function", {})
            func["x-origin"] = f"skill:{skill.name}"
            func["x-capability-type"] = cap.cap_type.value
            func["x-complexity"] = cap.complexity
            if cap.alternatives:
                func["x-alternatives"] = cap.alternatives

            tool_name = func.get("name")
            existing_names = {
                t.get("function", {}).get("name") for t in agent.internal_tools
                if isinstance(t, dict)
            }
            if tool_name in existing_names:
                logger.warning(f"Tool naming conflict: skill '{skill.name}' registers '{tool_name}' — skipping")
                continue
            agent.internal_tools.append(schema)
            if cap.executor:
                agent.tool_executor.register_skill_tool(tool_name, cap.executor)

    if skill.has_capabilities():
        agent.supports_tools = True
