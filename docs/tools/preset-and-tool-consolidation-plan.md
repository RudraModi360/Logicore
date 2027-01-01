# Logicore Tool Consolidation, Unified Planning, Preset Mapping & Verification Plan

**Status:** Draft Specification (Pre-Implementation Review)  
**Scope:** Agent variants (`Agent`, `BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent`), `logicore/tools/`, `logicore/tasks/`, `logicore/runtime/planner/`, `logicore/agent/tool_registrar.py`, `logicore/agent/chat_orchestrator.py`, runtime guardrails, prompts, docs, and test suite.  
**Goal:** Eliminate redundant/orphaned tools, unify three competing planning/task systems into a single compaction-proof working-memory architecture, make `TOOL_PRESETS` the single source of truth, align every agent's default preset with its product intent, and verify the entire contract with automated tests.

---

## 1. Product Intent of All Five Agents

Logicore provides one clean, customizable base class and four opinionated agent variants built on top of it:

### 1.1 `Agent` (Base Class — `logicore/agent/base.py`)
- **Intent:** Maximum flexibility and composability for developers building domain-specific agents (custom RAG pipelines, specialized workflows, proprietary tool integrations).
- **Default Tool Policy:** **Zero hidden tools** (`internal_tools = []`, `supports_tools = False`). Developers explicitly opt in via `.configure_tools(tools=[...])`, `.configure_tools(tool_preset="...")`, `.configure_skills(...)`, or `.use(plugin)`.
- **Why:** Prevents unexpected prompt bloat, unwanted file/shell access, or tool-name collisions in custom production agents.

### 1.2 `BasicAgent` (Lightweight QA & Chatbot — `logicore/agent/variants/basic.py`)
- **Intent:** Fast, lightweight conversational Q&A chatbot with live web lookup and current time awareness—strictly for answering questions, not for executing system, file, or multi-step engineering jobs.
- **Default Tool Policy (`"chatbot"` preset):** Only `web_search`, `url_fetch`, `datetime` (when no custom `tools=[...]` are supplied). No filesystem, no `bash`, no planning/task tools, no working-memory overhead, no default skills.
- **Custom Tools Behavior:** When the user passes custom `tools=[...]`, only those custom tools are loaded (no `"chatbot"` preset injected).

### 1.3 `SmartAgent` (General Autonomous Assistant — `logicore/agent/variants/smart.py`)
- **Intent:** Replicate the capabilities of a modern general-purpose autonomous assistant (Claude / ChatGPT / Gemini style)—capable of research, shell execution, code/document creation, file edits, image inspection, skill loading, and long-horizon work across context compaction.
- **Default Tool Policy (`"smart"` preset):** Orthogonal core set covering Filesystem (`read_file`, `write_file`, `edit_file`, `list_files`, `search_files`, `search_text`), Execution (`bash`), Web (`web_search`, `url_fetch`), Vision (`view_image`), Unified Compaction-Proof Planning & Working Memory (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`), and Skills (`load_skill`).
- **Optional Decision Flag:** `read_document` (keep in `"smart"` only if approval-free PDF/DOCX/XLSX reading is desired without invoking `bash`; otherwise remove and let `bash`/skills handle document extraction).

### 1.4 `CopilotAgent` (Codebase & Software Engineering Specialist — `logicore/agent/variants/copilot.py`)
- **Intent:** Dedicated coding assistant designed to navigate, search, refactor, test, and maintain codebases efficiently across long multi-file sessions.
- **Default Tool Policy (`"copilot"` preset):** Full Filesystem CRUD & search (`read_file`, `write_file`, `edit_file`, `delete_file`, `list_files`, `search_files`, `search_text`), Execution (`bash`), Web (`web_search`, `url_fetch`), Vision (`view_image`), Unified Compaction-Proof Planning & Working Memory (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`), and Skills (`load_skill`).
- **Planning Behavior:** Uses the exact same unified compaction-proof working-memory tools (`update_plan`, `mark_milestone`, `save_note`) as `SmartAgent` and `MCPAgent`—eliminating the half-wired Plan Mode tools (`enter_plan_mode`, `submit_plan`, `view_plan`) and auto-injected `task_*` tools.

