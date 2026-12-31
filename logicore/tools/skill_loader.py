"""Load Skill Tool — unified multi-root on-demand skill instruction loading.

Searches all registered skill roots (workspace ``.agents/skills`` etc., custom
``skill_roots``, user home ``~/.agents/skills``, and Logicore defaults), validates
paths against traversal/symlinks, strips YAML frontmatter, and lists safe
artifact files in ``meta``. Never hardcodes document-specific wording.
"""

from __future__ import annotations
import logging
logger = logging.getLogger(__name__)

import os
from pathlib import Path
from typing import Dict, List, Optional
from pydantic import BaseModel, Field

from .base import BaseTool, ToolResult, get_tool_context
from logicore.skills.installer import (
    SKILL_FILENAMES,
    discover_skill_roots,
    list_safe_artifacts,
    parse_frontmatter,
    safe_relpath,
)


class LoadSkillParams(BaseModel):
    skill_name: str = Field(
        ...,
        description=(
            "Name or ID of the skill to load from the available skill index."
        ),
    )


class LoadSkillTool(BaseTool):
    name = "load_skill"
    description = (
        "Load a skill's full instructions and artifact manifest into context. "
        "Call this when a task matches a skill in the available skills index."
    )
    args_schema = LoadSkillParams

    def __init__(self, skills_dir: str = None, skill_roots: Optional[List[str]] = None):
        defaults_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "skills", "defaults",
        )
        self._skills_dir = skills_dir or defaults_dir
        self._skill_roots: List[str] = list(skill_roots) if skill_roots else []

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def _effective_roots(self) -> List[str]:
        tctx = get_tool_context()
        ctx_roots = []
        ws_root = None
        if tctx is not None:
            ws_root = tctx.workspace_root
            if isinstance(tctx.extras, dict):
                raw = tctx.extras.get("skill_roots")
                if raw:
                    ctx_roots = [str(r) for r in raw if r]
        ordered = []
        if ctx_roots:
            ordered.extend(ctx_roots)
        if self._skill_roots:
            ordered.extend(self._skill_roots)
        if self._skills_dir:
            ordered.append(self._skills_dir)
        return discover_skill_roots(
            workspace_root=ws_root,
            extra_roots=ordered,
            include_defaults=True,
            include_user_home=False,  # explicit roots or agent._get_skill_roots opt in
        )

    @staticmethod
    def _find_skill_in_root(root: str, clean_name: str) -> Optional[Path]:
        root_path = Path(root)
        if not root_path.is_dir() or root_path.is_symlink():
            return None
        real_root = os.path.realpath(str(root_path))

        # Direct directory match
        candidate_dir = root_path / clean_name
        if candidate_dir.is_dir() and not candidate_dir.is_symlink():
            real_dir = os.path.realpath(str(candidate_dir))
            try:
                if os.path.commonpath([real_dir, real_root]) == real_root:
                    for fn in SKILL_FILENAMES:
                        sf = candidate_dir / fn
                        if sf.is_file() and not sf.is_symlink():
                            return sf
            except (ValueError, OSError):
                return None

        # Index fallback (SKILL_INDEX.md)
        index_path = root_path / "SKILL_INDEX.md"
        if index_path.is_file() and not index_path.is_symlink():
            try:
                from logicore.skills.loader import SkillLoader
                entries = SkillLoader.load_skill_index(root)
                for entry in entries:
                    if entry.name == clean_name:
                        rel_entry = safe_relpath(entry.path)
                        if not rel_entry:
                            continue
                        ep = root_path / rel_entry
                        if ep.is_symlink():
                            continue
                        try:
                            real_ep = os.path.realpath(str(ep))
                            real_root = os.path.realpath(str(root_path))
                            if os.path.commonpath([real_ep, real_root]) != real_root:
                                continue
                        except (ValueError, OSError):
                            continue
                        if ep.is_dir():
                            for fn in SKILL_FILENAMES:
                                sf = ep / fn
                                if sf.is_file() and not sf.is_symlink():
                                    return sf
                        elif ep.is_file() and not ep.is_symlink():
                            return ep
            except Exception:
                logger.debug("Ignored exception in logicore/tools/skill_loader.py:%d", 130, exc_info=True)
        return None

    @staticmethod
    def _collect_available(roots: List[str]) -> List[str]:
        found: set[str] = set()
        for root in roots:
            rp = Path(root)
            if not rp.is_dir() or rp.is_symlink():
                continue
            for entry in rp.iterdir():
                if not entry.is_dir() or entry.is_symlink():
                    continue
                if any((entry / fn).is_file() and not (entry / fn).is_symlink() for fn in SKILL_FILENAMES):
                    found.add(entry.name)
        return sorted(found)

    def run(self, skill_name: str) -> ToolResult:
        raw_name = str(skill_name or "").strip()
        clean_name = safe_relpath(raw_name)
        if not clean_name or "/" in clean_name:
            return ToolResult(
                success=False,
                error=f"Invalid skill name {raw_name!r}. Provide a single skill ID without path separators or '..'.",
            )

        roots = self._effective_roots()
        skill_file: Optional[Path] = None
        for root in roots:
            hit = self._find_skill_in_root(root, clean_name)
            if hit is not None:
                skill_file = hit
                break

        if skill_file is None:
            available = self._collect_available(roots)
            return ToolResult(
                success=False,
                error=f"Skill '{clean_name}' not found. Available skills: {', '.join(available) or '(none)'}",
            )

        try:
            content = skill_file.read_text(encoding="utf-8")
            meta_fm, instructions = parse_frontmatter(content)
            skill_dir = skill_file.parent
            artifacts = list_safe_artifacts(skill_dir)
            body = f"# Skill: {meta_fm.get('name') or clean_name}\n\n{instructions.strip()}"
            if artifacts:
                body += "\n\n## Artifacts (data only)\n" + "\n".join(
                    f"- {os.path.join(str(skill_dir), rel)}" for rel in artifacts[:40]
                )
            return ToolResult(
                success=True,
                content=body,
                meta={
                    "skill_name": clean_name,
                    "skill_dir": str(skill_dir),
                    "artifacts": artifacts,
                },
            )
        except Exception as e:
            return ToolResult(success=False, error=f"Failed to load skill '{clean_name}': {e}")
