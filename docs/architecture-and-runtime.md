# Architecture & Runtime Deep-Dive

This guide covers every layer of Logicore's runtime so contributors and advanced users understand how requests flow, how loops are prevented, how memory survives compaction, and where security boundaries sit.

## 1. End-to-End Request Lifecycle

```mermaid
flowchart TD
    U["User Input + Attachments"] --> IE["InputEnricher (resize/EXIF images, OCR fallback if text-only)"]
    IE --> CE["ExperimentContextAdapter (3-plane memory: Text / Visual / Temporal)"]
    CE --> GW["ResilientGateway (transport-only retries; fails fast on 413 / IncompleteOutput)"]
    GW --> P["tool_call_parser (native + XML/JSON text fallback + __invalid_json__ repair)"]
    P --> G["SemanticLoopGuard (dedup, range coverage, period 2-4 oscillation, result ledger)"]
    G --> B["ParallelBatcher (contiguous distinct approval-free read-only batches)"]
    B --> T["ToolExecutor (daemon threads + contextvars ToolContext + approvals + hooks)"]
    T --> R["TurnRecoveryController (pivot reflection, partial salvage, wrap-up)"]
    R -->|"More steps"| CE
    R -->|"Final / Wrap-up"| O["Verified Output"]
```

## 2. Three-Plane Context Engine (`context_mode="experiment"`)

Located in `logicore/runtime/context/experiment/` and bridged via [experiment_adapter.py](../logicore/runtime/context/experiment_adapter.py):

- **Text plane (`FileTracker`)**: tracks read line ranges, content versions (`sha1(size:mtime_ns)`), write invalidations, and `eviction_epoch`. When a file's prior read is cleared from context during compaction, `ReadFileTool` bypasses the `[FILE_READ_CACHED]` stub so the model receives real content again.
- **Visual plane (`VisualMemory` + `attachments/`)**: persists attached/viewed image bytes by SHA-16 hash, calibrates image token cost from live provider usage deltas, and tracks exact image views separately so cleared frames never loop.
- **Temporal plane (`SessionStore`)**: stores verbatim `transcript.jsonl`, spilled oversized tool outputs (`spill/`), and archived episodic summaries/notes (`episodic_archive.jsonl`).

`force_compact(session_id)` handles reactive overflow/413 recovery via `repair → clear_old_outputs → compact → emergency`.

## 3. Semantic Loop Guard & Recovery (`P3`)

- **[shell_classifier.py](../logicore/agent/shell_classifier.py)**: OS-agnostic POSIX, PowerShell (incl. `gc`, `gci`, `sls`, `gl`, `gcm`), and `cmd` read/mutation/no-op classifiers, canonical path resolution against `workspace_root`, and shell read-range extraction (`sed -n`, `head`, `tail`, `cat`, `Get-Content -TotalCount|-Tail`, `type`).
- **[tool_call_parser.py](../logicore/agent/tool_call_parser.py)**: recovers Qwen/Hermes XML and JSON `<tool_call>` blocks when models emit markup in prose, whitelists against `allowed_tools`, preserves provider `extra_content`/`thought_signature`, and formats malformed JSON args as self-repair diagnostics.
- **[semantic_loop_guard.py](../logicore/agent/semantic_loop_guard.py)**: aliases Logicore and short parameter spellings, detects period 2–4 oscillation (ignoring same-turn parallel reads), maintains a mutation-surviving `result_ledger`, expires blocks after 8 turns, exempts benign exit-1 searches, and invalidates file state on real `bash` mutations.
- **[turn_recovery.py](../logicore/agent/turn_recovery.py)**: drops stale reasoning echoes on loops, salvages partial text on `IncompleteOutput` (with `write_file_chunked` hints), triggers `tools=None` approach-pivot reflection (`max_loop_pivots=2`), retries narrated-next-step turns (`MAX_NARRATED_RETRIES=2`), checks premature finishes against open milestones/tasks, and produces deterministic `mechanical_wrap_up()` summaries if a budget or rate limit ends a turn.

## 4. Parallel Execution Policy (`parallel_batcher.py`)

Parallelism is intentionally **conservative** to protect correctness and state consistency:

1. Only **contiguous** calls where `needs_approval == False` and `is_concurrency_safe(args) == True` (or listed in `PARALLEL_SAFE_READ_ONLY_TOOLS` / read-only `bash`) join a parallel batch.
2. **Any mutating call** splits the batch: `[read A, write A, read A]` executes as 3 sequential batches (`[PARALLEL: read A]`, `[SEQ: write A]`, `[PARALLEL: read A]`).
3. **Duplicate identical keys** split sequentially so the second call hits the loop guard instead of racing past it.
4. **Uncached approval-required calls** serialize so interactive prompts never overlap and `ALLOW_SESSION` propagates immediately.
5. Each worker executes on a daemon thread via `ToolExecutor._dispatch` with `contextvars.copy_context()`, bounded by `asyncio.Semaphore(4)`, with exception isolation and deterministic original-order finalization.

## 5. Cross-OS & Security Boundaries

- **Filesystem (`filesystem.py` + `file_text.py`)**: `os.path.realpath()` workspace containment (handles macOS `/var -> /private/var`), blocked system directories per OS, atomic `os.replace()` writes, CRLF & UTF-8 BOM preservation, binary/non-UTF-8 refusal.
- **Shell (`bash.py` + `execution.py`)**: command blocklist (incl. command-position `at`), host-scan (`find /`, `ls /System`, `dir /s C:\Windows`) and bare `cd /` / `cd /home/user` guards, `cwd=` passed directly to `subprocess.Popen` (no quote interpolation), cross-OS process-tree kill (`os.killpg` on POSIX, `taskkill /T /F /PID` on Windows), UTF-8 boundary trimming on byte-cap truncation.
- **Web (`web.py`)**: SSRF guard blocking `http`/`https` bypasses, loopback/private/link-local IPs, cloud metadata endpoints, and disabled redirects; oversized pages spill to `session_store.spill_dir` with char pagination.
- **Skills (`installer.py` + `skill_loader.py`)**: `safe_relpath()` blocks `..`, absolute paths, Windows drive letters, URL schemes, and NUL bytes; symlinks and native binaries (`.exe`, `.dll`, `.so`, `.dylib`, `.bin`, `.app`, `.dmg`, `.pkg`) are excluded; nothing executes on install; untrusted skill metadata is JSON-quoted inside the system prompt.
- **SQL layer (`storage/db/postgres.py`)**: parameterized queries with static allow-listed column assignments.
- **KV-cache stability**: `load_skill` registers capability tools dynamically **without** rebuilding the system prompt mid-turn, preserving provider prefix caching and context budget calibration.