### 1.5 `MCPAgent` (SmartAgent + MCP Support — `logicore/agent/variants/mcp.py`)
- **Intent:** Replicate the full operational capabilities of `SmartAgent` while adding first-class Model Context Protocol (MCP) server connectivity, multi-session lifecycle management, and dynamic/deferred tool loading when large MCP servers are attached.
- **Default Tool Policy (`"mcp"` preset):** Mirrors `"smart"` (`list(TOOL_PRESETS["smart"])`) as its built-in baseline, plus all connected MCP server tools (and `tool_search_regex` when deferred mode activates).

---

## 2. Unified Planning & Working-Memory Architecture (3-to-1 Consolidation)

### 2.1 Current Problem: Three Overlapping Systems (15 Competing Tools)

Currently, Logicore ships **three separate planning/task-tracking systems** totaling 15 LLM-facing tools across different agents, causing conflicting prompt directives, duplicate state stores, and wasted schema tokens:

| System | Module & Tools (Count) | Current Exposure | Architectural Issues | Decision |
| :--- | :--- | :--- | :--- | :--- |
| **1. Compaction-Proof Working Memory** | `logicore/tools/memory.py`: `update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history` **(5)** | `"smart"` only (missing from `"copilot"` and `"mcp"`) | None—this is the system agents naturally call in live sessions and that V3 context compaction natively relies on. | **KEEP & UNIFY AROUND** (Standard across `SmartAgent`, `CopilotAgent`, `MCPAgent`) |
| **2. Plan Mode** | `logicore/tools/plan.py` + `logicore/runtime/planner/`: `enter_plan_mode`, `submit_plan`, `exit_plan_mode`, `update_plan_progress`, `view_plan` **(5)** | Half-wired in `"copilot"` (3 of 5 tools, missing `exit_plan_mode`/`update_plan_progress`) while `_plan_mode_enabled=False`; also in `ALWAYS_ON_TOOLS` | Uses process-global singleton `_planner_instance` (not session-scoped); completely disconnected from `WorkingState` / `ContextEngine` compaction; requires loop special-casing in `chat_orchestrator.py`. | **REMOVE COMPLETELY** |
| **3. Task Management LLM Tools** | `logicore/tasks/tools.py`: `task_create`, `task_get`, `task_update`, `task_list`, `task_next` **(5)** | Silently auto-injected into **every preset** (including `"chatbot"`!) via `tool_registrar.py:load_tools_preset()` | `TaskCreateTool` prompt says *"MUST USE for any request with 3+ steps"*, directly fighting `update_plan`/`mark_milestone`; writes separate per-session JSON task files disconnected from `WorkingState` compaction; requires ~100 lines of orphan-task cleanup glue in `chat_orchestrator.py`. | **REMOVE LLM TOOLS & ORCHESTRATOR GLUE** *(retain internal `ActivityTracker` & `SessionProgressWriter` telemetry helpers)* |

### 2.2 Why `logicore/tools/memory.py` Is the Single Authoritative Architecture

