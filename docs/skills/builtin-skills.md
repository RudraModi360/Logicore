# Built-In Skills & On-Demand Loader (`LoadSkillTool` & `SkillLoader`)

Logicore V3 bundles **4 production-ready Office skills** under `logicore/skills/defaults/` indexed by `SKILL_INDEX.md`, along with `LoadSkillTool` (`load_skill`) for KV-cache-safe on-demand loading and `SkillLoader` for programmatic discovery, caching, and dependency graphs.

## Installation

The Skills runtime and `SKILL.md` discovery ship in the core package. To use the bundled Office helper scripts (`pypdf`, `python-docx`, `python-pptx`, `openpyxl`, `Pillow`), install the `tools` extra:

```bash
pip install logicore
pip install "logicore[tools]"
```

## Configuration Reference

### `LoadSkillTool` Constructor (`logicore/tools/skill_loader.py`)

| Parameter | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `skills_dir` | `str \| None` | `logicore/skills/defaults` | Primary fallback skills directory. |
| `skill_roots` | `list[str] \| None` | `None` | Additional ordered skill roots searched before defaults. |

At runtime, `LoadSkillTool._effective_roots()` merges `ToolContext.extras["skill_roots"]`, `self._skill_roots`, `self._skills_dir`, workspace `.agents/skills` variants, and built-in defaults via `discover_skill_roots(..., include_defaults=True, include_user_home=False)`.

### `SkillLoader` Core Methods (`logicore/skills/loader.py`)

| Method | Key Parameters | Description |
| :--- | :--- | :--- |
| `SkillLoader.load(skill_dir, use_cache=True, *, allow_script_execution=False)` | `skill_dir: str` | Parses `SKILL.md`, `examples/`, `templates/`, `validation_rules/`, and `scripts/` into a `Skill`. |
| `SkillLoader.discover(skills_dir, *, allow_script_execution=False)` | `skills_dir: str` | Scans a root directory for non-symlink subdirectories containing `SKILL.md`. |
| `SkillLoader.discover_workspace_skills(workspace_root)` | `workspace_root: str` | Scans `.agent/skills`, `_agent/skills`, `.agents/skills`, and `_agents/skills`. |
| `SkillLoader.load_skill_index(skills_dir, use_cache=True)` | `skills_dir: str` | Parses `SKILL_INDEX.md` (YAML, Markdown table, or bullet list format) into `List[SkillIndexEntry]`. |
| `SkillLoader.load_skill_by_index(skills_dir, skill_name, use_cache=True, *, allow_script_execution=False)` | `skill_name: str` | Resolves a skill path from `SKILL_INDEX.md` (or direct folder fallback) with traversal protection. |
| `SkillLoader.load_skills_batch(skills_dir, skill_names, ...)` | `skill_names: list[str]` | Loads multiple indexed skills in one pass. |
| `SkillLoader.discover_with_index(skills_dir)` | `skills_dir: str` | Returns `(index_entries, unindexed_full_skills)` for hybrid index-first discovery. |
| `SkillLoader.load_skill_graph(skills_dir, skill_names, use_cache=True)` | `skill_names: list[str]` | Loads requested skills + missing `requires` dependencies and returns `(resolved_skills, issues)`. |
| `SkillLoader.clear_cache()` / `get_cache_stats()` / `remove_from_cache(skill_dir)` | — | Manages class-level `_skill_cache` and `_index_cache`. |

### Environment Variables

The Skills loader defines no mandatory environment variables; roots are configured via `agent.configure_skills(skill_roots=[...])` and `workspace_root`.

## Configuration Parameters

### All 4 Built-In Default Skills (`logicore/skills/defaults/`)

| Skill ID | Triggers | Helper Script & Functions | Examples & Validation |
| :--- | :--- | :--- | :--- |
| **`word_operations`** | `word document`, `docx`, `.docx`, `report`, `proposal`, `letter`, `resume`, `template` | `scripts/doc_helper.py`: `create_document`, `add_paragraph`, `add_heading`, `add_table`, `read_document`, `get_document_info`, `replace_text`, `set_margins`, `add_image` | `examples/project_report.md`, `validation_rules/quality.md` |
| **`excel_operations`** | `excel`, `spreadsheet`, `xlsx`, `.xlsx`, `workbook`, `data analysis`, `csv`, `pivot table`, `chart` | `scripts/excel_helper.py`: `create_workbook`, `read_sheet`, `list_sheets`, `write_cells`, `format_cells`, `add_sheet`, `get_summary` | `examples/simple_sales.md`, `validation_rules/quality.md` |
| **`powerpoint_operations`** | `powerpoint`, `pptx`, `.pptx`, `presentation`, `slides`, `pitch deck`, `slide deck` | `scripts/ppt_helper.py`: `create_presentation`, `add_slide`, `read_slides`, `get_presentation_info`, `delete_slide`, `add_text_box`, `set_slide_background`, `duplicate_slide` | `examples/pitch_deck.md`, `validation_rules/quality.md` |
| **`pdf_operations`** | `pdf`, `.pdf`, `merge pdf`, `split pdf`, `extract text from pdf`, `watermark` | `scripts/pdf_helper.py`: `create_pdf_from_text`, `read_pdf`, `get_pdf_info`, `merge_pdfs`, `split_pdf`, `extract_pages`, `add_text_watermark`, `rotate_pages`, `remove_pages` | `examples/merge_research.md`, `validation_rules/quality.md` |

