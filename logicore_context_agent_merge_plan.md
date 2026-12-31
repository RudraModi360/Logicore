# Logicore × `context_agent` — Prioritized Architectural Merge Plan

> [!IMPORTANT]
> **Scope & Design Constraints**
> - **Core agent only**: `context_agent/web/` was excluded from analysis and is not part of this merge.
> - **No arbitrary bundle rules**: Every `context_agent` and `Logicore` component/tool is evaluated individually on its merits below.
> - **Maximum depth across all horizons**: Root-cause consolidation across contracts, gateways, context, state, storage, vision, agent loop, loop guards, recovery, tools, skills, prompts, telemetry, and dead-code cleanup.
> - **Strict OS-agnosticism**: No tool definition, skill, or static prompt instruction assumes macOS, Linux, or Windows; OS/shell/userland details are injected dynamically at runtime.
> - **Status**: Read-only planning phase — no `Logicore` files have been modified yet.

---

## 1. Executive Summary & Root-Cause Diagnosis

The earlier merger (`Logicore` commit `7f6826a`, Dec 13–14, 2026) copied a **text-only snapshot** of `context_agent`'s `context/`, `state/`, `storage/`, and `utilities/` modules into `logicore/runtime/context/experiment/` and bolted it onto `ChatOrchestrator` via `experiment_adapter.py`. Meanwhile, `context_agent` (`HEAD` `4ebd4fb`) evolved substantially past Dec 13, and `Logicore`'s outer layers remained built for an older JSON-envelope, sequential, text-only engine.

That mismatch explains why `Logicore` still throttles on ~70–80% of real-world tasks despite having strong outer scalability:

1. **Vision is structurally disconnected**: `experiment_adapter.py:49-60` actively injects `== TEXT-ONLY HARNESS NOTES ==` telling the model it cannot see images. Images passed in `_meta["parts"]` count as ~0 tokens; `view_image`, `VisualMemory`, `SessionStore` attachments, `vision_model` routing, and `image_scale` calibration were never ported; no provider declares `ProviderCapability.VISION`; `ollama_gateway.py:163-168` drops **all** tools when any image is present; and `openai_gateway.py` / `azure_gateway.py` do not defer/flush tool-returned images into a following user message (strict OpenAI/NIM/Azure APIs reject images inside `role="tool"`).
2. **Conflicting, layered orchestration**: `chat_orchestrator.py:472-497` runs `ProgressiveCompressor` (>70% window) *after* `experiment_adapter.prepare_messages` (double compression!), alongside separate `LoopDetectionEngine`, `ToolCallGuardrailController`, `OperationalMemoryManager`, and `FeedbackHandler` modules that compete with each other rather than sharing eviction epochs and semantic ledgers.
3. **Missing core intelligence & recovery**: `agent.py` was not ported at all — leaving `Logicore` without parallel read-only tool batching, latest-turn-only reasoning echo, `IncompleteOutput` / `server_capped` recovery, XML/Hermes `<tool_call>` parsing, semantic read-coverage / oscillation / mutation-surviving `result_ledger` / image-eviction loop guards, `tools=None` approach-pivot reflection, goal/milestone/step-health/premature-finish/narrated-next-step guards, free bookkeeping allowance, `write_file_chunked`, or `search_history`/`read_history`.
4. **Prompt bloat & JSON-envelope tool outputs**: `logicore/config/prompts.py` (1,588 lines, ~45k chars) duplicates full tool schemas in prose, forcing `experiment_adapter._calibrate_budget()` to distort ratios. `tool_output_distiller.py` wraps tool outputs in JSON envelopes, hiding clean text, exit codes, and structured `meta` (`path`, `version`, `range`, `edit_span`, `unchanged`, `spill`).
5. **Gateway & skill regressions / bugs**:
   - `NormalizedMessage` lacks `reasoning`, `finish_reason`, and `server_capped` / `IncompleteOutput`; `ProviderGateway` lacks `temperature` and `reasoning_effort` params; `Agent` bypasses `ResilientGateway`; sync `chat()` calls block the async event loop in OpenAI/Gemini/Ollama gateways; `GeminiGateway` uses `DUMMY_THOUGHT_SIGNATURE` instead of preserving real signatures; `openai_gateway.py:_convert_messages_to_responses_input` drops tool messages.
   - `agent/base.py:514-517` sets `think=True` on Ollama unconditionally even when `reasoning_level` is `"off"`/`"none"`/`"disabled"`.
   - `agent/base.py:1531-1562`: `stream_run` never calls `_persist_session()`.
   - `tools/skill_loader.py` hardcodes `skills/defaults/` (cannot load workspace/home/installed skills); `agent/base.py:642-681` hardcodes Word/Excel/PPT/PDF wording; and `chat_orchestrator.py:1569-1579` rebuilds the **entire** system prompt mid-turn on `load_skill` (busting KV/prefix cache and invalidating budget calibration).
6. **Stale Dec 13 snapshot + 4 overlapping config surfaces**: Every post-Dec-13 improvement in `context_agent` (`token_counter`, `view`, `clear`, `compact`, `dedupe`, `emergency`, `freshness`, `summarizer`, `prompts`, `trace`, `session_store`, `file_tracker`, `working_state`, `reply`, `result`, `text`) is missing from `logicore/runtime/context/experiment/`, while 4 config surfaces (`settings.CONTEXT_*`, `RuntimeConfig.ContextConfig`, `ContextV2Policy`, `experiment.Config`) and dead `context_legacy/` / v2 files clutter maintenance.

---

## 2. Architecture: Current vs. Target

### Current State (Dual-Layer Conflict)

```mermaid
flowchart TD
    U["User Input + Raw Image Paths (InputEnricher)"] --> O["ChatOrchestrator (Sequential Tool Loop)"]
    O --> EA["experiment_adapter.py (TEXT-ONLY notes, os.stat guesses)"]
    EA --> EXP["experiment/ (Stale Dec 13 snapshot, no vision)"]
    EA --> PC["ProgressiveCompressor (Double compression >70%)"]
    O --> LG["LoopDetectionEngine + ToolCallGuardrail + FeedbackHandler"]
    O --> TE["ToolExecutor (Approvals + JSON-envelope ToolOutputDistiller)"]
    O --> GW["Raw ProviderGateway (No VISION cap, no tool-image flush, no reasoning_effort)"]
    O --> SK["SkillLoader (defaults/ only, mid-turn full prompt rebuild)"]
    subgraph Dead["Unused / Overlapping Code"]
        C1["runtime/context_legacy/"]
        C2["context_engine/ barrel"]
        C3["Unused v2 stages/engine/shadow/flags"]
        C4["ContextOwnershipAdapter"]
    end
```

### Target Architecture (Unified Core Intelligence + Logicore Scale)

```mermaid
flowchart TD
    U["User Input + Media"] --> IE["InputEnricher + utilities/images.py (Resize/Hash/Store)"]
    IE --> CO["ChatOrchestrator (Unified Turn Loop + StreamEmitter + HookSystem)"]
    CO --> OSCTX["Dynamic Runtime OS/Shell/Userland Context Block"]
    CO --> CM["ContextManager (Upgraded 5-Stage Pipeline + Telemetry/MaintainPass)"]
    CM --> ST["State: WorkingState + VisualMemory + FileTracker (epochs) + SessionStore (attachments/spills/transcripts)"]
    CM --> TC["TokenCounter (Indic 2.2 tok/char + Delta-pair image_scale)"]
    CM --> CV["ContextView (Lazy _lift_images + keyframe_shas + volatile tail)"]
    CO --> REC["Turn Intelligence: Recovery + Reasoning Echo + XML/Hermes Fallback + Pivot Reflection"]
    CO --> SLG["Semantic Loop Guard (turn_ranges + epoch invalidation + result_ledger + oscillation + image guard)"]
    CO --> PAR["Parallel Read-Only Batcher (is_concurrency_safe + OS-agnostic bash classifier)"]
    CO --> TE["ToolExecutor (Approvals + error_classifier + Clean ToolResult w/ meta & images)"]
    TE --> TR["Unified ToolRegistry (FS + write_file_chunked + view_image + Cross-OS SmartBash + Memory/Plan + Web + MCP)"]
    CO --> SK["Unified SkillSystem (SkillLoader + SKILL_INDEX.md + workspace/home/URL installer + safe quoting)"]
    CO --> RG["ResilientGateway (Multi-provider async + VISION + tool-image flush + reasoning_effort + vision_model)"]
```

---

## 3. Strengths & Limitations Summary