`memory.py` (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`) is already deeply integrated across the entire V3 runtime—meaning unifying around it requires **zero new runtime plumbing** and removes hundreds of lines of redundant glue:

- **Compaction-Proof State (`WorkingState`):** `logicore/runtime/context/experiment/state/working_state.py` (L415-460) and `context/prompts.py` (L8-28) natively persist the active plan, completed milestones, and saved notes across context clears (`strategies/clear.py` L79) and emergency compaction (`strategies/emergency.py` L119-134).
- **Session-Scoped Storage:** Wired directly to `ToolContext` (`working_state`, `session_store` in `storage/session_store.py` L370-374, `context/view.py` L208, `context/manager.py` L53)—no process-global singletons and no duplicate JSON task files.
- **Native Turn Recovery & Premature-Finish Guard:** `logicore/agent/turn_recovery.py` (L233, L312, L589-590, L630) already tracks `WorkingState` milestones and nudges `update_plan` / `mark_milestone`—making the separate `task_*` orphan/open-task checks in `chat_orchestrator.py` completely redundant.
- **Guardrail Integration:** Already classified cleanly in `logicore/agent/semantic_loop_guard.py` (L61-83, L221-222, L863) and `logicore/agent/parallel_batcher.py` (L40-41).
- **Proven Session Ergonomics:** Matches the exact tools (`save_note`, `mark_milestone`, `update_plan`) agents consistently select and invoke reliably in real-world sessions.

### 2.3 Important Boundary: Internal Telemetry Helpers vs. LLM Task Tools

Removing the 5 LLM-facing `task_*` tools (`logicore/tasks/tools.py`) does **not** require breaking internal session observability:
- **Delete:** `logicore/tasks/tools.py` (and `get_task_tools` exports in `logicore/tasks/__init__.py`) plus all LLM-facing `TaskManager` / `_task_tool_context` wiring in `base.py`, `tool_registrar.py`, `registry.py`, and `chat_orchestrator.py`.
- **Preserve (Internal Runtime Only):** Keep `ActivityTracker` (`logicore/tasks/activity.py`) and `SessionProgressWriter` (`logicore/tasks/session_progress.py`) if still used for internal event/progress logging (referenced in `test_wave2_modular_storage_streaming_and_high.py` L60, L489). They are internal observers, not LLM-facing tools.

---

## 3. Core Design Principles for the Refactor

1. **Minimal, Orthogonal Core Surface Area:** Keep tools that provide genuine safety boundaries, structured ergonomics, or runtime state integration (filesystem, `bash`, web, vision, unified compaction-proof working memory, skills). Remove single-purpose utilities easily reproduced in 1–3 lines via `bash`.
2. **Presets Are the Single Source of Truth:** `load_tools_preset()` must register **only** the tools declared in `TOOL_PRESETS[preset]`. Zero silent auto-injection of hidden tools.
3. **One Unified Planning & Working-Memory Model:** Standardize on `logicore/tools/memory.py` (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`) across `SmartAgent`, `CopilotAgent`, and `MCPAgent`, and delete the competing `plan.py` (5 tools) and `tasks/tools.py` (5 tools) systems completely.
4. **Safe-Read Fast Path:** Give `SmartAgent` safe, read-only `search_files` and `search_text` (`SAFE_TOOLS`) so workspace search does not trigger `DANGEROUS_TOOLS` approval prompts via `bash`.
5. **No Prompt/Schema Drift:** Every agent's system prompt must accurately reflect its actually loaded tools (fixing `BasicAgent`'s broken prompt check and removing all references to deleted tools, Plan Mode, and `task_*` in `prompts.py` and `prompt_builder.py`).

---

## 4. Target Toolset & Preset Matrix

### 4.1 Presets (`TOOL_PRESETS` in `logicore/tools/registry.py`)

```python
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
    # Optional: include "read_document" here ONLY if keeping approval-free doc extraction
]

TOOL_PRESETS = {
    "chatbot": [
        # BasicAgent — lightweight QA & live lookup (3 tools)
        "web_search", "url_fetch", "datetime",
    ],
    "smart": list(_SMART_CORE_TOOLS),  # 16 tools (17 if read_document kept)
    "copilot": [
        # CopilotAgent — SmartAgent core + destructive file deletion for full codebase CRUD (17 tools)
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
```

> **Retired Presets:** Remove `"lightweight"` and `"webdev"` (and lazy `lightweight_registry` / `LIGHTWEIGHT_TOOL_SCHEMAS` / `execute_tool_lightweight`), as they duplicate `"minimal"` and `"copilot"` without serving any agent variant.

### 4.2 Categories & Permission Tiers (`logicore/tools/registry.py`)

| Tier / Category | Tools | Notes |
| :--- | :--- | :--- |
| **`SAFE_TOOLS`** | `read_file`, `list_files`, `search_files`, `search_text`, `view_image`, `datetime`, `update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`, `load_skill` *(+ `read_document` if kept)* | Read-only or session-internal bookkeeping; zero approval friction. |
| **`APPROVAL_REQUIRED_TOOLS`** | `write_file`, `edit_file`, `web_search`, `url_fetch` | Mutates workspace files or makes external network requests. |
| **`DANGEROUS_TOOLS`** | `delete_file`, `bash` | Destructive filesystem removal or arbitrary shell execution. |
| **`ALWAYS_ON_TOOLS`** | `["load_skill"]` *(only when `include_always_on=True` is explicitly passed)* | Cleanly reduced from 11 tools to 1 after removing `plan.py` and `task_*`. |

