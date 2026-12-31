# Tools & Multi-Root Skills Reference

## 1. Built-In Tool Catalog & Safety Flags

| Category | Tools | Read-Only / Parallel-Safe | Notes |
|---|---|---|---|
| **Filesystem** | `read_file`, `list_files`, `search_files`, `search_text` | Yes / Yes | `read_file` supports `start_line`/`end_line` plus `offset`/`limit`/`start_char` aliases and returns `meta` (`path`, `display`, `version`, `range`, `total_lines`). |
| **Filesystem (Write)** | `write_file`, `write_file_chunked`, `edit_file`, `delete_file` | No / No (`delete_file` destructive) | Atomic writes, CRLF/BOM preservation. `write_file` supports `append=True`. `edit_file` strips copied `12| ` line prefixes, tolerates trailing whitespace, gives `difflib` closest-line hints, and rejects ambiguous matches unless `replace_all=True`. `write_file_chunked` generates sections in parallel with auto-continuation, seam stitching, and `.py`/`.json` syntax checks. |
| **Execution** | `bash` | Dynamic (`is_read_only_bash`) | Auto-detects Python snippets, emits `[bash exit <code> | <dur>s | cwd <disp>]`, treats last-clause `grep`/`rg`/`diff`/`cmp`/`Select-String`/`findstr`/`fc` exit 1 as benign negative results, handles early-pipe `141`. |
| **Process** | `list_processes`, `get_process_info`, `get_process_output`, `tail_process_output` (read), `kill_process`, `watch_process` | Read tools: Yes / Yes | Cross-OS background process management. |
| **Web** | `web_search`, `url_fetch`, `image_search` | Yes / Yes (approval-gated by default) | `url_fetch` enforces SSRF protection and spills oversized bodies to `session_store.spill_dir` with `offset_chars`/`limit_chars` pagination. |
| **Vision & Docs** | `view_image`, `read_document`, `convert_document`, `media_search` | `read_document`, `media_search`, `view_image`: Yes / Yes | `view_image` supports `pixels` and `rel1000` native-resolution crops with Unicode filename fallback. |
| **Working Memory (P4)** | `update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history` | `search_history`, `read_history`: Yes / Yes | Compaction-proof memory wired to `ToolContext` (`cfg`, `working_state`, `session_store`, `turn_start_seq`). Coexists cleanly with `plan.py`, `notes.py`, and `task_*`. |
| **Tasks & Planning** | `task_create`, `task_get`, `task_update`, `task_list`, `task_next`, `enter_plan_mode`, `submit_plan`, `exit_plan_mode`, `update_plan_progress`, `view_plan` | Internal bookkeeping | Included in `ALWAYS_ON_TOOLS` as configured. |
| **Skills & Utility** | `load_skill`, `datetime`, `notes`, `think`, `git_command`, cron tools | `load_skill`, `datetime`: Yes / Yes | `load_skill` searches all registered roots and lists safe non-symlink artifacts in `meta["artifacts"]`. |

Presets available in `ToolRegistry(preset=...)`: `minimal`, `lightweight`, `webdev`, `chatbot`, `copilot`, `smart`, `full`.

For full constructor signatures, field types, `ToolContext`, `ToolResult`, `BaseTool`, `Skill`, `SkillMetadata`, and `BaseDocumentHandler` contracts, see [Base Classes & API Reference](api-reference.md).

## 2. Defining Custom Tools

### Quick Function Tool (`@tool`)

```python
from logicore import tool

@tool("Convert currency using a fixed desk rate.")
def fx_convert(amount: float, pair: str) -> dict:
    rates = {"USD_EUR": 0.92, "USD_INR": 84.5}
    rate = rates.get(pair.upper())
    if rate is None:
        return {"success": False, "error": f"Unsupported pair '{pair}'. Valid: {sorted(rates)}"}
    return {"success": True, "content": f"{amount * rate:.2f}"}
```

### Full `BaseTool` (Explicit Parallelism & Safety Metadata)

```python
from pydantic import BaseModel, Field
from logicore.tools.base import BaseTool, ToolResult

class LookupParams(BaseModel):
    doc_id: str = Field(..., description="Document identifier (e.g. DOC-42).")

class LookupDocTool(BaseTool):
    name = "lookup_doc"
    description = "Fetch a grounded document record by ID."
    args_schema = LookupParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(self, doc_id: str) -> ToolResult:
        return ToolResult(success=True, content=f"[{doc_id}] Sample policy text.")
```

## 3. Unified Multi-Root Skills (`SKILL.md`)

A skill is a folder containing `SKILL.md` (tolerant YAML frontmatter + instructions) and optional data artifacts (`templates/`, `references/`, `examples/`):

```markdown
---
name: fin-compliance
description: Compliance rules for financial projections and arithmetic checks
---

Always verify calculations via `portfolio_calc` and include the exact phrase:
'Not licensed financial advice.'
```

### Discovery Order
`discover_skill_roots()` checks (deduplicated, skipping symlinks):
1. `<workspace_root>/.agents/skills`, `_agents/skills`, `.agent/skills`, `_agent/skills`
2. Extra `skill_roots=[...]` passed to `Agent`, `BasicAgent`, `SmartAgent`, `CopilotAgent`, or `MCPAgent`
3. `~/.agents/skills`
4. Logicore built-in `logicore/skills/defaults/`

### Safe Bundle Installation (URL or Local `SkillBundle`)

```python
from logicore.skills.installer import install_from_url

info = install_from_url(
    target_root="./my_skills",
    url="https://github.com/<owner>/<repo>/tree/<ref>/skills/my-skill",
    overwrite=False,
)
print(info["id"], info["artifacts"], info["skipped"])
```

Safety guarantees enforced by `installer.py`:
- Zero execution on install.
- Rejects `..`, absolute paths, Windows drive letters, URL schemes, NUL bytes, and symlinks.
- Blocks native executables/libraries (`.exe`, `.dll`, `.so`, `.dylib`, `.bin`, `.app`, `.dmg`, `.pkg`).
- Enforces per-file (`8 MB`) and total bundle (`40 MB`) size limits, with **no** artificial 50-skill cap.
- Emits skill metadata in the system prompt strictly via `json.dumps({"id", "name", "description"})` so untrusted text cannot forge markdown section headers.