| Dimension | `context_agent` Core (Intelligence) | `Logicore` (Scale) | Merge Strategy |
| :--- | :--- | :--- | :--- |
| **Providers & Routing** | Limited (`azure`, `gemini`, `nvidia`, `ollama`, `llama-cpp`); sync `requests` adapters | Broad async `ProviderFactory` (Ollama, Groq, Gemini, Azure OpenAI/Anthropic/Inference, OpenAI, custom OpenAI-compat/NVIDIA/llama.cpp/vLLM/LM Studio), `ModelProfile`, `ResilientGateway`, heartbeat/idle-timeout streaming, pricing telemetry | **Keep Logicore's ecosystem**; port `context_agent`'s protocol fixes (deferred tool-image flush, `reasoning_effort`, `IncompleteOutput`/`server_capped`, real Gemini thought signatures, capability-vs-safety 400 retry, `vision_model` routing) |
| **Context & Tokens** | 5-stage pipeline (`repair`→`freshness`→`dedupe`→`clear`→`compact`→`emergency`), pixel-first clearing, `edit_span`, `archive_index`, `distill_overflow`, Indic density + delta-pair `image_scale`, `MaintainPass` telemetry | Stale Dec 13 fork + `experiment_adapter` + competing `ProgressiveCompressor` + 4 config surfaces | **Upgrade to full `context_agent` parity** and delete double compression, `context_legacy/`, and dead v2 scaffolding |
| **Vision** | End-to-end: Pillow preprocessing, lazy `_lift_images`, `view_image` (`pixels`/`rel1000` crops), `VisualMemory`, `vision_model` routing, `image_note` across compaction | Broken: `TEXT-ONLY HARNESS NOTES`, ~0 image tokens, raw unresized paths, OCR-only `document/image.py`, Ollama strips all tools on images | **Port full end-to-end vision pipeline**; keep OCR as text-only fallback |
| **Agent Loop & Recovery** | 3,514-line monolith (`agent.py`) with parallel read-only batching, reasoning echo, `IncompleteOutput` recovery, XML tool fallback, semantic loop guard, `tools=None` pivots, goal/milestone/step-health/premature-finish guards | Clean modular `ChatOrchestrator` + `HookSystem` + `StreamEmitter` + `ToolExecutor` approvals, but sequential execution & fragmented guardrails | **Decompose `agent.py` intelligence** into focused modules orchestrated by `ChatOrchestrator` |
| **Tools** | Clean `ToolResult` (`meta` + `images`), `write_file_chunked`, `search_history`/`read_history`, `update_plan`/`mark_milestone`/`save_note`, `view_image`, benign exit-1/SIGPIPE bash, `__invalid_json__` diagnostics — but Unix-only bash, Exa-only web, macOS GUI & web-UI preview tools | Broad cross-OS toolkit (`SmartBashTool` + PowerShell translation, SSRF-guarded web tools, git, doc, cron, process, MCP deferred search), but JSON-envelope outputs & weak bash exit/kill handling | **Evaluate per tool** (Section 4); keep Logicore's cross-OS & SSRF foundations while porting clean `ToolResult` and intelligence behaviors |
| **Skills** | JSON-quoted untrusted metadata (anti-injection), artifact listing (no exec on install), GitHub/URL bundle installer — capped at 50 flat skills | Unlimited two-tier `SkillLoader` + `SKILL_INDEX.md`, workspace/home discovery, AST-checked executable capability scripts — but `load_skill` locked to `defaults/`, doc-hardcoded prompt, KV-cache-busting mid-turn rebuild | **Combine both**: keep Logicore's scalable discovery/index/scripts; port `context_agent`'s safety framing, artifact listing, URL/GitHub installer, and append-safe loading |
| **OS Support** | macOS/Unix-heavy (`bash.py`, `computer.py`, `overlay.py`, `sandbox.py`, BSD prompt hints, POSIX regexes) | Already has `_detect_host_os`, `_translate_command_to_powershell`, Windows `CREATE_NEW_PROCESS_GROUP` — but `prompts.py` merges macOS+Linux and uses bloated static tables; `_stream_subprocess` lacks tree kill | **Strict OS-agnosticism** (Section 5) |

---

## 4. Per-Component & Per-Tool Disposition Matrix

Legend: **Port** (bring full capability over) · **Adapt** (port behavior, rewrite onto Logicore contracts/OS-agnosticism) · **Keep** (retain Logicore implementation) · **Replace** (retire Logicore version in favor of unified implementation) · **Exclude** (belongs to web UI or non-core OS-coupled layer) · **Defer** (separate optional plugin track later).

### 4.1 Core Engine, Context, State & Storage

| Component (`context_agent` / `Logicore`) | Disposition | Target Location | Rationale |
| :--- | :--- | :--- | :--- |
| `agent.py` (3,514 lines — turn loop, recovery, pivots, loop guard, parallel batcher, XML parser) | **Adapt (Decompose)** | `logicore/agent/chat_orchestrator.py` + new focused helpers (`turn_recovery.py`, `semantic_loop_guard.py`, `tool_call_parser.py`, `parallel_batcher.py`) | Core intelligence heart, but must NOT be copied as a monolith; preserve `HookSystem`, `StreamEmitter`, `ToolExecutor` approvals, and MCP. |
| `context/manager.py`, `limits.py`, `message.py`, `trace.py` | **Port (Upgrade)** | `logicore/runtime/context/` (promote out of stale `experiment/`) | Upgrade to post-Dec-13 versions (`trace.sink` wired to `StreamEmitter`/logger, `image` helpers, `content_text`, `image_placeholder`). |
| `context/view.py` | **Adapt** | `logicore/runtime/context/.../view.py` | Port `_lift_images`, `_vision_on`, `demoted_screenshot_indices` + `VisualMemory.keyframe_shas()`; keep Logicore's injectable `workspace_root` (DEVIATIONS #4). |
| `context/token_counter.py` | **Port (Upgrade)** | `logicore/runtime/context/.../token_counter.py` | Adds Indic script density (2.2 tok/char for `0x0900–0x0DFF`), `message_breakdown()` (text vs image tokens), and delta-pair `image_scale` calibration. |
| `context/prompts.py` | **Adapt** | `logicore/config/prompts.py` + dynamic OS block | Port lean behavioral rules (parallelism, anti-repetition, `save_note` after viewing images, `.xlsx` verification, anti-fabrication, chunked writes). **Strip** macOS BSD static note and web-preview/rendering lines; replace with dynamic OS block (Section 5). |
| `context/summarizer.py` | **Port (Upgrade)** | `logicore/runtime/context/.../summarizer.py` | Post-Dec-13 adds `_image_note`, 400 retry without `reasoning="none"`, `TokenCounter` chunk sizing, `extract_salience` fallback, whole-section priority trimming. Route LLM call via Logicore's async gateway. |
| `strategies/repair.py`, `freshness.py`, `dedupe.py`, `clear.py`, `compact.py`, `emergency.py` | **Port (Upgrade)** | `logicore/runtime/context/.../strategies/` | `freshness`: adds `view_image` + `edit_span`. `dedupe`: image SHA/frame anchors + `start_char`-aware read supersession. `clear`: pixel-first `clear_images` even inside `keep_units` + eviction epoch callbacks. `compact`: `protect_from_seq`, demoted-shot cost accounting, `archive_index`, episodic sink, `_image_eviction_keys`. `emergency`: `_strip_largest_images`, reasoning/`tool_calls` shrinking, `distill_overflow`. |
| `context/telemetry.py`, `context/report.py` | **Adapt** | `logicore/runtime/context/telemetry.py` | Before/after `MaintainPass` distinguishing `compress` / `mask` / `emergency` / `skip`; emit into Logicore's existing telemetry/stream events. |
| `state/working_state.py` | **Port (Upgrade)** | `logicore/runtime/context/.../state/working_state.py` | Goal/followups/milestones/`step_ledger`/notes + `VisualMemory` integration (supersedes overlapping `OperationalMemoryManager`). |
| `state/visual_memory.py` | **Port** | `logicore/runtime/context/.../state/visual_memory.py` | Tracks `keyframe_shas()` + unresponsive visual targets; keep generic (frame/image tracking useful for both `view_image` crops and optional GUI plugins). |
| `state/file_tracker.py` | **Adapt** | `logicore/runtime/context/.../state/file_tracker.py` | Port thread-safe `clear_epochs` & read/edit tracking; add optional virtual-file-version hook if Logicore VFS (`session.files`) is used instead of real disk `os.stat`. |
| `storage/session_store.py` | **Adapt** | `logicore/runtime/context/.../storage/session_store.py` | Port `save_attachment` (SHA-16 dedup), traversal-safe `attachment_path`, `attachment_data_url`, Unicode/Indic search tokenization; wire optional persistence root cleanly with Logicore's SQL + media storage (fix dual-write BACKLOG B3 and `stream_run` missing `_persist_session()`). |
| `config.py` (`context_agent`) + `ModelProfile` + `ContextV2Policy` + `settings.CONTEXT_*` | **Replace (Unify)** | `logicore/runtime/model_profile.py` + single `ContextConfig` | Collapse 4 fragmented config surfaces into one source of truth; sync `Agent.update_context_policy()` directly into the live `ContextManager`; remove hardcoded `qwen/qwen4-35b-a3b` / `azure` defaults. |

### 4.2 LLM, Provider & Gateway Layer