---

## 5. Detailed Change Manifest (What, Where, Why, Intent)

### Phase 1: Remove Redundant & Orphaned Utility Tools

| What to Change | Where (Exact File & Lines) | Why | Intent |
| :--- | :--- | :--- | :--- |
| **Delete `MergePDFTool`, `SplitPDFTool`** | Delete `logicore/tools/pdf.py` | Unregistered dead code; trivially reproducible via `bash` (`pypdf`). | Remove unmaintained dead files from codebase. |
| **Delete `VerifyPlanExecutionTool`** | Delete `logicore/tools/verify.py` | Unregistered pass-through tool with no real verification logic. | Remove dead code and avoid planning confusion. |
| **Delete `NotesTool`** | Delete `logicore/tools/notes.py`; remove imports/exports in `logicore/tools/registry.py` (L19, L96, L144), `logicore/tools/__init__.py` (L22, L97), `logicore/tools/datetime.py` (L6, L87) | Directly duplicates `save_note` (working memory) and `PersistentMemory` plugin; writes to hardcoded `user_data/notes/notes.json`. | Single, clean memory architecture with zero duplicate note tools. |
| **Delete `ThinkTool`** | Delete `logicore/tools/think.py`; remove imports/exports in `logicore/tools/registry.py` (L21, L96, L145), `logicore/tools/__init__.py` (L24, L99), `logicore/tools/datetime.py` (L7, L89) | No-op echo tool; native model reasoning + `ReasoningController` already handle reasoning. | Eliminate wasted tool-call turns and schema tokens. |
| **Delete `ConvertDocumentTool`** | Delete `logicore/tools/convert.py`; remove imports/exports in `logicore/tools/registry.py` (L18, L41, L94, L138, L347) | Thin wrapper around Pandoc/handlers easily handled by `bash` or document skills. | Keep core toolset orthogonal; offload format conversion to `bash`/skills. |
| **Delete `MediaSearchTool` & `ImageSearchTool`** | Delete `logicore/tools/media.py`; remove `ImageSearchParams` & `ImageSearchTool` from `logicore/tools/web.py` (L109-115, L365-465); remove imports/entries in `logicore/tools/registry.py` (L16, L23, L40, L93, L95, L134, L141, L341, L347) | Overlapping inline media searchers tied to separate API keys (Google CSE/YouTube vs. Exa) and custom HTML/Markdown UI renderers. | Keep core web layer focused on `web_search` + `url_fetch`. |
| **Remove legacy `get_smart_agent_tools()`** | `logicore/tools/datetime.py` (L6-8, L83-96) and `logicore/tools/__init__.py` (L23, L100-101) | Out-of-sync legacy helper returning `[DateTimeTool, NotesTool, BashTool, ThinkTool]`. | Single source of truth via `TOOL_PRESETS["smart"]`. |
| **Fix `DateTimeTool` schema/behavior** | `logicore/tools/datetime.py` (L10-79) | `DateTimeParams` advertises `parse` and `diff`, but `run()` silently returns `datetime.now()` for both. Either simplify `operation` to `Literal["now", "format"]` (with `zoneinfo` timezone support) or implement `parse`/`diff`. | Honest tool contract for `BasicAgent` QA queries. |
| **Decision Point: `ReadDocumentTool`** | `logicore/tools/document.py` + `registry.py` (L17, L41, L94, L137, L341) | **Option A (Keep):** Remains in `"smart"`/`"mcp"` as a safe, `validate_path`-confined, approval-free reader for PDF/DOCX/XLSX. **Option B (Drop):** Delete `document.py` and rely on `bash`/skills for binary document extraction. | Explicit trade-off between approval-free UX vs. minimal tool count. |

---

