# Logicore — Modularity, Standards, Persistence & Scripts Audit Report

> **Last Verified:** `2026-12-31`  
> **Repo:** `/Users/rudram/Desktop/Logicore` (`v1.0.3`, branch `cleanup_things`)  
> **Mode:** Live re-audit after Gen 1/2 cleanup (`45` files deleted, `217` `.py` files left in `logicore/`), `S-05`/`S-07` hardening, and Persistent Memory v2 verification (`472 passed, 27 stale/drift failures, 19 live-deselected`; `0` dangling AST imports, `0` runtime regressions).  
> **Companion Audit (Security/Reliability Waves & Fix Log):** [production_readiness_audit.md](file:///Users/rudram/Desktop/Logicore/production_readiness_audit.md)

---

## 1. Status Dashboard: Done vs. Open

| Area | Status | Notes |
|---|---|---|
| P0–P5 migration & docs (`api-reference.md`, `framework-comparison.md`, `contributing.md`) | **DONE** | Zero broken links across `docs/`, `ARCHITECTURE.md`, `README.md` |
| Wave 1 CRITICAL & Medium fixes (`S-01`–`S-03`, `S-10`–`S-15`, `R-01`–`R-05`, `R-07`, `R-11`, `R-18`–`R-21`, `R-24`, `R-26`, `R-28`, `P-01`–`P-05`, `M-05`, `M-07`, `M-08`) | **DONE** | Verified green; `logicore/runtime/context_legacy/` also removed |
| Walkthrough removal | **DONE** | Completely removed across `base.py`, `chat_orchestrator.py`, `experiment_adapter.py` (0 hits) |
| Modular Storage Overhaul (`SqliteBackend`, `LocalMediaBackend`, pluggable `DatabaseBackend`/`MediaBackend` ABCs, registry helpers, `StorageManager.from_backends`) | **DONE** | Built-in local backends only (`SqliteBackend` + `LocalMediaBackend`); removed `PostgresBackend`/`CloudDatabaseBackend`/`S3MediaBackend`/`CloudMediaBackend`; minimal plug-in ABCs (9 core DB methods + default `load_metadata`, 4 core Media methods) with `isinstance` validation, registry helpers, and `close()` on both tiers; `env.py` deprecation warning & `scripts/chat_with_storage.py` kwargs fixed; 33/33 storage & wave-2 tests passing |
| Persistent Memory v2 (`logicore/memory/`) | **DONE** | Opt-in `PersistentMemory` plugin (`agent.use(...)`), zero disk/threads when unattached, **49/49** `test_cases/memory_v2/` pass. **`S-17` CLOSED:** `touch_last_accessed()`/`_process_touch()` confined + locked (`entries/` only, never resurrects archived/deleted files), `pending_jobs.jsonl` outbox serialized with `_outbox_locked()`, `locked()` uses re-entrant in-process `threading.RLock` + outermost `fcntl.flock`, `_process_extract()` calls `_call_llm_text(..., retry=False)` to eliminate double-retry multiplier, and all 24 silent `except: pass` blocks replaced with debug/warning logging. |
| Unified Async Streaming Object (`AgentRunResult`, `StreamEmitter`, `agent.astream`, `ProviderGateway.stream`, `sse_server.py`, `make_console_stream_handler`) | **DONE** | `__aiter__`, `.tokens()`, `.reasoning()`, `.to_sse()`, `.text`, `.usage`, bounded queue (`maxsize=1024`), `call_soon_threadsafe`, `sse_server.py` fixed; legacy `chat(stream=True, streaming_funct=...)` and `callbacks["on_token"]` removed across `Agent`, `ChatOrchestrator`, `BasicAgent`, `MCPAgent`, and `CopilotAgent`; `BasicAgent.astream()` added; all 8 duplicated `make_stream_handler()` helpers consolidated into `logicore.stream.make_console_stream_handler()`. Preserved active dependencies: `set_callbacks(on_tool_approval/on_tool_start/on_tool_end/on_final_message)`, gateway-layer `chat_stream(on_token=..., on_event=...)`, and `Agent.stream_sync(..., on_token=...)`. |
| Wave 2 HIGH fixes (`S-04`–`S-09`, `R-06`, `R-08`–`R-17`) | **MOSTLY DONE** | `S-04`–`S-09` (incl. `providers/utils.py` & `tool_executor.py` `os.environ` fix), `S-16` (removed), `R-08`–`R-14`, `R-16` (superseded by v2), `R-17` closed. **Residual open:** `R-06` (`execution_log`/`_task_manager`/`_capture_ctx`), `R-15` (sync `pricing.py:332,403`, `ollama_gateway.py:436`, `_persist_session`, 3 `get_event_loop()` calls) |
| Gen 1 / Gen 2 Dead-Code Retirement (`GENERATION_CLEANUP_PLAN.md`) | **DONE (`0` dangling AST imports)** | `45` files (~9,987L) removed; `logicore/` trimmed to `217` `.py` files; `god_files` `19→17`, `print()` `89→54`, `except: pass` `182→167`; RAG deps moved to `examples/04_rag/requirements.txt`; `pyproject.toml` `testpaths = ["test_cases"]` fixed |
| Hardcoded NVIDIA API key in `scripts/simple_chat.py` & `chatbot.py` sandbox bypasses | **PARTIAL** | Key removed from `simple_chat.py` (rotate externally + check git history); `chatbot.py` `ALLOW_SESSION` & `startswith` fixed. **Still open:** `chatbot.py:30` deleted `logicore.session` import & `/addtoolfile` `exec_module` |
| **Minimal `Agent.__init__` & core modularity** | **OPEN — HIGH PRIORITY** | **34 args** (`+memory=`); dual `attach_storage()` vs `use()` vs constructor kwargs; `ALWAYS_ON_TOOLS` still injected; 17 god files remain |
| **Import-time side effects & unwanted disk writes** | **OPEN** | `import logicore` (`337 ms`) **still spawns `logicore-cron` daemon thread** & creates `logicore/user_data/`; `experiment_adapter.py:545` still creates `spill/` when `save_transcripts=False` |
| **`scripts/`, `examples/`, stale tests & CI standards gates** | **OPEN** | Root `__init__.py` deleted & `logicore.session` refs cleaned (`P-06` fixed); **27** stale test failures remain; `54` `print()` calls; `143` silent `except: pass` (`0` in `logicore/memory/`); `2` `sys.path` hacks; no `ruff`/`mypy`/`bandit`/`pip-audit` |
| **Repo hygiene confirmations (`deploy/`, `logicore/artifacts/`, `pyproject.toml`)** | **OPEN — Needs Confirm** | Confirm `deploy/` deletions, remove stray `logicore/artifacts/` PNGs, & update `RudraModi360/Agentry` URLs in `pyproject.toml:91-95` (`test_cases/` already removed from `.gitignore`) |

---

## 2. Security Catch (Scripts, Examples & New Cloud Storage)

| Severity | Location | Finding | Status / Action |
|---|---|---|---|
| **CRITICAL** | [simple_chat.py](file:///Users/rudram/Desktop/Logicore/scripts/simple_chat.py#L69-L71) | Hardcoded live NVIDIA API key removed from source (`os.environ.get("NVIDIA_API_KEY")`). | **Fixed in source** — verify key rotation in NVIDIA portal & check git history. |
| **HIGH** | `logicore/storage/db/cloud.py`, `logicore/storage/media/cloud.py` | `_HttpJsonDatabaseBackend` / `_HttpMediaBackend` SSRF, unbounded downloads, and missing `close()`. | **CLOSED (REMOVED)** — deleted along with `postgres.py`/`s3.py`; external stores now plug in via minimal `DatabaseBackend`/`MediaBackend` ABCs, and `StorageManager.close()` invokes `close()` on both `db` and `media`. |
| **HIGH** | [chatbot.py](file:///Users/rudram/Desktop/Logicore/scripts/chatbot.py#L194), `:550`, `:588`, `:646` | `ALLOW_SESSION` sandbox bypass and `startswith` path traversal. | **FIXED** — now uses `os.path.commonpath()` and explicit per-path trust. |
| **HIGH** | [chatbot.py](file:///Users/rudram/Desktop/Logicore/scripts/chatbot.py#L900-L956) | `/addtoolfile` runs `exec_module()` on arbitrary Python and registers every public callable in `dir(module)` (including imports/classes). | **OPEN** — restrict to explicit opt-in & `@tool`-marked functions only. |
| **MEDIUM** | [validate_structure.py](file:///Users/rudram/Desktop/Logicore/scripts/validate_structure.py#L71), [test_01.py](file:///Users/rudram/Desktop/Logicore/examples/verification/test_01.py#L15), [custom_tools_agent.py](file:///Users/rudram/Desktop/Logicore/examples/01_basics/custom_tools_agent.py#L30) | `exec(import_stmt)` on static strings; raw `eval(expression)` in example tool; bypassable `eval(..., {"__builtins__": {}})` in calculator example. | **OPEN** — use `importlib.import_module()` and safe AST arithmetic evaluator / `ast.literal_eval()`. |

---

## 3. Latency, Persistence & Import-Time Side Effects (Re-Verified)

### Fixed Since Last Audit
- **Walkthrough LLM call removed:** 0 references in `base.py`, `chat_orchestrator.py`, `experiment_adapter.py`.
- **`FeedbackDetector` regex fixed:** word-bounded `\b(?:...|no|...)\b` (`feedback_detector.py:325`).
- **`pricing.py` gated & negative-cached:** `chat_orchestrator.py:2815` skips pricing when `telemetry=False` and `debug=False`; `pricing.py` adds `_NEGATIVE_CACHE_TTL=300` and `_ENDPOINT_CACHE`.
- **Lazy task/session directories:** `TaskStore` (`tasks/store.py`) and `SessionProgressWriter` (`tasks/session_progress.py`) no longer create empty dirs on `Agent()` init.
- **Persistence & modular storage overhaul complete:** `create_storage()` missing `Path` fixed; `SqliteBackend` uses `threading.RLock()`, `CURRENT_SCHEMA_VERSION = 2`, and `upsert_telemetry()`; `_persist_session()` hashes VFS files (`_persisted_file_hashes`); `delete_session()` deletes from DB; `FilesystemSnapshotBackend` writes atomically and prunes `session_v{N}.json`; removed redundant `PostgresBackend`, `CloudDatabaseBackend`, `S3MediaBackend`, and `CloudMediaBackend`; simplified `DatabaseBackend` (9 core abstract methods + default `load_metadata`) & `MediaBackend` (4 core abstract methods) for plug-in cloud persistence; fixed inverted `logicore/config/env.py` deprecation warning.

### Still Open (Verified Live on `2026-12-31`)
1. **Import-time daemon thread & disk writes (`import logicore`):** Verified live — importing `logicore` immediately spawns thread **`logicore-cron`** and eagerly instantiates 4 global `ToolRegistry` objects (`logicore/tools/registry.py:337-342`), triggering `notes.py` dir creation under `<pkg>/logicore/user_data/notes/` and `cron_jobs.json` under `<pkg>/logicore/user_data/cron/`. Make `ToolRegistry` instances and `CronService` strictly lazy.
2. **Spill directory created when `save_transcripts=False`:** `logicore/runtime/context/experiment_adapter.py:507` still runs `os.makedirs(store.spill_dir, exist_ok=True)` unconditionally on first prepare.
3. **Prefix-mismatch full state wipe:** `experiment_adapter.py:829` still calls `manager.reset_all()`, wiping `WorkingState`, `FileTracker`, and `VisualMemory`.
4. **Sync blocking HTTP/SDK calls when enabled:** `pricing.py:301` still uses sync `requests.get()` on the event loop when `telemetry=True` or `debug=True`; `ollama_gateway.py:425, 554` still calls sync `client.chat()` in `chat_stream()`; `_persist_session()` in `base.py:568` still runs sync DB/HTTP I/O on the event loop (should offload via `asyncio.to_thread` for remote/cloud backends).

---

## 4. `Agent.__init__` Minimal-Constructor Audit ([base.py](file:///Users/rudram/Desktop/Logicore/logicore/agent/base.py#L51-L101))

**Current state:** **34 parameters** (grew from 31 after adding `memory=None`). `Agent` now mixes **four** competing attachment styles: constructor kwargs (`tools=`, `skills=`, `storage=`, `memory=`), dedicated methods (`attach_storage()`, `add_custom_tool()`, `load_skills()`), setter methods (`set_reasoning_level()`, `set_allow_tools()`), and fluent plugin attachment (`.use(memory)`).

### Senior-Developer Target: Minimal Core Constructor (6–8 Params Max)

**Keep on `Agent.__init__` ONLY standard core config (6–7 args):**
- `provider: Union[LLMProvider, str]`
- `model: Optional[str] = None`
- `api_key: Optional[str] = None`
- `endpoint: Optional[str] = None`
- `system_prompt: Optional[str] = None`
- `max_iterations: int = 40`
- *(Optional)* `model_config: Optional[Dict[str, Any]] = None` (or pass directly on `Provider`)

**Move ALL 27+ remaining parameters out to modular classes + clean attachment methods:**

| Category | Current `__init__` Args (Remove/Deprecate) | Clean Modular Replacement |
|---|---|---|
| **Tools & Presets** | `tools`, `tool_preset` | `agent.add_tools(...)` / `agent.add_tool(fn)` / `agent.load_tool_preset(...)` — zero hidden `ALWAYS_ON_TOOLS` by default |
| **Skills** | `skills`, `skill_roots` | `agent.add_skills(SkillsManager(roots=[...]))` or `agent.load_skills(...)` (no auto-scanning on init) |
| **Storage (DB & Media)** | `storage` | `agent.attach_storage(StorageManager.from_backends(db=..., media=...))` (already exists — deprecate constructor arg or keep single unified attach API) |
| **Persistent Memory** | `memory` | `agent.attach_memory(PersistentMemory(...))` or `agent.use(PersistentMemory(...))` — pick **one** consistent convention (`attach_*` vs `.use(...)`) across storage, memory, skills, and plugins |
| **Context & Transcripts** | `context_policy`, `context_profile`, `context_services`, `context_mode`, `save_transcripts` | `ContextConfig(...)` / `TranscriptLogger(dir=..., enabled=...)` attached via method (`context_services` is dead/unused) |
| **Planning & Tasks** | `plan_mode`, `load_plan_tools`, `agent_id` | `PlanController()` / `TaskTracker()` (replaces `ALWAYS_ON_TOOLS` & global task ContextVar) |
| **Vision & Reasoning** | `vision`, `vision_model`, `reasoning_level` | `VisionRouter(model=..., mode="auto")` / `ReasoningConfig(level=...)` (remove hardcoded `if provider == "ollama"` in `base.py`) |
| **Permissions & Approval** | `approval_timeout`, `allow_tools`, `workspace_root` | `PermissionPolicy(mode=..., allow=..., timeout=..., workspace_root=...)` (unify `ToolExecutor` + `PermissionSystem`) |
| **Telemetry & Logging** | `telemetry`, `debug` | `TelemetryTracker(...)` attached via method; `logicore.configure_logging()` (never mutate global root logger in `__init__`) |
| **Prompt & Internal Overrides** | `role`, `custom_instructions`, `tool_executor`, `chat_orchestrator`, `input_enricher` | Pass `system_prompt=build_modular_prompt(role=..., custom_instructions=...)`; move internal component swaps to `Agent.from_components(...)` factory |

---

## 5. Repo-Wide Software-Standards Audit (Live Measured `2026-12-31`)

| Standard Check | Previous | Current (`2026-12-31`) | Verdict |
|---|---|---|---|
| **Total `logicore/` `.py` files** | 261 | **217** (`45` Gen 1/2 files retired, `0` dangling AST imports) | **Improved (-44)** |
| **God files (≥600 lines)** | 19 | **17** (`chat_orchestrator.py` 2,465L, `agent/base.py` 2,129L, `execution.py` 1,627L, `filesystem.py` 1,577L, `semantic_loop_guard.py` 1,478L, `experiment_adapter.py` 1,120L, `tool_executor.py` 1,092L, `gateway/base.py` 1,052L, `skills/loader.py` 916L, `memory/storage.py` 908L, `variants/mcp.py` 786L, `openai_gateway.py` 765L, `turn_recovery.py` 765L, `gemini_gateway.py` 650L, `storage/manager.py` 623L, `ollama_gateway.py` 609L, `error_classifier.py` 603L) | **Improved (-2)** — split `chat_orchestrator.py` & `agent/base.py` |
| **`print()` in `logicore/`** | 89 (16 files) | **54 non-console** (**70** total incl. **16** intentional terminal-output calls in `stream/console.py`) — `tool_executor.py` (21), `mcp/client.py` (8), `report.py` (5), `settings.py` (5), `_build_index.py` (4), `tools/media.py` (3), `ollama_provider.py` (3), `prompt_assembler.py` (2) | **Improved (-35)** — replace remaining 54 with `logging` |
| **Silent `except ...: pass`** | 182 (57 files) | **143** (**`0`** in `logicore/memory/` after `S-17`) | **Improved (-39)** — log at `debug` or narrow exceptions |
| **`sys.path` hacks in `logicore/`** | 2 | **2** — `agent/variants/mcp.py`, `skills/_build_index.py` | **Unchanged** — remove |
| **Import-time side effects** | Active | **Still active** — `import logicore` (`337 ms`) spawns `logicore-cron` thread & `logicore/user_data/` exists | **Open** — make lazy |
| **Legacy / dead subsystems** | Multiple | Gen 1/2 retired (`context_legacy/`, `agent_runtime.py`, `turn_manager.py`, `scheduler/`, `telemetry/`, `loop_detection/`, `context/` v1+v2, `tool_guardrails.py`, `operational_memory.py`, `progressive_compressor.py`, `marker_service.py`, `cron/notifications.py`, `memory/{consolidation,extraction,retrieval}`). Remaining optional: `feedback_{detector,handler}.py`, `utils/`→`utilities/` merge, `agent/permissions.py` singleton unification | **Major win — mostly closed** |
| **Packaging / test hygiene** | Improved | `pyproject.toml:112` `testpaths = ["test_cases"]`, root 0-byte `__init__.py` deleted, `.gitignore` `test_cases/` removed, and RAG deps moved to `examples/04_rag/requirements.txt` **FIXED**. **Still open:** `RudraModi360/Agentry` URLs (`pyproject.toml:91-95`), **27** stale test assertions, no `ruff`/`mypy`/`bandit`/`pip-audit` | **Improved, still open** |
| **Clean baseline checks** | Pass | **0** syntax errors, **0** dangling AST imports, **0** bare `except:`, **0** `eval`/`exec` in `logicore/`, **0** broken doc links, **0** hardcoded secrets in source | **Pass** |

---

## 6. `scripts/` & `examples/` Audit (Updated Status)

### Fixed
- `scripts/simple_chat.py`: hardcoded NVIDIA API key removed (L69–71).
- `scripts/chatbot.py`: `ALLOW_SESSION` bypass and `startswith` traversal fixed (L194, L550, L588, L646).
- `examples/08_advanced/sse_server.py`: fixed to stream `await agent.astream(message)` via `run_result.to_sse()`.
- `scripts/chat_with_storage.py`: fixed stale `create_storage()` kwargs (`url=`, `enable_snapshot_sync=`) and `LOGICORE_STORAGE_DB_URL` env var.

### Still Broken / Open
- **`scripts/chatbot.py` (1,675L):** still crashes on `from logicore.session import SessionManager` (`L30`); `/addtoolfile` registers all public callables; stale `mcp_managers`/`set_mode`/`custom_tool_executors`/`BasicAgent.sessions` references.
- **`scripts/validate_structure.py`:** still imports removed `logicore.SessionManager`, `logicore.session`, and `logicore.tools.tracker`.
- **`scripts/data_gatherer.py`**, **`scripts/format_trace*.py`**, **`scripts/run_scenario.py`**, **`scripts/test_provider*.py`**: unchanged stale paths/env vars.
- **`examples/`**: `skill_agent.py` (wrong defaults path), `doc_handler.py`, `csv_analyzer_streaming.py`, `custom_tools_agent.py` (`eval`), `streaming_cli.py`, `04_rag/debug/*` (discarded `messages`), `04_rag/ingest.py` (`"skxxxxxxxxxxxxxx"`), `04_rag/pdf_ocr_extract.py` & `verification/test_check.py` (hardcoded Windows paths & LAN IP `10.94.233.40`).
- **Copy-paste drift (CLOSED):** All 8 duplicated `make_stream_handler()` helpers across `scripts/` and `examples/` consolidated into `logicore.stream.make_console_stream_handler()`.

---

## 7. Unified Async Streaming Status (DONE)

**Done:**
- `AgentRunResult` (`logicore/stream/result.py`) implements `__aiter__`, `__await__`, `.tokens()`, `.reasoning()`, `.to_sse()`, `.text`, `.usage`, `.cancel()`.
- `agent.astream(...)` aliases `agent.stream_run(...)` (now exposed on `BasicAgent` as well); `ProviderGateway.stream(...)` unifies provider streaming onto `StreamEvent`.
- `StreamEmitter` (`logicore/stream/emitter.py`) enforces bounded `maxsize=1024` and marshals cross-thread emits with `loop.call_soon_threadsafe(...)`.
- `examples/08_advanced/sse_server.py` uses `agent.astream()` + `run_result.to_sse()`.
- Removed legacy `stream` / `streaming_funct` / `callbacks["on_token"]` parameters from `Agent.chat`, `ChatOrchestrator.run`, `BasicAgent.chat`, `BasicAgent.set_callbacks`, `MCPAgent.chat`, and `CopilotAgent` (`chat`, `explain_code`, `review_file`, `write_code`, `fix_bug`, `discuss`); migrated `examples/verification/test_01.py` and `examples/01_basics/custom_tools_agent.py`.
- Consolidated all 8 duplicated `make_stream_handler()` helpers (plus `examples/streaming_cli.py`) into `logicore.stream.make_console_stream_handler()`.

**Preserved active dependencies (intentionally kept):**
- Tool/lifecycle callbacks (`set_callbacks(on_tool_approval=..., on_tool_start=..., on_tool_end=..., on_final_message=...)`) used by `scripts/chatbot.py` and `test_cases/p0`/`p3`.
- Gateway-layer `ProviderGateway.chat_stream(..., on_token=..., on_event=...)` and `ChatOrchestrator._call_gateway_with_vision_fallback(..., on_token=..., on_event=...)` tested across 5 test suites.
- `Agent.stream_sync(..., on_token=...)` / `BasicAgent.stream_sync(..., on_token=...)` sync wrapper over `stream_run()`.

**Verification & minor non-blocking notes:**
- `pytest test_cases/p5 test_cases/p0 test_cases/p2 test_cases/p3 test_cases/context test_cases/providers test_cases/integration -k "not live" -q`: **273 passed, 14 deselected in 13.44s**; `0` `streaming_funct` in source; `0` `def make_stream_handler`.
- `logicore/stream/__init__.py:11` references `docs/concepts/streaming.md` (not yet created); `astream()`/`stream_run()`/`stream_sync()` are currently wired on `Agent` and `BasicAgent` only (not `MCPAgent`/`CopilotAgent`).

---

## 8. Updated Prioritized Execution Backlog (Live Production-Release Tracker)

> Synced with [production_readiness_audit.md §7](file:///Users/rudram/Desktop/Logicore/production_readiness_audit.md). `S-05`, `S-07`, `S-17` (`49/49` `memory_v2` pass, `0` `except: pass` in `logicore/memory/`), `P-06` (root `__init__.py` deleted, `logicore.session` removed, `test_cases/` un-ignored), and **Unified Async Streaming cleanup** (`273/273` pass, `make_console_stream_handler` consolidated) are **CLOSED**.

1. **Minimal `Agent.__init__` & Consistent Modularity (Top Architectural Priority):**
   - [ ] Shrink `Agent.__init__` from **34 → ~6–7 core args** (`provider`, `model`, `api_key`, `endpoint`, `system_prompt`, `max_iterations`).
   - [ ] Standardize on one clean modular attachment pattern (separate classes for Tools/Toolsets, Skills, `StorageManager`, `PersistentMemory`, `PermissionPolicy`, `ContextConfig`, `TelemetryTracker` attached via explicit methods rather than constructor bloat).
   - [ ] Remove forced `ALWAYS_ON_TOOLS` injection; split top god files among the **17** files ≥600L (`chat_orchestrator.py` **2,465L**, `agent/base.py` **2,129L**, `memory/storage.py` **908L**).
2. **Close Remaining Concurrency & Async Offloading Residuals (`R-06`, `R-15`):**
   - [ ] `R-06`: Scope `self.execution_log` (`base.py:1793, 1868`), `_default_task_manager` / `_task_store` (`base.py:1529, 1697`), and `experiment_adapter._capture_ctx` (`experiment_adapter.py:384, 1018-1033`) per session/run.
   - [ ] `R-15`: Offload sync `pricing.py:332, 403`, `ollama_gateway.py:436` (`chat_stream()`), and `_persist_session()` off the event loop; replace 3 remaining `asyncio.get_event_loop()` calls (`azure_gateway.py:331`, `hooks/system.py:309`, `input_enricher.py:303`).
3. **Eliminate Import-Time Side Effects & Unwanted Disk Writes:**
   - [ ] Make `ToolRegistry` instances (`tools/registry.py:337-342`) and `CronService` lazy so `import logicore` (`337 ms`) spawns **0 threads** (currently spawns `logicore-cron`) and writes **0 files** under `logicore/user_data/`.
   - [ ] Stop `experiment_adapter.py` from creating `spill/` when `save_transcripts=False`.
4. **Fix Scripts, Stale Tests, Repo Standards & CI Gates:**
   - [ ] Fix/prune the **27** stale/drift test assertions (incl. PEP 562 `__getattr__` support in `test_dead_exported_symbols`).
   - [ ] Replace remaining **54** non-console `print()` calls with `logging` (**70** total incl. **16** intentional terminal-output calls in `stream/console.py`); triage remaining **143** silent `except: pass` blocks (`logicore/memory/` already at **0**); remove **2** `sys.path` hacks.
   - [ ] Restrict `scripts/chatbot.py` `/addtoolfile` `exec_module` registration; replace remaining `eval`/`exec` in `examples/` and `scripts/validate_structure.py`.
   - [ ] Resolve `M-02` (dev venv drift), `M-03` (`logicore/artifacts/` PNGs), `M-04` (`deploy/` deletions & `RudraModi360/Agentry` URLs in `pyproject.toml:91-95`), and `M-06` (`ruff`/`mypy`/`bandit`/`pip-audit` CI gates).
5. **External Action, Live E2E & Minor `memory_v2` Polish:**
   - [ ] Revoke/rotate the exposed NVIDIA API key previously in `scripts/simple_chat.py` and verify git history.
   - [ ] Run full live multi-provider E2E (`LOGICORE_LIVE_TESTS=1`) across P0–P5 + a live Ollama 2-session smoke test for `memory_v2`.
   - [ ] Non-blocking `memory_v2` polish: `worker.py:349-351` circuit-breaker sleep blocking `touch`/`rollup_check`, `reader.py` private import from `session_store.py`, `plugin.py` `detach_from()` tool tracking.