| Component | Disposition | Target Location | Rationale |
| :--- | :--- | :--- | :--- |
| `llm/reply.py` (`invalid_json_args`, `message_reasoning`, `IncompleteOutput`/`server_capped`) | **Adapt** | `logicore/gateway/base.py` (`NormalizedMessage`) | Extend `NormalizedMessage` with `reasoning`, `reasoning_tokens`, `finish_reason`, `server_capped`, and signature metadata (`thought_signature`). |
| `llm/errors.py` | **Adapt** | `logicore/gateway/errors.py` / `ProviderEndpointError` | Classify capability-vs-safety 400 errors (image unsupported vs moderation block) so strip-and-retry only triggers on capability errors. |
| `llm/azure.py` (`flush_images`, `reasoning_effort`, capability retry) & `llm/llama_cpp.py` (`_flush_deferred_images`, real thought signatures) | **Adapt** | `logicore/gateway/{openai,azure,ollama,gemini}_gateway.py` | Keep Logicore's async gateways + `ResilientGateway`; port deferred tool-image flushing (move `role="tool"` images into a following user message for strict APIs), real Gemini `thought_signature` preservation, `temperature` & `reasoning_effort` params, `ProviderCapability.VISION`, and fix `OllamaGateway` stripping all tools on any image + async non-blocking `chat()`. |
| `llm/provider.py`, `llm/ollama.py`, `llm/streaming.py` | **Exclude** | — | Sync `requests`-based adapters are superseded by Logicore's async `ProviderGateway`, `ResilientGateway`, and `_queue_stream`/`_async_iter_stream` (heartbeat + idle timeout). |

### 4.3 Every Tool Evaluated Individually

| Tool / Module | Disposition | Target | Rationale |
| :--- | :--- | :--- | :--- |
| `tools/result.py` (`ToolResult` w/ clean text, `meta`, `capped`, `images`) | **Adapt** | `logicore/tools/base.py` | Stop wrapping tool outputs in JSON envelopes (`tool_output_distiller.py`); carry structured `meta` (`path`, `version`, `range`, `edit_span`, `benign_exit1`, `unchanged`, `exit_code`, `spill`, `visual_effect`) and `images` sidecars directly. |
| `tools/registry.py` (`__invalid_json__` diagnostics, parallel `}{` collision check, truncation flag, traceback-preserving `_smart_truncate`) | **Adapt** | `logicore/tools/registry.py` & `logicore/agent/tool_executor.py` | Gives the model actionable repair diagnostics instead of cryptic parse failures; preserves tracebacks and spills large outputs cleanly. |
| `tools/specs.py`, `tools/context.py` | **Adapt** | `logicore/tools/base.py` (`BaseTool` + runtime `ToolContext` dataclass) | Keep Logicore's `BaseTool` Pydantic schema generation; add thread-local/request-scoped `ToolContext` (`session_store`, `file_tracker`, `visual_memory`, `cap`, `cwd`, `os_info`, `llm_factory`) instead of global state. |
| `read_file`, `write_file`/`create_file`, `edit_file`, `list_files`, `search_files`, `search_text`/`fast_grep`, `delete_file` | **Adapt** | `logicore/tools/filesystem.py` | Keep Logicore's tool suite + `delete_file`; port clean `meta` (`path`, `version`, `range`, `edit_span`, `unchanged`), line-prefix/whitespace-tolerant `edit_file`, atomic writes, CRLF/BOM preservation, `read_file` offset/limit/char paging, and `SKIP_DIRS`. Keep alias decision on `create_file` vs `write_file` explicit (Section 7). |
| `write_file_chunked` (`tools/filesystem.py`) | **Port (Adapt)** | `logicore/tools/filesystem.py` | Essential for large files & dense Indic/Unicode scripts without hitting output-token caps: contract-shared parallel section generation, isolated per-worker async gateway call, auto-continuation on truncation, overlap stitching, atomic write, Python/JSON syntax check. |
| `view_image` (`tools/vision.py`) | **Port (Adapt)** | `logicore/tools/vision.py` (new) | Core missing vision capability: Pillow EXIF/resize preprocessing, `pixels`/`rel1000` native-res crop-before-downscale, Unicode/mojibake filename whitespace fallback (wording made OS-agnostic), stores SHA-16 attachments, emits `images` sidecar. |
| `inspect_preview` (`tools/vision.py` + `preview_service.py` + `preview_worker.py`) | **Exclude** | — | Hard-coupled to `context_agent`'s web UI Unix socket (`/run/agent-preview/renderer.sock`). Has no backend in `Logicore`; omit tool and its prompt instruction (optionally expose via a plugin hook if a host UI ever registers one). |
| `computer.py`, `overlay.py`, `overlay_helper.py`, `sandbox.py` | **Exclude / Defer** | Future optional `logicore-plugin-desktop-*` | Heavily macOS-coupled (`Quartz`, `AppKit`, `screencapture`, `osascript`, `pbcopy`, `cmd+*`, `Keychain Access`, `Finder`, Unix `select.select` on stdin). Do **not** merge into OS-agnostic core; re-evaluate later as cross-platform pluggable adapters (macOS/Windows/Linux backends). |
| `visual_diff.py` | **Defer** | Optional plugin / utility helper | Pure Pillow image diffing is cross-platform, but its ROI/global diff metrics are primarily consumed by GUI/screenshot tools (`computer.py`). Keep out of core tool registry unless a screenshot/browser plugin is added; optionally reuse its perceptual-diff helper inside `VisualMemory` later if needed. |
| `bash` (`SmartBashTool` / `_BashEngine` vs `context_agent/tools/bash.py`) | **Adapt (Hybrid)** | `logicore/tools/bash.py` & `execution.py` | **Keep** Logicore's cross-OS `_BashEngine` (PowerShell/cmd/bash auto-detection & translation). **Port behaviors** from `context_agent`: clean non-JSON header, benign exit-1 (`grep`/`diff`/`rg`/`test` + PS equivalents), early-pipe SIGPIPE (141), UTF-8 boundary trimming, stderr-tail preservation, host-scan & bad-`cd` guards (OS-agnostic!), cross-OS **process-tree kill**, and fix overly broad `r'at\s+'` regex in `logicore/tools/bash.py:67`. |
| `update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history` (`tools/memory.py`) | **Port (Reconcile)** | `logicore/tools/memory.py` + reconcile `plan.py`/`notes.py`/V2 `task_*` | High-value compaction-safe memory: `save_note` (archives evicted notes to episodic), `search_history` (weighted episodic + transcript + spills), `read_history` (char-offset + query-focused passage extraction), plus lightweight `update_plan`/`mark_milestone` wired to `WorkingState` (see Section 7 for reconciling with `task_*`/`enter_plan_mode`/`notes`). |
| `web_search`, `url_fetch`, `image_search` (`tools/web.py`) | **Keep + Adapt** | `logicore/tools/web.py` | **Keep** Logicore's multi-provider web search, `image_search`, and SSRF `_validate_url_safety` (`context_agent`'s `web.py` is Exa-only and lacks SSRF guards). **Port** spill-and-page truncation pattern for `url_fetch`. |
| `read_document`, `convert_document`, `document/image.py` | **Keep + Adapt** | `logicore/document/image.py` | Keep doc conversion; make `document/image.py` **vision-first** (route to `view_image`/attachments when provider or `vision_model` supports `VISION`) and retain OCR strictly as text-only fallback. |
| `git_command`, `datetime`, `cron`, `media_search`, `process` tools, MCP (`tool_search_regex`) | **Keep** | Existing `logicore/tools/` & `variants/mcp.py` | Logicore scale advantages not present in `context_agent`; ensure they return clean `ToolResult` with accurate `is_read_only()`/`is_concurrency_safe()`/`is_destructive()` metadata. |

### 4.4 Skills, Utilities & Dead Code

| Component | Disposition | Target | Rationale |
| :--- | :--- | :--- | :--- |
| `skills.py` + `skill_install.py` vs `SkillLoader` + `SKILL_INDEX.md` + `LoadSkillTool` | **Adapt (Unify)** | `logicore/skills/` + `logicore/tools/skill_loader.py` | **Keep** Logicore's unlimited two-tier `SkillLoader`, `SKILL_INDEX.md`, workspace/home discovery (`~/.agents/skills`, `.agents/skills`), and AST-checked executable capability scripts. **Port** JSON-quoted untrusted metadata (anti-prompt-injection), artifact path listing (data only, allowlisted extensions, no exec on install, symlink/traversal guards, size caps), and GitHub/URL bundle installer. **Fix**: `load_skill` searches all registered roots (not just `defaults/`), remove doc-hardcoded wording in `agent/base.py:642-681`, and append loaded skill instructions as a late tool/user context message rather than rebuilding the full system prompt mid-turn (preserves KV/prefix cache + budget calibration). |
| `utilities/images.py` | **Port** | `logicore/utilities/images.py` | Pillow EXIF transpose, `auto`<=1568px, `high`<=3072px, `low`<=1024px, crop-before-downscale, lossless small PNG → 4:4:4 JPEG q92 >900KB, SHA-16 descriptors. |
| `utilities/text.py` (`extract_think`), `files.py`, `file_text.py`, `html_text.py`, `formatting.py` | **Port (Upgrade)** | `logicore/runtime/context/.../utilities/` | Port `extract_think` (splits inline `<think>...</think>` including unclosed blocks) and sync any post-Dec-13 helpers. |
| `experiment_adapter.py` | **Replace (Retire)** | — | Replaced once `ContextManager` speaks native `ToolResult` + `NormalizedMessage` directly (removes `TEXT-ONLY HARNESS NOTES`, `os.stat` guessing, and ratio warping). |
| `ProgressiveCompressor`, overlapping `LoopDetectionEngine` / `ToolCallGuardrailController` / `OperationalMemoryManager` / `FeedbackHandler` | **Replace / Gate** | — | Gate off by default during P3, then retire overlapping paths once unified semantic loop guard + `ContextManager` + `WorkingState` pass validation. Keep `ToolExecutor`'s `ApprovalDecision`, `error_classifier`, and timeout guards. |
| `runtime/context_legacy/`, `context_engine/` barrel, unused v2 `engine.py`/`stages/`/`shadow.py`/`flags.py`, `ContextOwnershipAdapter` | **Delete (P5)** | — | Dead code confusing maintenance and inflating repo footprint. |