### Phase 2: Unify Planning & Remove Redundant Plan Mode + LLM Task Tools

#### 2A. Remove Plan Mode (`logicore/tools/plan.py` + `logicore/runtime/planner/`)

| What to Change | Where (Exact File & Lines) | Why | Intent |
| :--- | :--- | :--- | :--- |
| **Delete Plan Mode tools & `PlanService`** | Delete `logicore/tools/plan.py` and `logicore/runtime/planner/` (`PlanService`); remove exports from `logicore/runtime/__init__.py` (L37, L103), `logicore/tools/__init__.py` (L29-37, L103-109), and `logicore/tools/registry.py` (L24-27, L57, L99-100, L151-155, L355-360) | Process-global singleton `_planner_instance` is not session-scoped, disconnected from `WorkingState` compaction, and duplicates `update_plan`/`mark_milestone`. | Eliminate the Plan Mode system completely so `memory.py` is the sole planning mechanism. |
| **Remove `Agent` Plan Mode state & methods** | `logicore/agent/base.py` (L207-209, L454-466, L486, L510-512, L755-761, L786, L877-878) — remove `_plan_mode_enabled`, `_planner`, `configure_planning`, `planner`, `is_in_plan_mode`, `_load_plan_tools_only`, and `load_plan_tools` arg; `logicore/agent/variants/basic.py` (L199-200) | Dead API surface once Plan Mode is deleted. | Simplify `Agent` initialization and public API. |
| **Remove Plan Mode registrar & loop glue** | `logicore/agent/tool_registrar.py` (remove `load_plan_tools_only`, clean `load_structural_tools` L73-132); `logicore/agent/chat_orchestrator.py` (L990-998: remove `if last_tool_name == "enter_plan_mode":` special case) | Eliminates brittle tool-name special cases in the main execution loop. | Cleaner, uniform orchestrator loop. |
| **Remove Plan Mode guardrails & hooks** | `logicore/agent/builtin_hooks.py` (L72), `logicore/agent/permissions.py` (L155, L167), `logicore/agent/semantic_loop_guard.py` (L57-60, L73-78, L85-86), `logicore/tools/tool_budget.py` (L46, L60-61) | Removes stale references to `enter_plan_mode`, `submit_plan`, `exit_plan_mode`, `update_plan_progress`, `view_plan`. | Keep guardrails and permission checks synchronized with live tools. |

#### 2B. Remove LLM-Facing Task Tools (`logicore/tasks/tools.py`) & Auto-Injection Glue

| What to Change | Where (Exact File & Lines) | Why | Intent |
| :--- | :--- | :--- | :--- |
| **Delete LLM-facing `task_*` tools** | Delete `logicore/tasks/tools.py`; remove `get_task_tools` exports in `logicore/tasks/__init__.py` (L15, L40, L74); remove `task_*` entries from `logicore/tools/registry.py` (L102, L108-117, L341, L354) | Directly competes with `update_plan`/`mark_milestone` (*"MUST USE for any request with 3+ steps"*) and writes separate JSON task files outside `WorkingState`. | Remove all 5 redundant `task_*` LLM tools while preserving internal `ActivityTracker` and `SessionProgressWriter` telemetry helpers. |
| **Remove `task_*` auto-injection from `tool_registrar.py`** | `logicore/agent/tool_registrar.py` (L75-156: `load_structural_tools`, `load_default_tools`, `load_tools_preset`) | Currently silently injects all 5 `task_*` tools into **every** preset (including `"chatbot"`). | Make `TOOL_PRESETS[preset]` exact and deterministic with zero hidden tool injection. |
| **Remove `TaskManager` tool wiring from `base.py`** | `logicore/agent/base.py` (L191-205, L1116-1193, L1219-1231: remove `_ensure_task_manager`, `get_task_manager`, `_task_manager`, `_task_store`, `_task_tool_context`) | Only existed to back the 5 LLM-facing `task_*` tools. | Simplify `Agent` state and remove unused per-session task JSON stores. |
| **Remove `task_*` orchestrator glue from `chat_orchestrator.py`** | `logicore/agent/chat_orchestrator.py`: remove `_has_open_tasks`, `_count_completed_tasks`, `_get_orphaned_tasks`, `_agent_summary_implies_completion` (L414-465); remove `open_tasks_n` from premature-finish check (L1001-1025); remove `task_manager`/`task_tool_context` from `_build_tool_context` (L1929-1936); remove `task_summary` from `_fire_after_turn_hooks` (L2202-2220); remove orphaned-task auto-complete/fail block in `_finalize_response` (L2229-2254) | `turn_recovery.py` already enforces premature-finish and progress tracking natively via `WorkingState` milestones (`update_plan`/`mark_milestone`). | Eliminate duplicate task-completion heuristics and simplify `chat_orchestrator.py`. |
| **Scope `ALWAYS_ON_TOOLS` & default skill loading** | `logicore/tools/registry.py` (L350-363: reduce `ALWAYS_ON_TOOLS` to `["load_skill"]`); `logicore/agent/skill_manager.py` (L84-87: add `"chatbot"` to skip set `{"minimal", "chatbot"}`) | Stops forcing 10 deleted plan/task tools into structural loads and prevents `BasicAgent` from scanning/loading skills on init. | Fast, clean initialization for every preset. |

