# Multi-Root Skills Architecture

Logicore V3 treats skills as **Capability Packages** structured into three decoupled layers so the LLM retains full reasoning control while instructions, templates, and optional scripts stay modular and auditable.

## Three-Layer Capability Package Model

```text
skill_dir/
├── SKILL.md                  ──► Knowledge Layer: YAML frontmatter (SkillMetadata) + instructions
├── examples/                 ──► Knowledge Layer: Reference workflows (.md, .txt, .py, .json)
├── templates/                ──► Knowledge Layer: Reusable document/code templates
├── validation_rules/         ──► Knowledge Layer: Quality checklists (build_validation_checklist())
└── scripts/                  ──► Execution Layer: Optional helper scripts (.py, .js, .mjs)
                                  (metadata-only by default; opt-in allow_script_execution=True)
```

1. **Knowledge Layer** — Domain guidance, gotchas, examples, templates, and validation rules parsed into `Skill`.
2. **Cognitive Layer** — The LLM inspects the compact skill index and decides when to call `load_skill(skill_name=...)`. Skills never force execution.
3. **Execution Layer** — Optional `Capability` entries (`CapabilityType.SCRIPT`, `TOOL`, `MCP`, `WORKFLOW`, `TEMPLATE`). By default, scripts remain inert files referenced as data artifacts.

## Multi-Root Discovery & Precedence (`discover_skill_roots`)

When locating a skill by ID, Logicore searches deduplicated realpath roots in strict precedence order (skipping symlinks and non-existent paths):

```text
1. Workspace roots (when workspace_root is set):
     <workspace>/.agents/skills
     <workspace>/_agents/skills
     <workspace>/.agent/skills
     <workspace>/_agent/skills
2. Explicit extra_roots (agent.configure_skills(skill_roots=[...]) / ToolContext.extras["skill_roots"])
3. User home root (~/.agents/skills when include_user_home=True)
4. Built-in defaults (logicore/skills/defaults/)
```

Because workspace and custom roots precede defaults, a team can override a built-in skill locally simply by placing a skill with the same directory name in `.agents/skills/`.

## KV-Cache-Safe Two-Tier Lazy Loading

Loading every `SKILL.md` into the system prompt wastes thousands of tokens and risks prompt injection when skills come from third-party repos. Logicore uses a two-tier flow:

```text
Startup / Prompt Build
  └─ format_skills_prompt_lines(skills)
       └─ Emits JSON-quoted {"id", "name", "description"} lines marked as untrusted data
          (zero header injection; fixed compact prompt prefix)
  │
  ▼ (Only when task matches a skill)
Agent calls load_skill(skill_name="<id>")   [SAFE_TOOLS, read-only, concurrency-safe]
  ├─ Validates clean single-segment ID via safe_relpath() (no "/", "..", or null bytes)
  ├─ Searches _effective_roots() (direct <root>/<id>/SKILL.md, then SKILL_INDEX.md fallback)
  ├─ Verifies realpath stays inside root (os.path.commonpath) and rejects symlinks
  ├─ Strips YAML frontmatter via parse_frontmatter()
  └─ Returns ToolResult(content=instructions + up to 40 safe artifact paths,
                        meta={"skill_name", "skill_dir", "artifacts"})
```

Because `load_skill` returns instructions inside a standard tool result message rather than rewriting the system prompt, the provider's tokenized system-prompt **KV cache remains intact**.

## Security Boundaries

- **Prompt-Injection Defense**: `format_skills_prompt_lines()` serializes every skill's `id`, `name`, and `description` with `json.dumps(..., ensure_ascii=False)` and truncates lengths (`128` / `128` / `512` chars).
- **No Implicit Code Execution**: `SkillLoader.load(..., allow_script_execution=False)` registers `scripts/*.py` as metadata-only `CapabilityType.SCRIPT` entries. Even when `allow_script_execution=True` is passed explicitly, `_validate_ast_safety()` blocks dangerous calls (`exec`, `eval`, `compile`, `__import__`, `getattr`, `setattr`, `delattr`, `open`), dangerous modules (`subprocess`, `sys`, `shutil`, `importlib`, `socket`, `pickle`, `multiprocessing`, `os`, `builtins`, `runpy`, `ctypes`, `urllib`, `requests`, `http`, `pathlib`), dangerous attributes (`__subclasses__`, `__globals__`, `system`, `popen`, `Popen`), and dunder names.
- **Symlink & Path-Traversal Defense**: `safe_relpath()`, `_is_within_dir()`, `list_safe_artifacts()`, and `install_bundle_to_dir()` reject symlinks, absolute paths, Windows drive prefixes, null bytes, and `..` segments.
- **Untrusted Remote Bundle Controls**: `fetch_bundle()` and `install_from_url()` enforce SSRF checks (`_validate_url_safety`), disable HTTP redirects (`allow_redirects=False`), block native binaries (`BLOCKED_SUFFIXES`), enforce `ALLOWED_SUFFIXES`, cap bundle size (`200` files, `8 MiB` per file, `40 MiB` total), and write atomically via `atomic_write_bytes()`.

## Supported Subsystems

| Subsystem | Module Path | Specification |
| :--- | :--- | :--- |
| **Built-In Office Skills & `LoadSkillTool`** | `logicore/skills/defaults/`, `logicore/tools/skill_loader.py`, `logicore/skills/loader.py` | [Built-In Skills](./builtin-skills.md) |
| **Skill Data Models, Authoring & URL Installer** | `logicore/skills/base.py`, `logicore/skills/installer.py`, `logicore/skills/_build_index.py` | [Authoring & Installing](./authoring-and-installing.md) |