---

## 5. Strict OS-Agnostic Design Specification

### 5.1 OS-Specific Assumptions Found & Required Fixes

| Location | Current Issue | Cross-OS Fix |
| :--- | :--- | :--- |
| `context_agent/context/prompts.py:149` | Hardcodes `"On macOS, awk/sed/zcat are BSD..."` | Remove from static prompt; emit userland caveats only in the dynamic runtime OS block when `platform.system() == "Darwin"`. |
| `context_agent/context/prompts.py:145,156,159` | Hardcodes `/tmp/`, `/home/user`, and web-UI preview rendering instructions | Use generic temp-dir phrasing (dynamic block prints actual `tempfile.gettempdir()`); remove `/home/user`; remove web-preview text. |
| `logicore/config/prompts.py:495-578` | Bloated static Markdown tables (~1.5k chars each); merges Linux & macOS into one branch (misses BSD vs GNU differences) | Replace with compact (~10–14 line) **dynamic Runtime Environment Block** generated once per session at startup. |
| `context_agent/tools/bash.py` | Unix-only (`select.select([fd])`, `os.killpg`/`SIGKILL`, `/bin/sh`, `DEBIAN_FRONTEND`, `find /` regex) | Do **not** port raw module; port behaviors into Logicore's OS-aware `SmartBashTool`/`_BashEngine`. |
| `logicore/tools/execution.py:829-833` | `_stream_subprocess` calls `process.kill()` only (leaks child processes on timeout across all OSes) | Use POSIX `start_new_session=True` + `os.killpg(pgid, SIGKILL)` (graceful `SIGTERM` → `SIGKILL`) and Windows `taskkill /T /F /PID <pid>` (with `CREATE_NEW_PROCESS_GROUP`). |
| `logicore/tools/bash.py:67` | `BLOCKED_COMMAND_PATTERNS` contains overly broad `r'at\s+'` (matches arbitrary text containing `"at "`) | Tighten to command-position match (e.g., `(?:^|[;&|]\s*)at\s+`). |
| `context_agent/agent.py` bash regexes (`_INSPECT_BASH_RE`, `_SHELL_MUTATION_RE`, `_NOOP_ENV_PROBE_RE`) | POSIX-only (`cat`, `grep`, `ls`, `rm`, `mv`, `cp`, etc.) | Create an OS-agnostic `shell_classifier.py` matching **both** POSIX commands and PowerShell cmdlets (`Get-Content`, `Get-ChildItem`, `Select-String`, `Set-Content`, `Add-Content`, `Out-File`, `Remove-Item`, `New-Item`, `Copy-Item`, `Move-Item`, `Test-Path`, `Get-Location`, `Get-Command`, `Measure-Object`) plus `cmd` basics (`dir`, `type`, `del`, `copy`, `move`, `findstr`). |
| `context_agent/tools/{computer,overlay,overlay_helper,sandbox}.py` | macOS `Quartz`, `AppKit`, `osascript`, `screencapture`, `pbcopy`, `cmd+*` | Excluded from core merge (future optional platform-plugin track). |
| `logicore/tools/execution.py:727,740` | `cwd` interpolation uses naive single quotes (`Set-Location '{cwd}'`, `cd '{cwd}'`) — breaks on paths with `'` | Escape single quotes per shell (POSIX `'\''`, PowerShell `''`) or pass `cwd=cwd` directly to `Popen` (preferred, avoids shell-quoting bugs across all OSes!). |
| `logicore/tools/filesystem.py` | Ensure CRLF/BOM preservation, `os.path.realpath` symlink safety (already noted for macOS `/var -> /private/var`), and normalized forward-slash relative display keys (`os.path.normcase` on Windows for loop-guard/FileTracker dedup!) | Centralize canonical path normalization in one cross-OS helper so `C:\Foo\Bar.py` and `c:/foo/bar.py` collapse to the same loop-guard / `FileTracker` key on Windows while staying case-sensitive on Linux. |

### 5.2 Dynamic Runtime OS & Environment Context Block

Generated once at session start via `build_runtime_env_block(os_info)` (cached inside the stable system prompt prefix so KV caching is preserved):

```text
## Runtime Environment
- OS: <Windows 11 | macOS 15.x | Linux (distro)> (<arch>, e.g., x86_64 / arm64)
- Shell: <powershell | pwsh | cmd | bash | zsh> (path sep: <\ or />, temp dir: <tempfile.gettempdir()>)
- Python: <sys.executable or resolved python/python3> | Workspace: <workspace_root>
- Userland notes:
  [if Windows/PowerShell] Native PowerShell cmdlets preferred; chain with `;` (not `&&` on PS 5.1); escape quotes with `` ` ``; use `Select-String`/`Get-Content`/`Get-ChildItem`; set UTF-8 output when needed.
  [if macOS/Darwin] BSD userland: avoid GNU-only `awk` 3-arg `match()`, `date -d`, or `sed -i ''` vs `sed -i`; use `gzip -dc` instead of `zcat`; temp paths may symlink `/var -> /private/var`.
  [if Linux] GNU userland (`awk`, `sed -i`, `date -d`, `zcat` supported).