---

### Phase 3: Align All Agent Variants & Fix Variant Bugs

| What to Change | Where (Exact File & Lines) | Why | Intent |
| :--- | :--- | :--- | :--- |
| **Fix `BasicAgent` system prompt tool bug** | `logicore/agent/variants/basic.py` (`_get_tool_descriptions`, L227-244) | Checks `if not self.custom_tools:` instead of `if not self._agent.internal_tools:`, causing default `"chatbot"` `BasicAgent()` to tell the LLM *"You have no tools available"* despite loading `web_search`, `url_fetch`, and `datetime`. | Ensure `BasicAgent` accurately documents its loaded preset tools in its system prompt. |
| **Remove `task_section` from `BasicAgent` prompt** | `logicore/agent/variants/basic.py` (`_build_system_prompt`, L214-225) | Unconditionally appends `_get_task_tracking_section()` referencing deleted `task_create`/`task_update` tools. Remove this section completely. | Eliminate phantom tool instructions in QA chatbot prompts. |
| **Update `TOOL_PRESETS["smart"]` & `SmartAgent`** | `logicore/tools/registry.py` (L38-49) | Add `search_files`, `search_text`; remove `image_search`, `media_search`, `convert_document`, `datetime`. | Give `SmartAgent` safe read-only search and remove redundant/overlapping schemas. |
| **Update `TOOL_PRESETS["copilot"]` & `CopilotAgent`** | `logicore/tools/registry.py` (L50-60) | Inherit `_SMART_CORE_TOOLS` + `delete_file` (adds compaction-proof working memory `update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`; removes partial Plan Mode tools). | Give `CopilotAgent` unified compaction-proof planning & recall during long coding sessions. |
| **Align `MCPAgent` with `SmartAgent` + fix deferral threshold** | `logicore/tools/registry.py` (`"mcp"` preset, L65-68) and `logicore/agent/variants/mcp.py` (L88, L104-105, L221-244) | (1) `"mcp"` preset currently loads only `["load_skill"]`. Change `"mcp"` to `list(_SMART_CORE_TOOLS)` and allow skills (`self.configure_tools(tool_preset="mcp")`). (2) Raise default `tool_threshold` (e.g., from `15` to `30`) or restrict auto-deferral in `get_all_tools()` to MCP tools when MCP servers are attached (`_defer_mcp_only = True`), otherwise 16 built-in smart tools immediately trigger full deferral even with 0 MCP tools! | Fulfill `MCPAgent`'s intended role as `SmartAgent` + MCP while keeping built-in tools immediately usable. |

---

### Phase 4: Cross-Cutting Runtime, Prompt & Guardrail Sync

Updating these files prevents stale tool-name references, phantom-tool warnings, or broken guardrails after tool removal:

