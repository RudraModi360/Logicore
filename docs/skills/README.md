# Multi-Root Skills System

Logicore V3 packages domain expertise, workflows, templates, validation checklists, and optional scripts into portable **`SKILL.md` Capability Packages**. Skills are discovered across multiple roots (workspace, custom directories, user home, and built-in defaults) and loaded **on demand** via `load_skill` so your system prompt stays compact and KV-cache friendly.

- **Two-Tier Lazy Loading (`SKILL_INDEX.md` + `LoadSkillTool`)** — Only a compact, JSON-quoted index of available skills is exposed upfront (preventing prompt injection from untrusted metadata). Full instructions and artifact paths load on demand when the agent calls `load_skill(skill_name=...)`.
- **4 Built-In Office Skills (`logicore/skills/defaults/`)** — Production-ready capability packages for Word (`word_operations`), Excel (`excel_operations`), PowerPoint (`powerpoint_operations`), and PDF (`pdf_operations`) complete with helper scripts, examples, and quality checklists.
- **Security-First Loader & Remote Installer (`SkillLoader` & `installer.py`)** — Rejects symlinks and path traversal, disables in-process Python script execution by default (`allow_script_execution=False`), enforces AST safety checks when opted in, and installs remote GitHub/web skill bundles with strict size, suffix, redirect, and SSRF guards.

## Supported Subsystems

| Subsystem | Primary Entry Point | Default Security Posture | Sync / Async | Spec |
| :--- | :--- | :--- | :--- | :--- |
| **Built-In Skills & On-Demand Loader** | `LoadSkillTool` (`load_skill`), `SkillLoader`, `SKILL_INDEX.md` | Read-only, concurrency-safe; `allow_script_execution=False`; symlinks rejected | Sync (`LoadSkillTool.run()` dispatched on daemon thread by `ToolExecutor`) | [Built-In Skills](./builtin-skills.md) |
| **Authoring, Graphs & Remote Installer** | `Skill`, `SkillMetadata`, `install_from_url()`, `discover_skill_roots()` | Zero-exec on install; allow-listed suffixes; SSRF + no-redirect + 40 MiB cap | Sync Python API | [Authoring & Installing](./authoring-and-installing.md) |

## Architecture

- **[Skills Architecture](./architecture.md)** — Three-layer capability package model (Knowledge / Cognitive / Execution), multi-root precedence, KV-cache-safe JSON-quoted prompt indexing, AST safety validator, and remote bundle security pipeline.

## Subsystem Specifications

- **[Built-In Skills](./builtin-skills.md)** — All 4 default Office skills (`word_operations`, `excel_operations`, `powerpoint_operations`, `pdf_operations`), their bundled helper scripts, `LoadSkillTool`, and `SkillLoader` caching & discovery methods.
- **[Authoring & Installing](./authoring-and-installing.md)** — `SKILL.md` directory structure, `SkillMetadata` frontmatter fields, `Capability` / `CapabilityType`, `build_skill_index()`, `load_skill_graph()` dependency resolution, and `install_from_url()` / `fetch_bundle()` safety rules.

## Quick Start: Multi-Root Skills with `Agent`

```python
import asyncio
from logicore import Agent

async def main():
    agent = (
        Agent(provider="openai", model="gpt-4o-mini")
        .configure_tools(tool_preset="smart")
        .configure_permissions(workspace_root="./my-project")
        .configure_skills(skill_roots=["./team_skills"])
    )

    # The agent discovers workspace, custom, and built-in skills via the compact index
    # and calls load_skill(skill_name="excel_operations") on demand.
    print(await agent.chat("Create a quarterly sales Excel workbook with summary charts."))

asyncio.run(main())
```

## Configuration Summary

| Control Surface | How to Configure | Effect |
| :--- | :--- | :--- |
| **Custom skill roots** | `agent.configure_skills(skill_roots=["./team_skills"])` | Adds custom directories ahead of built-in defaults in `discover_skill_roots()`. |
| **Workspace auto-discovery** | `agent.configure_permissions(workspace_root="./repo")` | Automatically scans `.agents/skills`, `_agents/skills`, `.agent/skills`, and `_agent/skills`. |
| **Install remote skill bundle** | `install_from_url("./.agents/skills", url, overwrite=False)` | Downloads and validates a GitHub or web `SKILL.md` bundle with zero code execution. |
| **Rebuild `SKILL_INDEX.md`** | `SkillLoader.build_skill_index("./team_skills")` | Auto-generates a YAML `SKILL_INDEX.md` from all `*/SKILL.md` directories. |

## Related Documentation

- **[Tools, Approvals & Parallelism](../tools/README.md)** — `load_skill` is registered in `SAFE_TOOLS` and `ALWAYS_ON_TOOLS` as read-only and concurrency-safe.
- **[Model Context Protocol (MCP)](../mcp/README.md)** — Combine `SKILL.md` workflow guidance with external MCP tool servers.
- **[Agents, Variants & Plugins](../agents/README.md)** — How `Agent.configure_skills()` wires skill roots into `ToolContext.extras["skill_roots"]`.