```

*(Zero static OS assumptions remain in tool descriptions, default skills, or `BASE_PROMPT`.)*

---

## 6. Prioritized Implementation Roadmap (P0 → P5)

### P0 — Foundation Contracts & Multi-Provider Gateway Fixes
- **Goal**: Unblock vision, reasoning recovery, clean tool results, and async stability across every provider before touching the loop or context engine.
- **Files**:
  - Modify: `logicore/tools/base.py` (`ToolResult` with clean text, `meta`, `capped`, `images`; optional `ToolContext` dataclass)
  - Modify: `logicore/gateway/base.py` (`NormalizedMessage`: `reasoning`, `reasoning_tokens`, `finish_reason`, `server_capped`, `thought_signature`; `ProviderGateway.chat`/`chat_stream` accept `temperature`, `reasoning_effort`, `stop`)
  - Modify: `logicore/gateway/{openai_gateway,azure_gateway,ollama_gateway,gemini_gateway}.py`, `logicore/providers/` (declare `ProviderCapability.VISION`; deferred tool-image flush into trailing `role="user"` message in OpenAI/Azure/Ollama-compat; fix `ollama_gateway.py:163-168` dropping tools when images exist; fix `openai_gateway.py:_convert_messages_to_responses_input` dropping tool messages; preserve real Gemini `thought_signature`; normalize Ollama `reasoning` + `reasoning_effort`; run sync SDK calls via `asyncio.to_thread` so async `chat()` never blocks the event loop)
  - Modify: `logicore/gateway/errors.py` (capability-vs-safety 400 classification)
  - Modify: `logicore/agent/base.py` (wire `ResilientGateway` by default; fix `reasoning_level.setter` Ollama bug at lines 514–517; fix `stream_run` missing `_persist_session()` at lines 1531–1562)
  - Modify: `logicore/runtime/context/tool_output_distiller.py` (stop JSON-wrapping model-visible text; pass structured `meta` + `images`)
- **Risks**: External callers/tests expecting JSON strings from `ToolResult` (see Section 7, Q3).
- **Verification**: Unit tests for `ToolResult`, `NormalizedMessage`, tool-image flushing, Ollama tools+images preservation, Ollama `reasoning_level="off"`, Gemini signature round-trip, capability-vs-safety 400 classification, and async non-blocking `chat()`.

### P1 — Context Engine Parity, Token Calibration & Unified State
- **Goal**: Bring `logicore/runtime/context/experiment/` to full post-Dec-13 `context_agent` parity, unify config surfaces, remove `TEXT-ONLY HARNESS NOTES`, and wire `MaintainPass` telemetry.
- **Files**:
  - Upgrade (in `logicore/runtime/context/experiment/` or promoted directly into `logicore/runtime/context/core/`): `config.py`, `context/{manager,view,limits,message,token_counter,summarizer,trace}.py`, `context/strategies/{repair,freshness,dedupe,clear,compact,emergency}.py`, `state/{file_tracker,working_state,visual_memory}.py`, `storage/session_store.py`, `utilities/{text,files,file_text,html_text,formatting}.py`
  - Create: `logicore/runtime/context/telemetry.py` (`MaintainPass` + report hooks)
  - Modify: `logicore/runtime/model_profile.py` & `logicore/agent/base.py` (unify single `ContextConfig`; sync `update_context_policy()` to live `ContextManager`)
  - Retire: `experiment_adapter.py`'s `== TEXT-ONLY HARNESS NOTES ==` and `os.stat` metadata guessing (keep thin shim only if needed during P1→P3 transition)
- **Dependencies**: P0 (`ToolResult.meta`/`images`, `NormalizedMessage.reasoning`).
- **Verification**: Port `context_agent` context/memory tests — Indic 2.2 tok/char counting, delta-pair `image_scale` calibration, pixel-first clearing inside `keep_units`, eviction epoch advancement on clear/compact, `edit_span` freshness, image-SHA dedup, `archive_index`, `distill_overflow`, `summarizer` `_image_note` + 400 retry, `VisualMemory.keyframe_shas()` demotion order, and `SessionStore` traversal-safe attachments + Unicode search.

### P2 — End-to-End Vision Pipeline
- **Goal**: Make vision work identically across direct user attachments, `view_image` tool calls/crops, dedicated `vision_model` routing, and compaction recovery.
- **Files**:
  - Create: `logicore/utilities/images.py` (Pillow preprocessing: EXIF transpose, `auto`/`high`/`low` caps, crop-before-downscale, 4:4:4 JPEG q92 >900KB, SHA-16 descriptors)
  - Create: `logicore/tools/vision.py` (`view_image` with `pixels`/`rel1000` crops, Unicode/mojibake filename ws fallback, attachment persistence — **no** `inspect_preview`)
  - Modify: `logicore/agent/input_enricher.py` (preprocess & store user images as attachment descriptors instead of raw unresized paths)
  - Modify: `logicore/document/image.py` (vision-first when active provider or `vision_model` supports `VISION`; OCR fallback when text-only)
  - Modify: `logicore/agent/chat_orchestrator.py` (wire `vision_enabled`, `image_loader`, `vision_model` routing, and capability-vs-safety 400 strip-and-retry)
- **Dependencies**: P0 + P1.
- **Verification**: E2E tests covering attached high-res PNG→JPEG downscale, `view_image` full & `rel1000` crop, `view_image` Unicode filename fallback, `vision_model` fallback for text-only main model, image-clear → re-view epoch flow, and OCR fallback when `VISION` is unavailable.

### P3 — Core Agent Loop, Recovery, Parallelism & Semantic Loop Guards
- **Goal**: Decompose `context_agent/agent.py`'s intelligence cleanly into `ChatOrchestrator`, replacing competing legacy guardrails while keeping Logicore's hooks, streaming, approvals, and MCP.
- **Files**:
  - Create: `logicore/agent/shell_classifier.py` (OS-agnostic POSIX + PowerShell + cmd read/mutation/noop regex classifiers)
  - Create: `logicore/agent/parallel_batcher.py` (`asyncio.gather` / `ThreadPoolExecutor` batching for `is_concurrency_safe()` tools + OS-agnostic read-only bash, thread-local `ctx.cap`)
  - Create: `logicore/agent/tool_call_parser.py` (XML/Hermes + fenced-JSON `<tool_call>` fallback + `__invalid_json__` structured repair payloads)
  - Create: `logicore/agent/semantic_loop_guard.py` (canonical path/cmd normalization, eviction-epoch invalidation, `turn_ranges` line coverage across `read_file`/`bash`/`search_text`, cross-spelling digest dedup, period 2–4 oscillation, mutation-surviving `result_ledger`, image-eviction loop guard `image_views_exact`)
  - Create: `logicore/agent/turn_recovery.py` (latest-turn-only reasoning echo dropped on loop/parrot, `IncompleteOutput` `server_capped` vs budget-raisable escalation + partial-text salvage + `write_file_chunked` hint, `tools=None` approach-pivot reflection `max_loop_pivots=2`, narrated-next-step retry `_MAX_NARRATED_RETRIES=2`, premature-finish guard, step-health nudges, soft-step goal checkpoints, free bookkeeping allowance `_MAX_FREE_BOOKKEEPING=6`)
  - Modify: `logicore/agent/chat_orchestrator.py` (remove double `ProgressiveCompressor` pass; gate off/replace overlapping `LoopDetectionEngine`, `ToolCallGuardrailController`, `OperationalMemoryManager`, `FeedbackHandler` while keeping `HookSystem`, `StreamEmitter`, `ToolExecutor` approvals & `error_classifier`)
- **Dependencies**: P0 + P1 + P2.
- **Verification**: Simulated multi-turn loop tests (oscillation, re-read after clear vs redundant re-read, Windows PowerShell + POSIX parallel batching, `server_capped` recovery, XML tool-call fallback, approach-pivot reflection, narrated-next-step retry, approval prompt preservation under parallel batching).

### P4 — Tools, Prompt Diet, Cross-OS Hardening & Unified Multi-Skill System
- **Goal**: Give the model clean, concise instructions, cross-OS reliability, scalable safe skills, chunked file creation, and compaction-proof memory tools.
- **Files**:
  - Modify: `logicore/config/prompts.py` (trim duplicated schema prose; add `build_runtime_env_block()` dynamic OS/shell/userland block; port lean behavioral rules; strip BSD static note & web-UI preview wording)
  - Modify: `logicore/tools/filesystem.py` (`meta` fidelity, whitespace/line-prefix tolerance, atomic writes, CRLF/BOM, canonical cross-OS paths, add `write_file_chunked` using async Logicore gateway factory)
  - Modify: `logicore/tools/bash.py` & `logicore/tools/execution.py` (clean non-JSON header, benign exit-1 incl. PS equivalents, early-pipe 141, UTF-8 boundary trim, stderr tail, cross-OS process-tree kill, safe `cwd=` Popen arg instead of quote interpolation, OS-agnostic host-scan/bad-`cd` guards, fix `r'at\s+'` regex at `bash.py:67`)
  - Create: `logicore/tools/memory.py` (`update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history` — reconciled with `plan.py`/`notes.py`/V2 `task_*` per Section 7)
  - Modify: `logicore/tools/web.py` (port spill-and-page truncation for `url_fetch`, keep `_validate_url_safety`)
  - Modify: `logicore/tools/registry.py` (`__invalid_json__` diagnostics, traceback-preserving truncation, accurate `is_read_only`/`is_concurrency_safe`/`is_destructive` flags across all tools, register `view_image`, `write_file_chunked`, memory tools)
  - Create: `logicore/skills/installer.py` (GitHub tree/blob/raw + URL bundle installer, symlink/traversal guards, allowlisted artifact listing, no exec on install)
  - Modify: `logicore/skills/loader.py`, `logicore/tools/skill_loader.py`, `logicore/agent/base.py:642-681`, `logicore/agent/chat_orchestrator.py:1569-1579` (multi-root `load_skill` beyond `defaults/`, JSON-quoted untrusted metadata framing, generic non-doc-hardcoded wording, append-safe late skill injection preserving KV cache)
- **Dependencies**: P0–P3.
- **Verification**: Cross-OS unit matrix (macOS/Linux + mocked Windows PowerShell), `write_file_chunked` truncation continuation + syntax check, `url_fetch` SSRF + spill test, `skill_install` traversal/symlink rejection, KV-cache-safe `load_skill` prefix stability check.

### P5 — Variants, Dead-Code Cleanup & End-to-End Verification
- **Goal**: Expose clean unified APIs across all agent variants, delete obsolete code, and benchmark end-to-end intelligence/cost/latency.
- **Files**:
  - Modify: `logicore/agent/variants/{basic,smart,copilot,mcp}.py` (expose unified `context_*`, `vision_model`, `reasoning_level`, `save_transcripts` kwargs cleanly)
  - Delete (after test confirmation): `logicore/runtime/context_legacy/`, `logicore/context_engine/`, unused v2 `stages/`/`engine.py`/`shadow.py`/`flags.py`, `ContextOwnershipAdapter`, retired `experiment_adapter.py`, overlapping legacy guardrail code superseded in P3
  - Add/Run: expanded `test_cases/` suite (existing `test_experiment_context.py`, `test_openai_compatible.py`, `test_read_file_args.py` + new vision, recovery, semantic loop-guard, OS-agnostic shell, and multi-skill suites)
- **Dependencies**: P0–P4.
- **Verification**: Full pytest suite pass + side-by-side latency/token/task-completion check on representative text, coding, multi-skill, and vision tasks.

---

## 7. Confirmed Decisions, Log & Status

### Phase P5 — Completed & Verified
- **Unified Agent Variant APIs & Dead-Code Cleanup** (completed across prior session `3b5f85c8` + resumed here):
  - Deleted dead `logicore/runtime/context_legacy/` package and removed dead `_context_ownership` instantiation on `Agent`.
  - Unified P1–P4 kwargs across `Agent`, `BasicAgent`, `SmartAgent`, `CopilotAgent`, and `MCPAgent` (`context_policy`, `context_profile`, `context_services`, `context_mode`, `vision`, `vision_model`, `reasoning_level`, `save_transcripts`, `custom_instructions`, `skill_roots`).
  - Preserved `logicore.context_engine` compatibility barrel; resolved packaging/runtime drift: added PEP 561 `logicore/py.typed`, fixed `RuntimeConfig` settings import-order & boolean default return bug in `logicore/runtime/config.py`, and parameterized SQL query in `logicore/storage/db/postgres.py`.
  - Fixed `ProviderCapability.TOOL_CALLING` → `ProviderCapability.TOOLS` typo in `test_cases/p5/test_p5_variants_and_handover.py`.
- **Open-Source Developer Documentation, Handover & LangChain-Style API Reference**:
  - [ARCHITECTURE.md](ARCHITECTURE.md): concise repository map, runtime env flags, parallel batching policy, and verification commands.
  - [docs/README.md](docs/README.md): overview, 5-line quick start, documentation map, and "Pick Your Starting Point" matrix.
  - [docs/getting-started.md](docs/getting-started.md): installation, all 6 providers, variant selection, modular prompts, approvals, streaming, env flags.
  - [docs/api-reference.md](docs/api-reference.md): complete LangChain-style reference covering every public `ABC`, `Protocol`, dataclass, and data contract extracted directly from source AST (exact types, defaults, return payloads, fail-closed safety overrides, subclass examples, and a LangChain → Logicore concept map across Agents, Tools, Providers/Gateways, Streaming/SSE, Hooks/Permissions, 3-Plane Context/Memory/Config, Loop Guard/Parallelism/Recovery, Prompts, Skills/Document Handlers, Storage/Tasks/Notifications/MCP).
  - [docs/architecture-and-runtime.md](docs/architecture-and-runtime.md): Mermaid request lifecycle, 3-plane memory, P3 loop guard & recovery, conservative parallel execution policy, cross-OS & security boundaries.
  - [docs/skills-and-tools.md](docs/skills-and-tools.md): built-in tool catalog, safety flags, 7 `ToolRegistry` presets, `@tool` vs `BaseTool`, multi-root `SKILL.md` discovery & safe URL bundle installer.
  - [docs/case-studies-and-recipes.md](docs/case-studies-and-recipes.md): 7 positive + negative domain case studies (RAG, News/Web, Financial Advisor, Educator, Coder, Hybrid Vision, Long-Running Memory) + verified test matrix.
  - [README.md](README.md): fixed stale doc links to point to live `docs/` files + `ARCHITECTURE.md` and corrected `Agent.chat()` return example (`str`, not `response["content"]`).
- **Tests**:
  - Offline core suite (`p5/`, `p4/`, `p3/`, `p2/`, `p1/`, `p0/`, `context/`, `providers/`, `tools/`, `TestRuntimeConfig`, `TestSQLInjection`): **224/224 passed** (including `TestRuntimeConfig::test_from_settings_classmethod` after boolean-default fix; `test_p5_variants_and_handover.py` re-verified: **9/9 passed in 0.39s**).
  - Live 4-variant × 4-provider E2E (`LOGICORE_LIVE_TESTS=1 test_cases/p5/test_p5_live_providers.py`, run in prior session `3b5f85c8`): **4/4 passed** (`BasicAgent`/Groq `openai/gpt-oss-20b` re-verified after `\u202f` NBSP assertion fix in `2.90s`; `SmartAgent`/Gemini `gemini-3.1-flash-lite`, `CopilotAgent`/Azure `DeepSeek-V4.1-Flash-1017`, `MCPAgent`/Ollama `nemotron-3.5-bolt:e4b` all passed in `44.20s`).
  - Pre-existing unrelated `test_duplicate_detection.py` findings noted (outside P5 scope): duplicate `_clip` in legacy v2 `render.py:15` vs `stages/compact.py:29` and lazy `__all__` exports in `logicore/memory/__init__.py`.

### Phase P4 — Completed & Verified
- **Part 1 — Prompt Diet, Modular Templates & Dynamic Runtime OS Block**:
  - `logicore/config/prompts.py`: cut default prompts from ~6.5k–7.3k tokens down to ~740–760 tokens (`general`, `engineer`, `copilot`, `mcp`), `minimal` (~162 tok), `smart_solo` (~55 tok with no tools). Added `SUMMARIZER_SYSTEM`, OS-agnostic `CORE_BEHAVIOR_RULES`, modular `PROMPT_TEMPLATES` (`minimal`, `default`, `general`, `engineer`, `copilot`, `research`, `coder`, `mcp`), `build_runtime_env_block()` (dynamically detects Windows/macOS/Linux, shell, path sep, temp dir, Python executable, workspace root), and `build_modular_prompt()`. Preserved all exported public helper signatures.
  - `logicore/config/prompt_builder.py`: updated stale names (`file_edit`→`edit_file`, `file_write`→`write_file`, `web_fetch`→`url_fetch`), replaced static Windows prose with `build_runtime_env_block()`, added `workspace_root` and `custom_instructions`.
  - `logicore/agent/base.py`, `variants/smart.py`, `variants/copilot.py`: wired `workspace_root`, `custom_instructions`, and `skill_roots` into `Agent` and prompt assembly.
- **Part 2 — Filesystem Fidelity & Parallel `write_file_chunked`**:
  - Created `logicore/utilities/file_text.py` (CRLF/UTF-8 BOM preservation, binary/invalid-UTF-8 refusal via `TextFileError`).
  - Upgraded `logicore/tools/filesystem.py`: `ReadFileTool` (`offset`/`limit`/`start_char` aliases, binary refusal, `meta`), `WriteFileTool` (`append=True`, atomic write via `atomic_write_bytes`, CRLF/BOM preservation, `meta`), `EditFileTool` (kept both line-range & `old_text` modes + read-before-edit gate; added combined line-prefix stripping + trailing-whitespace relaxed matching, `difflib` closest-line hint, ambiguity refusal, atomic write, CRLF/BOM preservation, `meta["edit_span"]`), `DeleteFileTool.is_destructive()=True`, `SearchFilesTool` `validate_path`, `is_read_only()`/`is_concurrency_safe()` flags across read/list/search tools.
  - Added `WriteFileChunkedTool` (`write_file_chunked`: parallel `ThreadPoolExecutor` section generation, truncation continuation, `_strip_outer_fence`, `_stitch_overlap`, Python/JSON `_syntax_check`, atomic write/abort on failure). Wired thread-safe `_build_chunk_llm_factory()` in `ChatOrchestrator._build_tool_context()`.
- **Part 3 — Cross-OS `bash` Hardening, `url_fetch` Spill-and-Page & Registry Safety Flags**:
  - `logicore/tools/execution.py`: clean status headers (`[bash exit <code> | <dur>s | cwd <disp>]`, `exit 1 (no matches/diff)`, `exit 0 (pipe closed early)`, `timeout after <N>s`), last-clause-only `_is_benign_exit1` (POSIX + PowerShell `Select-String`/`sls`/`Compare-Object` + `cmd` `findstr`/`fc`, never masking hard errors), early-pipe `141`, OS-agnostic host-scan & bad-`cd` guards (preserving valid workspace temp dirs like `/var/folders/...`), redundant leading `cd` stripping.
  - `logicore/tools/web.py`: kept SSRF guard on `UrlFetchTool`; added `offset_chars`/`limit_chars` pagination + spill-to-disk to `session_store.spill_dir` when content exceeds cap; set `is_read_only()`/`is_concurrency_safe()` on `web_search`/`url_fetch`/`image_search` (preserving `APPROVAL_REQUIRED_TOOLS` gating).
  - `logicore/tools/registry.py`, `document.py`, `datetime.py`, `media.py`, `bash.py`: registered `write_file_chunked` and memory tools (`memory` category, `smart`/`copilot` presets, `lightweight` includes `write_file_chunked`), audited `is_read_only()`/`is_concurrency_safe()`/`is_destructive()` flags (dynamic `is_read_only_bash()` on `BashTool`).
- **Part 4 — Compaction-Proof Working Memory Tools**:
  - Created `logicore/tools/memory.py` (`UpdatePlanTool`, `MarkMilestoneTool`, `SaveNoteTool`, `SearchHistoryTool`, `ReadHistoryTool`) wired to `ToolContext` (`cfg`, `working_state`, `session_store`, `turn_start_seq`). Exposed `turn_start_seq` in `ExperimentContextAdapter.get_session_context()`. Existing `plan.py`, `notes.py`, and `task_*` tools untouched.
- **Part 5 — Unified Multi-Root KV-Cache-Safe Skill System**:
  - Created `logicore/skills/installer.py` (GitHub tree/blob/raw + generic URL bundle installer, `safe_relpath`, symlink/traversal rejection, `ALLOWED_SUFFIXES`/`BLOCKED_SUFFIXES`, size caps, no 50-skill cap, zero exec on install, tolerant frontmatter parser, JSON-quoted `format_skills_prompt_lines()`, `discover_skill_roots()`).
  - Upgraded `logicore/tools/skill_loader.py` (`LoadSkillTool` searches all registered skill roots, rejects traversal/symlinks, lists safe non-symlink artifacts in `meta`, generic non-doc-hardcoded wording, `is_read_only()`/`is_concurrency_safe()`=True).
  - Updated `logicore/agent/base.py` (`_get_skill_roots()`, injection-safe JSON-quoted `_build_skills_prompt_section()`) and `logicore/agent/chat_orchestrator.py` (removed mid-turn `_rebuild_system_prompt_with_tools()` on `load_skill` to preserve KV/prefix cache & budget calibration; appends concise active-tools note when new skill tools are registered).
- **Tests**:
  - Offline P4 (`test_cases/p4/test_p4_{beginner,intermediate,complex}_user.py`): **37/37 passed in 0.69s** (incl. RAG, Financial Advisor, Educator, Coder library scenarios with custom tools/skills, positive + negative cases, and parallel independence guarantees across `read_file`, `search_files`, `url_fetch`, `web_search`).
  - Full offline regression (`p4/`, `p3/`, `p2/`, `p1/`, `p0/`, `context/`, `providers/`, `tools/`): **199 passed, 6 skipped (live opt-in), 0 failed in 23.49s** (plus `TestConfigPrompts`: **9/9 passed**).
  - Live 4-provider E2E (`LOGICORE_LIVE_TESTS=1 test_cases/p4/test_p4_live_providers.py`, real LLM calls, zero mocks): **4/4 passed in 33.24s**:
    - **Groq (`openai/gpt-oss-20b`, default lean `coder` prompt)**: PASSED (`RED-11`, `BLUE-22`, `GREEN-33`, `summary.txt` written & verified; ~8k TPM stall eliminated).
    - **Google (`gemini-3.1-flash-lite`, RAG agent)**: PASSED (`[DOC-42]` cited + Mars colony policy reported not found).
    - **Azure (`DeepSeek-V4.1-Flash-1017`, Financial Advisor + `fin-compliance` skill)**: PASSED (skill loaded, `$14,693.28` calculated, `"Not licensed financial advice."` included).
    - **Ollama local (`nemotron-3.5-bolt:e4b`, News agent)**: PASSED (parallel `news_lookup` returned `HEADLINE-PY` & `HEADLINE-RS`).
  - Pre-existing unrelated `test_readiness.py` drift noted (outside P4 scope): missing `logicore.SessionManager`, `settings.paths`, `logicore/py.typed`, `mcp.json`, and `logicore/session/__init__.py`.

### Phase P3 — Completed & Verified
- Decomposed `context_agent/agent.py`'s intelligence cleanly into 4 focused modules wired into `ChatOrchestrator`:
  1. `logicore/agent/shell_classifier.py` (OS-agnostic POSIX + PowerShell + `cmd` read/mutation/no-op classifiers, cross-OS candidate files & `canonical_path` with `base_dir=workspace_root`, range extraction incl. `sed`/`head`/`tail`/`cat`/`Get-Content -TotalCount|-Tail`/`type`, output noise normalization; also fixed command-position `cmd` mutation regex avoiding `README.md`, fd-redirection stripping before `split_shell_segments`, and `open('a.py')` vs write-mode regex in `is_python_read_probe`).
  2. `logicore/agent/tool_call_parser.py` (Qwen/Hermes XML `<tool_call>` + JSON `<tool_call>` + fenced JSON fallback via `extract_tool_calls_from_text`, `allowed_tools` whitelist, `normalize_tool_calls` preserving `extra_content`/`thought_signature`, `strip_stray_tool_markup`, `strip_truncated_tool_call_tail`, and `__invalid_json__` truncation/`}{`-collision self-repair diagnostics).
  3. `logicore/agent/semantic_loop_guard.py` (Logicore + `context_agent` parameter aliases, eviction-epoch invalidation, `turn_ranges` line coverage, cross-spelling digest dedup, `param_counts`, period 2–4 oscillation ignoring parallel same-turn calls, mutation-surviving `result_ledger`, `image_views_exact` surviving `clear_images()`, real & partial `bash` mutation tracking updating `FileTracker` + `FreshnessStrategy.mark_stale`, block expiry, benign exit-1 exemption, `start_line=` offset hints).
  4. `logicore/agent/parallel_batcher.py` (`asyncio.gather` bounded by `parallel_read_workers=4`, `BaseTool.is_concurrency_safe()` + stateless read-only + OS-agnostic read-only `bash`, key-collision batch splitting, sequential singleton batches for uncached approval-required calls so prompts never overlap and `ALLOW_SESSION` propagates immediately, isolated per-call `ToolContext.cap`, exception isolation, original-order finalization).
  5. `logicore/agent/turn_recovery.py` (latest-turn-only reasoning echo dropped on loop/parrot, `IncompleteOutput` `server_capped` vs budget-raisable retries + partial-text salvage + `write_file_chunked` hint, reasoning-only truncation retries, `tools=None` approach-pivot reflection `max_loop_pivots=2`, narrated-next-step retry `_MAX_NARRATED_RETRIES=2`, premature-finish guard, step-health nudges, soft-step goal checkpoints, free bookkeeping allowance `_MAX_FREE_BOOKKEEPING=6`, `mechanical_wrap_up` fallback).
- Additional fixes surfaced & verified in P3:
  - `logicore/providers/availability.py` & `logicore/gateway/resilient.py`: fixed HTTP `413` / payload-too-large / context-length / `IncompleteOutput` retrying 5× (and `report_failure()` returning `UNKNOWN` for unregistered provider IDs); guarded `chat_stream` `"incomplete"` transport retry from firing on `IncompleteOutput` / non-transport HTTP errors.
  - `logicore/runtime/context/experiment_adapter.py` & `compat.py`: added `force_compact()` (using `clear_old_outputs` → `compact` → `emergency(lim)`) for reactive `COMPRESS_CONTEXT`, replacing `ProgressiveCompressor` on the default path; exposed `working_state` and `history` in `get_session_context()`.
  - `logicore/tools/filesystem.py` & `logicore/agent/tool_executor.py`: bypassed `[FILE_READ_CACHED]` stub when `FileTracker.eviction_epoch(abs_path) > 0`; excluded mutable filesystem/session-scoped tools from the mtime-blind global `result_cache` (separate from approval caching).
  - `logicore/agent/chat_orchestrator.py`: removed proactive double `ProgressiveCompressor` pass; gated legacy `ToolCallGuardrailController`, `LoopDetectionEngine`, `OperationalMemoryManager`, and duplicate failure-hint spam behind `LOGICORE_LEGACY_GUARDRAILS=1` (off by default); kept `HookSystem`, `StreamEmitter`, `ToolExecutor` approvals, `FeedbackHandler` user corrections, telemetry, walkthrough, and `load_skill`; fixed `set_current_emitter(None)` in `finally` and `args.get("file_path") or args.get("path")`.
- **Tests**:
  - Offline: `162/162` passed in `23.21s` (`test_cases/p3/` 62 tests + `p2/`, `p1/`, `p0/`, `context/`, `providers/`, `tools/`).
  - Live 4-provider E2E (`test_cases/p3/test_p3_live_providers.py`, real LLM calls, no mocks):
    - **Azure (`DeepSeek-V4.1-Flash-1017` Responses)**: PASSED (parallel 3-file read, `write_file`, verified once).
    - **Google (`gemini-3.1-flash-lite`)**: PASSED (all 3 codes written & verified).
    - **Ollama (`nemotron-3.5-bolt:e4b` local)**: PASSED (all 3 codes written & verified).
    - **Groq (`openai/gpt-oss-20b`)**: Default ~6,539-token pre-P4 system prompt exhausted Groq free tier's ~8k TPM cap on turn 1 (`mechanical_wrap_up` cleanly reported partial disk progress); with a compact system prompt (P4 preview), PASSED 6/6 calls in `34.27s` using `7,261` total input tokens (`RED-11`, `BLUE-22`, `GREEN-33`, written & verified).
- **Note for P4**: Trimming the bloated ~6.5k-token default system prompt (`prompts.py` diet + dynamic OS block) will unlock full Groq free-tier headroom and speed up local Ollama; `InputEnricher` also strips absolute paths from user prose into `<auto_reference_...>` tags (pre-existing — verify during P4 prompt/tool cleanup).

### Phase P2 — Completed & Verified
- Created `logicore/utilities/{__init__,images}.py` (Pillow EXIF transpose, `auto`<=1568px / `high`<=3072px / `low`<=1024px, native-resolution crop-before-downscale, small PNG lossless / >900KB PNG → 4:4:4 JPEG q92 fallback, SHA-16 descriptors, `to_data_url`).
- Created `logicore/tools/vision.py` (`ViewImageTool`, `pixels`/`rel1000` native-res crops, Unicode/mojibake whitespace fallback, active `ToolContext.workspace_root` boundary enforcement with zero global leakage, `VisualMemory.record_frame`; **no** `inspect_preview`). Registered `view_image` in `ToolRegistry` (`SAFE_TOOLS`, `smart`/`copilot`/`lightweight` presets, `vision` category), added `contextvars` `ToolContext` helpers in `logicore/tools/base.py`, and excluded `view_image` from global cross-session `result_cache` in `ToolExecutor`.
- Upgraded `InputEnricher` (preprocess local images, OCR fallback when text-only), `ImageHandler` (vision-first metadata + `view_image` hint; OCR strictly text-only fallback), `VisualMemory.render()` (surfaces chronological `VISUAL TIMELINE` when 2+ frames exist across turns while keeping single-image tasks quiet), `ContextEngineAdapter` (forwards `agent_vision_enabled`, `get_session_context`, `record_usage`, `note_vision_event`), `ExperimentContextAdapter` (full-hash `_msg_key()` eliminating base64 prefix collisions across temporal frames, `_extract_user_images()` persisting user attachments into `SessionStore/attachments/` + `VisualMemory` with invalid/remote URL passthrough, live `record_usage()` delta-pair `image_scale` calibration), `Agent` (`vision`/`vision_model`/`get_vision_gateway()`), and `ChatOrchestrator` (fixed multimodal content-part lists being flattened onto `session.messages` without `role`; wired `ToolContext`, `vision_model` routing, and capability-vs-safety 400 strip-and-retry).
- Generic provider/gateway fixes surfaced by live E2E tests:
  - `OllamaProvider`: auto-detects `ProviderCapability.VISION` from `client.show()` `capabilities` (explicit override honored).
  - `OllamaGateway` + `experiment_adapter._normalize_calls`: added `_normalize_ollama_tool_calls()` across all 4 return paths (`chat`, `chat` sanitized retry, `chat_stream`, `chat_stream` sanitized retry) so raw SDK `ToolCall` objects are never dropped.
  - `AzureProvider` + `AzureGateway`: added `MODEL_TYPE_RESPONSES` routing for non-classic `/openai/v1` and `/responses` AI Foundry endpoints (delegating to `OpenAIGateway` Responses API with deferred tool-image flush).
  - `OpenAIGateway`: added `_extract_responses_instructions_and_input()` moving `role="system"` into top-level `instructions` and tagging message items with `type: "message"` (canonical Responses API contract; fixed HTTP 400 on both Azure AI Foundry `DeepSeek-V4.1-Flash-1017` and Groq `qwen/qwen3.8-27b`).
  - `GeminiGateway`: added `_flush_deferred_gemini_images()` so tool-returned images never crash `Part.from_function_response(response=...)` and flush in call order into a trailing `user` `Content`.
- **Tests**:
  - Offline: `100/100` passed (`test_cases/p2/`, `p1/`, `p0/` offline, `context/`, `providers/`, `tools/`).
  - Live 4-provider E2E (`test_cases/p2/test_p2_live_providers.py`, real LLM calls, no mocks):
    - **Azure (`DeepSeek-V4.1-Flash-1017`)**: PASSED all 3 modalities (`COBALT-77`, `4291`/`Green`, 4-frame `LEFT → MID-LEFT → MID-RIGHT → RIGHT`, `view_image`, `frames=7`).
    - **Google (`gemini-3.1-flash-lite`)**: PASSED all 3 modalities (`COBALT-77`, `4291`/`Green`, 4-frame `left-to-right`, `view_image`, `frames=7`).
    - **Groq (`openai/gpt-oss-20b` + hybrid `gemini-3.1-flash-lite` `vision_model`)**: PASSED (`STORED` → `AMBER-19`, hybrid vision returned `4291` & `Green`).
    - **Ollama (`nemotron-3.5-bolt:e4b` local)**: PASSED all 3 modalities in 84.6s (`COBALT-77`, `4291`/`Green`, 4-frame `left-to-right`, `view_image`, `frames=11`, zero loops).
- **Follow-ups flagged for P3/P4**:
  - `ResilientGateway` classifies HTTP `413` as `unknown` and retries repeatedly instead of failing fast (fix in P3 retry consolidation).
  - Default ~45k-char system prompt (`7,339` tokens) exceeds Groq free tier's `7,000` ITPM cap on `qwen/qwen3.8-27b` (fix in P4 prompt diet).
  - Note: local Ollama `nemotron-3.5-bolt:e4b` echoed `### Walkthrough Summary` slightly verbosely because `generate_walkthrough` wasn't the only prompt cue — clean prompt diet in P4 will also speed up local models noticeably.

### Phase P1 — Completed & Verified
- Directly copied 21 post-Dec-13 core files from `context_agent` into `logicore/runtime/context/experiment/` (`config.py`, `context/{manager,message,view,token_counter,trace,summarizer,telemetry,report}.py`, `context/strategies/{clear,compact,dedupe,emergency,freshness}.py`, `state/{file_tracker,visual_memory,working_state}.py`, `storage/session_store.py`, `llm/reply.py`, `tools/result.py`, `utilities/text.py`), keeping minimal wiring only:
  - Preserved `DEVIATIONS.md` #4 (`view.py` injectable `workspace_root`, fixed str vs callable crash), #5 (`message.py` `_meta["parts"]` + `gemini_content` + `tool_call_ids` + `thought_signature`), #6 (`save_transcripts=False`, `show_context=False`, neutral defaults).
  - Stripped `SkillStore` missing import, `WEB_FILES_ROOT` web-session block, and macOS `computer_enabled` GUI block from `view.py`.
  - Clean 3-modality memory separation: Text (`FileTracker` + optional `vfs_version_fn`, `WorkingState` text fields), Visual (`VisualMemory` + `SessionStore/attachments/`), Temporal (`SessionStore` episodic/spills/transcripts + `MaintainPass` telemetry); added atomic `ContextManager.reset_all()` and `memory_snapshot()`.
  - Updated `experiment_adapter.py` (no `TEXT-ONLY HARNESS NOTES` when provider supports `VISION`, honest fallback when text-only; `sync_policy()` wired from `Agent.update_context_policy()`; native `_meta`/`images` ingestion alongside legacy JSON envelope fallback; `_GatewaySummarizerLLM` signature-safe `temperature`/`reasoning_effort` forwarding) and `chat_orchestrator.py` (forwards tool `_meta`/`images`/`ok` onto `session.messages`).
- **Tests**: `84/84` offline tests passed in `11.4s` (`test_cases/p1/test_p1_{beginner,intermediate,complex}_user.py` + `p0/` + `context/` + `providers/` + `tools/`). Live Groq + Ollama verification executed after offline pass.

### Phase P0 — Completed & Verified
- Upgraded `ToolResult` (`meta`, `capped`, `images`, `ok`, `text`, `ToolContext`), clean non-JSON default in `ToolOutputDistiller`, `NormalizedMessage` (`reasoning`, `reasoning_tokens`, `thought_signature`, `server_capped`, `is_truncated`), `ProviderGateway` (`temperature`, `reasoning_effort`, `stop`, `_flush_deferred_tool_images`, `invalid_json_args`), and `gateway/errors.py` (capability-vs-safety 400).
- Fixed `OpenAIGateway` (non-blocking `chat()`, Responses API tool calls/outputs + plain-string text-only content fixing Groq 400 walkthrough error), `AzureGateway` (`prompt_tokens_details=None` `UnboundLocalError`, deferred image flush), `OllamaGateway` (keep tools with images, `think` mapping), `GeminiGateway` (real `thought_signature` preservation), `ResilientGateway` (default-wired in `Agent`, forwards `think` & params), and `ProviderCapability.VISION` declarations.
- Fixed `ToolExecutor` permission flow (`classify_tool_risk` for unannotated user-defined/skill/MCP tools, removed blind `computer` bypass, `a`/`all` `ALLOW_SESSION` truly suppresses future prompts per session, dual-layer `30s`/`300s` tool timeout on daemon threads) and `execution.py` (`context_agent` `30s`/`300s`/`1 MB` cap, cross-OS process-tree kill, `BackgroundProcessManager.kill_all` deadlock, `cwd` quote bug, `os_name` `UnboundLocalError`, `bash.py` `r'at\s+'` regex).
- Fixed `Agent.reasoning_level` (`off`/`none`/`disabled` → `think=False` on Ollama) and `stream_run` `_persist_session()`.
- **Tool name normalization (completed)**: `SmartBashTool`/`SmartBashParams` → `BashTool`/`BashParams` (also removed dead `purpose`, collapsed `working_dir`/`workdir` → `cwd`, dropped `timeout=60`/`"Minimum 10s"` override), `CreateFileTool`/`create_file` → `WriteFileTool`/`write_file`, `FastGrepTool`/`fast_grep` → `SearchTextTool`/`search_text`.
- **Tests**: 22/22 offline P0 real-world suites passed (`test_cases/p0/test_p0_{beginner,intermediate,complex}_user.py`), live Groq (`openai/gpt-oss-20b`, full tool call + walkthrough) & local Ollama (`nemotron-3.5-bolt:e4b`, `think=False`) passed, existing provider/context/`read_file` suites passed. (3 pre-existing unrelated failures remain in untouched files checked by `test_security_fixes.py`: `telemetry/tracker.py` regex & `storage/db/postgres.py:222` f-string SQL.)

### Unnecessary / Redundant / Dead Options Audited (Slated for P1/P4/P5 Cleanup)
- `Agent.__init__`: `context_services` (no-op), `context_policy`/`context_profile` (unused v2 scaffolding), `context_mode` (migration switch), overlapping `plan_mode`/`load_plan_tools`, deprecated global `set_task_manager`/`set_agent_id`.
- `config/settings.py`: duplicate `_get_bool` & `_get_int`, dead `toml_section`/`toml_key` params, unused `CONTEXT_*` settings, conflicting `TOOL_EXECUTION_TIMEOUT=60` vs `30s`, legacy `AgentrySettings`/`AGENTRY_MODE`, and app-deployment fields (`ACR_REGISTRY`, `AKS_*`, `SMTP_*`, `SUPABASE_*`, `BLOB_READ_WRITE_TOKEN`).
- Tools/providers: `_BashEngineParams` duplicate `working_directory`/`workdir`, `filesystem.py` `file_path` vs `prompts.py` `path`, `web.py` hidden `query` alias, `ProviderFactory` `endpoint`/`base_url` + `CustomProvider.context_window` overlap, inconsistent variant kwargs (`SmartAgent`/`CopilotAgent`/`MCPAgent`).

### Confirmed Decisions
1. **`write_file` / `search_text` / `BashTool` standardized** (done).
2. **Keep Logicore's permission setup + risk classifier + `All` session grant** (done in P0).
3. **Dual-layer `context_agent` timeout + cross-OS process-tree kill** (done in P0).
4. **Live test order**: cloud first (Groq, passed) → local Ollama (passed) → user's Splash OpenAI-compatible endpoint last.
5. **Real-world beginner/intermediate/complex tests** required for every phase (done for P0).
6. **P1–P5 defaults**: lean `update_plan`/`mark_milestone`/`save_note` + `search_history`/`read_history`, exclude `inspect_preview` & macOS desktop tools from core, disk `FileTracker` + optional VFS hook, `ResilientGateway` default-on, unified storage root with `save_transcripts=False`.