| File | Exact Lines | Required Update |
| :--- | :--- | :--- |
| `logicore/tools/__init__.py` | L22-24, L29-37, L44-50, L69-109 | Remove exports for `NotesTool`, `ThinkTool`, `PlanMode` tools, `get_smart_agent_tools`, `get_smart_agent_tool_schemas`, `lightweight_registry`, `LIGHTWEIGHT_TOOL_SCHEMAS`, `execute_tool_lightweight`. |
| `logicore/tools/tool_budget.py` | L46, L52, L56, L58, L60-61 | Remove deleted tools (`image_search`, `media_search`, `convert_document`, `notes`, `think`, all 5 `plan` tools, all 5 `task_*` tools, and `read_document` if dropped) from budget buckets; ensure `datetime` and `memory.py` tools are classified cleanly. |
| `logicore/agent/parallel_batcher.py` | L36-41 | Remove `image_search`, `media_search` (and `read_document` if dropped) from read-only parallel sets; ensure `datetime` and `memory.py` read tools (`search_history`, `read_history`) are classified accurately. |
| `logicore/agent/semantic_loop_guard.py` | L53-86 | Remove deleted utility, Plan Mode, and `task_*` tool names from loop-guard categories; keep `memory.py` (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`) intact. |
| `logicore/agent/tool_executor.py` | L57, L157 | Remove any hardcoded references to deleted tools (`convert_document`, `image_search`, `media_search`, `notes`, `think`, `plan`, `task_*`). |
| `logicore/config/prompts.py` | L247, L257, L358, L365, L403-407, L471, L482, L487, L494 | Remove instructions referencing `image_search`, `media_search`, `convert_document`, `notes`, `think`, Plan Mode (`enter_plan_mode`, etc.), and `_get_task_tracking_section()` (`task_create`/`task_update`); ensure planning guidance points solely to `update_plan`, `mark_milestone`, and `save_note` (zero phantom-tool warnings from `verify_prompt_tools()`). |
| `logicore/config/prompt_builder.py` | L167-179, L245, L256, L265 | Remove `task_*` and Plan Mode prompt injection blocks; gate `read_document` and working-memory planning snippets on active registered tool names. |
| `logicore/tasks/activity.py` | L94 | Remove or generalize deleted tool display labels if hardcoded; keep `ActivityTracker` functional for active tools. |

---

### Phase 5: Documentation Sync

| File(s) | Required Update |
| :--- | :--- |
| `docs/tools/builtin-tools-and-presets.md` | Update preset tables, tool counts, and category listings to match the new `TOOL_PRESETS` and unified `memory.py` planning model. |
| `docs/tools/builtin/` | Delete individual reference docs for removed tools (`convert_document.md`, `image_search.md`, `media_search.md`, `notes.md`, `think.md`, `plan*.md`, `task*.md`, and `read_document.md` if dropped) and update `docs/tools/builtin/README.md`. |
| `docs/tools/permissions-and-parallelism.md` | Sync `SAFE_TOOLS`, `APPROVAL_REQUIRED_TOOLS`, `DANGEROUS_TOOLS`, and `ALWAYS_ON_TOOLS`. |
| `docs/agents/core-agent.md` & `docs/agents/README.md` | Document the exact default preset, unified working-memory planning model, and intent for all 5 agent classes (`Agent`, `BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent`). |
| `docs/skills-and-tools.md`, `docs/getting-started.md`, `docs/DOCS_TRACKER.md` | Update preset names, tool counts, remove Plan Mode / `task_*` guides, and update tracker status. |

---

## 6. Verification & Test Plan

### 6.1 Existing Test Files to Audit & Update
Before running `pytest`, inspect and update assertions in these existing tests that reference old presets, removed utilities, Plan Mode, or `task_*` tools:
- `test_cases/integration/test_integration.py` (L8, L11, L88-92, L129, L296, L308) — remove assertions on `lightweight_registry`, `NotesTool`/`ThinkTool`, or old preset counts.
- `test_cases/readiness/test_readiness.py` (L66-74, L98-106) — update expected preset names and tool lists.
- `test_cases/architecture/test_wave1_security_and_contracts.py` (L24-27, L106-108, L195) — update security/SSRF tests if they import `ImageSearchTool` or `ConvertDocumentTool` directly.
- `test_cases/architecture/test_wave2_medium_fixes.py` (L24, L29) — remove `NotesTool` lazy-dir test once `notes.py` is deleted.
- `test_cases/architecture/test_wave2_residuals.py` (L509-518) — remove/replace `task_*` tool assertions with unified `memory.py` (`update_plan`/`mark_milestone`) checks.
- `test_cases/architecture/test_wave2_modular_storage_streaming_and_high.py` (L60, L489, L609, L614) — keep `ActivityTracker`/`SessionProgressWriter` telemetry assertions passing; remove `task_*` / `plan` LLM tool expectations.
- `test_cases/workspace/test_p3_complex_user.py` (L72) — update any assertion expecting `task_*` tools to expect unified `update_plan`/`mark_milestone`/`save_note`.
- `test_cases/hygiene/test_duplicate_detection.py` (L88-91) — remove references to deleted tools.
- `test_cases/skills/test_p4_beginner_user.py` & `test_p4_complex_user.py` — verify skill-loading tests do not depend on removed presets or tools.

### 6.2 New Contract Test Suite to Add (`test_cases/tools/test_presets_and_variants.py`)
Create a dedicated offline test suite asserting the exact post-refactor contract for every agent and preset:

1. **Zero Redundant, Orphaned, or Legacy Plan/Task Tools Registered:**
   - Assert `notes`, `think`, `convert_document`, `image_search`, `media_search`, `merge_pdfs`, `split_pdf`, `verify_plan_execution`, `enter_plan_mode`, `submit_plan`, `exit_plan_mode`, `update_plan_progress`, `view_plan`, `task_create`, `task_get`, `task_update`, `task_list`, and `task_next` are **not** in `builtin_tool_names()`.
2. **Exact Preset Membership (Single Source of Truth):**
   - `Agent()` → `0` tools, `supports_tools is False`.
   - `BasicAgent()` (no custom tools) → exact set `{"web_search", "url_fetch", "datetime"}`, **zero** planning/memory tools, **zero** filesystem/`bash`, **zero** default skills loaded.
   - `BasicAgent(tools=[custom_fn])` → only `{"custom_fn"}` (no `"chatbot"` tools leaked).
   - `SmartAgent()` → exact set `TOOL_PRESETS["smart"]` (16 tools, or 17 if `read_document` kept), includes `search_files`, `search_text`, and all 5 unified working-memory tools (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`).
   - `CopilotAgent()` → exact set `TOOL_PRESETS["copilot"]` (17 tools = `"smart"` + `delete_file`), includes all 5 unified working-memory tools and **zero** legacy `plan`/`task_*` tools.
   - `MCPAgent()` → exact set `TOOL_PRESETS["mcp"] == TOOL_PRESETS["smart"]`, and `await agent.get_all_tools()` with 0 MCP servers returns all built-in tools **without** prematurely switching to full deferred mode.
3. **Zero Phantom Tools in System Prompts:**
   - For all 5 agents (`Agent`, `BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent`), run `verify_prompt_tools()` and assert **0 phantom tools** (every tool mentioned in the system prompt has a registered executor, and zero references to `task_create`, `enter_plan_mode`, etc. remain).
   - Specifically assert `BasicAgent().system_prompt` does **not** contain `"You have no tools available"` when using the default `"chatbot"` preset, and **does** list `web_search`, `url_fetch`, `datetime`.
4. **Unified Planning & Turn Recovery Integration:**
   - Verify `update_plan`, `mark_milestone`, and `save_note` update `WorkingState` cleanly on `SmartAgent`, `CopilotAgent`, and `MCPAgent`, survive context compaction, and integrate with `turn_recovery.py` without requiring any `TaskManager` or `PlanService`.
5. **Permission Tier Completeness:**
   - Assert every tool in `builtin_tool_names()` belongs to exactly one of `SAFE_TOOLS`, `APPROVAL_REQUIRED_TOOLS`, or `DANGEROUS_TOOLS` (no unclassified tools).
6. **Full Offline Regression Run:**
   - Run `pytest test_cases/ --ignore=test_cases/live` and confirm 100% pass rate with zero import errors or phantom-tool warnings.