### `LoadSkillTool` Return Payload

Calling `load_skill(skill_name="excel_operations")` returns a `ToolResult`:
- `success`: `True`
- `content`: `# Skill: <name>\n\n<instructions>` plus an `## Artifacts (data only)` section listing up to `40` resolved safe artifact paths inside the skill directory.
- `meta`: `{"skill_name": ..., "skill_dir": ..., "artifacts": [...]}`

## Streaming / Sync vs. Async

- **`LoadSkillTool.run()` and all `SkillLoader` methods are synchronous**.
- Inside async agent runs and streaming sessions, `LoadSkillTool` is marked `is_read_only() -> True` and `is_concurrency_safe() -> True`, so `ToolExecutor` runs it on a daemon thread and `ParallelBatcher` can load multiple skills concurrently in a single turn without prompting for approval.

## Capabilities

| Capability | Status | Details |
| :--- | :--- | :--- |
| **On-Demand KV-Cache-Safe Loading** | Supported | `load_skill` injects instructions as a tool result without mutating the system prompt. |
| **Multi-Root Resolution with Override Precedence** | Supported | Workspace and custom roots shadow built-in defaults cleanly. |
| **Concurrent Multi-Skill Loading** | Supported | `LoadSkillTool.is_concurrency_safe() == True` allows parallel skill loads in one turn. |
| **In-Memory Skill & Index Caching** | Supported | `SkillLoader._skill_cache` (keyed by resolved path + `allow_script_execution`) and `_index_cache`. |
| **Loading Symlinked Skill Directories or Files** | Unsupported (blocked) | Rejected across `SkillLoader`, `LoadSkillTool`, and `discover_skill_roots()` for security. |
| **Automatic Execution of Skill Scripts on Load** | Unsupported (disabled by default) | `allow_script_execution=False` by default; must be opted in explicitly and pass `_validate_ast_safety()`. |

## Usage Recipes

### Loading and Inspecting a Built-In Skill Programmatically

```python
from pathlib import Path
from logicore.skills.loader import SkillLoader

defaults_dir = str(Path("logicore/skills/defaults"))
skill = SkillLoader.load_skill_by_index(defaults_dir, "pdf_operations")

print("Skill:", skill.name, "v" + skill.version)
print("Capabilities:", [c.name for c in skill.get_capabilities()])
print(skill.build_validation_checklist())
```

### Resolving a Skill Dependency Graph

```python
from logicore.skills.loader import SkillLoader

resolved, issues = SkillLoader.load_skill_graph(
    "./team_skills",
    ["quarterly_report_workflow"],
)
print("Load order:", [s.name for s in resolved])
if issues:
    print("Dependency/conflict issues:", issues)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **`Skill '<name>' not found. Available skills: ...`** | Directory lacks `SKILL.md` (or `skill.md` / `Skill.md`), is a symlink, or its root was not passed to `configure_skills(skill_roots=[...])`. | Verify the directory is a real folder (not a symlink) containing `SKILL.md` under a registered root. |
| **`Invalid skill name ... Provide a single skill ID without path separators or '..'`** | Caller passed a nested path or traversal string to `load_skill`. | Pass only the skill directory ID (e.g., `"excel_operations"`). |
| **Stale `SKILL.md` edits not reflected after editing on disk** | `SkillLoader._skill_cache` cached the previous parse. | Call `SkillLoader.clear_cache()` or pass `use_cache=False`. |
| **`Blocked skill file <script>.py: contains dangerous AST patterns`** | Script imported a restricted module (e.g., `os`, `subprocess`, `pathlib`) while `allow_script_execution=True`. | Keep scripts as data/CLI helpers (`allow_script_execution=False`) invoked via approved `bash`, or remove restricted imports. |
