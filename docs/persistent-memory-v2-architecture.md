# Logicore Persistent Memory v2 — Architectural Specification & Implementation Handover

**Target Subsystem:** `logicore/memory/` (integrated with `logicore/agent/` and `logicore/runtime/context/`)  
**Architecture Pattern:** Pull-First Static Index + Asynchronous Daemon Write Worker + Dual-Condition Zero-Data-Loss Roll-Up (Option B)  
**Primary Constraints:** `0 ms` critical-path LLM latency, KV-cache preservation, strict opt-in modularity, minimal background LLM calls (optimized for local Ollama models such as Nemotron), and strictly bounded system-prompt index size with zero data loss.

---

## 1. Problem Statement & Design Invariants

### 1.1 Bottlenecks in the Current `logicore/memory/` Implementation
1. **Critical-Path Blocking Latency:** `MemoryManager.inject_context()` awaits `MemoryRetriever.aretrieve()`, which performs up to two sequential LLM calls (`detect_topic_llm()` and `_llm_select()`) on the hot path before the main agent LLM is invoked.
2. **KV-Cache Invalidation & Prompt Bloat:** `MemoryManager.get_memory_prompt_section()` dumps up to 25 KB of `MEMORY.md` into the system prompt, while `inject_context()` mutates message history by inserting `<system-reminder>` blocks before the final user message on every turn.
3. **Event-Loop-Coupled Extraction:** `ExtractionWorker` relies on an `asyncio.Queue` bound to the caller's event loop, which breaks or stalls across `stream_sync()` / `asyncio.run()` boundaries and lacks a deterministic pre-LLM salience filter.
4. **Global-Only Singleton Coupling:** `MemoryManager` uses a module-level singleton (`_global_manager`) rooted in a single directory (`~/.logicore/memory` or `LOGICORE_MEMORY_DIR`) with no workspace scoping or clean opt-in lifecycle on `Agent`.

### 1.2 Non-Negotiable Invariants (v2)
- **Zero Critical-Path Blocking:** The main agent thread must **never** await an LLM call, network call, or heavy disk scan for persistent memory.
- **KV-Cache Preservation:** The persistent memory index is injected **once** into the frozen static system prefix at session start and is **never** mutated mid-session.
- **Strict Opt-In Modularity:** When a user does not attach `PersistentMemory` to an `Agent`, zero threads, hooks, tools, or disk operations are initialized.
- **Dynamic & Config-Driven:** All thresholds (index line cap, retention days, idle debounce seconds, salient turn interval, retry limits, model names) must live in a typed `PersistentMemoryConfig` dataclass—zero hardcoded magic constants in core logic.
- **Zero Data Loss:** Index compaction never deletes raw memory files; older entries are moved to an archive and summarized into digest files reachable via `read_memory()`.
- **Failure Isolation:** Background worker failures (e.g., Ollama offline, timeout, malformed JSON) must never raise into the main agent loop; all failures are logged to a dead-letter file and exposed via `memory.health()`.

---

## 2. Refactor Delta Map (Reuse vs. Refactor vs. Add)

The current codebase already contains most of the required primitives. Implementers should reuse existing building blocks rather than rewriting unrelated layers:

| Existing Module | Action | Role in Persistent Memory v2 |
|---|---|---|
| `logicore/memory/types.py` | **Reuse + Extend** | Keep `MemoryDomain`, `MemoryKind`, `MemoryStability`, `MemoryMetadata`. Add `scope`, `pinned`, `last_accessed`, `memory_id`, and `IndexEntry` / `ArchivePointer` dataclasses. |
| `logicore/memory/storage.py` | **Refactor** | Reuse `parse_frontmatter()`, `serialize_frontmatter()`, and `validate_memory_path()`. Extend into `ScopedMemoryStore` supporting `workspace` / `global` / `hybrid` directories, atomic writes (`tmp` + `os.replace`), `ACTIVE_INDEX.md`, and `archive/` layout. |
| `logicore/memory/retrieval/retriever.py` | **Replace / Deprecate Hot-Path LLM Calls** | Remove `detect_topic_llm()` and `_llm_select()` from the turn hot path. Replace with local-only `MemoryReader` used exclusively by the on-demand `read_memory` tool (ID lookup + archive drill-down + fast lexical fallback). |
| `logicore/memory/extraction/worker.py` | **Refactor to Daemon Thread** | Replace `asyncio.Queue` loop with a dedicated daemon thread mirroring `logicore/storage/snapshot/worker.py` (`queue.Queue` + persistent JSONL outbox + `atexit` drain + `SalienceGate` + dead-letter log). Keep Pydantic operation validation and `_is_grounded()` integrity guard. |
| `logicore/memory/consolidation/worker.py` | **Refactor to Dual-Condition Roll-Up** | Replace periodic full-directory scan with the deterministic **Dual-Condition Roll-Up** (`> max_active_index_lines` + age/oldest batch → monthly digest + 1-line archive pointer). |
| `logicore/memory/manager.py` | **Replace Facade** | Introduce `PersistentMemory` plugin class (`attach_to(agent)` / `detach_from(agent)` / `health()` / `stats()` / `flush()`). Keep thin backward-compatible wrapper if legacy imports exist. |
| `logicore/agent/base.py` | **Minimal Addition** | Add `memory=None` optional kwarg, `agent.use(plugin)` / `agent.unuse(plugin)` (mirroring `attach_storage` / `detach_storage`), and call `memory.close()` in `Agent.cleanup()`. |
| `logicore/agent/chat_orchestrator.py` | **No Structural Rewrite** | Already runs `HookPoint.AFTER_TURN` and `ToolExecutor`. The plugin registers its own lightweight `AFTER_TURN` hook and `read_memory` tool dynamically on `.use()`. |
| `logicore/runtime/context/experiment_adapter.py` & `view.py` | **Minimal Hook** | Expose a clean static-prefix slot (or session-start prompt block) for the frozen `ACTIVE_INDEX.md` and an optional callback when compaction produces a new `WorkingState.episodic` digest. |

---

## 3. High-Level System Architecture

![Persistent Memory v2 Read, Write & Dual-Condition Roll-Up](assets/persistent-memory-v2-architecture.gif)

```mermaid
flowchart TB
    subgraph MAIN["MAIN AGENT THREAD (0 ms LLM Latency, KV-Cache Safe)"]
        direction LR
        S0["Session Start"] --> IDX_INJ["Load Frozen ACTIVE_INDEX.md<br/>(<= 100 lines, Static Prefix)"]
        IDX_INJ --> CV["ContextView + Main LLM"]
        CV <-->|"On-demand only"| RM["Tool: read_memory(id / query)"]
        CV -->|"AFTER_TURN (< 0.2 ms)"| BUF["In-Memory Session Delta Buffer"]
    end

    subgraph BG["BACKGROUND DAEMON WORKER (Dedicated Thread, Off Main Thread)"]
        direction LR
        TRIG["Boundary Triggers<br/>(Idle / Compact / Checkpoint / Exit)"] --> GATE["Zero-LLM Salience Gate"]
        GATE -->|"Pass"| Q["Crash-Safe Queue<br/>(queue.Queue + pending_jobs.jsonl)"]
        GATE -->|"Trivial / Noise"| DROP["Discard (0 LLM Calls)"]
        Q --> LLM["Lightweight Worker LLM<br/>(e.g., Ollama Nemotron)"]
        LLM -->|"Retry Exhausted"| DLQ["Dead-Letter Log<br/>(worker_errors.jsonl)"]
        LLM -->|"create / update"| WRITE["Atomic Write:<br/>entries/*.md + ACTIVE_INDEX.md"]
        WRITE --> ROLL{"Active Index<br/>> 100 lines?"}
        ROLL -->|"No (<= 100)"| DONE["Idle / Sleep"]
        ROLL -->|"Yes (> 100)"| ARC["Dual-Condition Roll-Up<br/>(Move >30d or Oldest Batch -> Archive Digest<br/>+ 1-Line Pointer in ACTIVE_INDEX.md)"]
    end

    subgraph DISK["SCOPED STORAGE (Workspace / Global / Hybrid)"]
        direction LR
        FILES[("entries/*.md<br/>(YAML + Markdown)")]
        AIDX[("ACTIVE_INDEX.md")]
        ARCH[("archive/<br/>digests/ + files/ + ARCHIVE_INDEX.md")]
    end

    BUF -.->|"Non-blocking trigger"| TRIG
    WRITE --> FILES
    WRITE --> AIDX
    ARC --> ARCH
    ARC --> AIDX
    AIDX -.->|"Read once at session start"| IDX_INJ
    FILES -.->|"On-demand read"| RM
    ARCH -.->|"Archive drill-down"| RM
```

---

## 4. Public Modular API & Workspace Scoping

### 4.1 Opt-In Attachment Contract
Mirrors `StorageManager.attach_to(agent)` and `Agent.attach_storage()`.

```python
from logicore import Agent
from logicore.memory import PersistentMemory, PersistentMemoryConfig

config = PersistentMemoryConfig(
    scope="hybrid",                   # "workspace" | "global" | "hybrid" | "custom"
    workspace_dir=None,               # None -> inherits agent.workspace_root or cwd
    global_dir="~/.logicore/memory",  # defaults to settings.paths.memory_dir
    worker_provider="ollama",
    worker_model="nemotron-3.5-bolt", # any lightweight local/remote model
    max_active_index_lines=100,
    retention_days=30,
    rollup_batch_size=25,
    idle_flush_seconds=90.0,
    checkpoint_salient_turns=6,
    enable_explicit_save_tool=False,  # optional save_memory() tool
)

memory = PersistentMemory(config=config)

# Pattern 1: Fluent .use() API
agent = Agent(provider="ollama", model="...").use(memory)

# Pattern 2: Constructor kwarg
agent = Agent(provider="ollama", model="...", memory=memory)

# Clean detachment (unregisters hooks + tools, flushes pending deltas, stops daemon)
agent.unuse(memory)
```

### 4.2 Scope Resolution & On-Disk Directory Layout
| Scope Mode | Read Sources | Write Routing |
|---|---|---|
| `"workspace"` | `<workspace>/.logicore/memory/` | All memories written to workspace store. |
| `"global"` | `~/.logicore/memory/` (or `LOGICORE_MEMORY_DIR`) | All memories written to global store. |
| `"hybrid"` *(recommended)* | Merged view of `global` + `workspace` | `identity`, `preferences`, `relationships` → `global`; `knowledge`, `domain`, `operational`, `additional_learning` → `workspace`. |
| `"custom"` | Explicit `custom_dir` | All memories written to `custom_dir`. |

Each memory root follows a uniform, human-inspectable layout:

```text
<memory_root>/
├── ACTIVE_INDEX.md                 # Strictly bounded <= 100 lines; injected into static prefix
├── entries/
│   ├── mem_001_user_style.md       # YAML frontmatter + Markdown body
│   └── mem_042_memory_refactor.md
├── archive/
│   ├── ARCHIVE_INDEX.md            # Full index of all archived entries & digest mappings
│   ├── digests/
│   │   └── 2026-11_digest.md       # Summarized monthly/period roll-up digest
│   └── files/
│       └── mem_003_old_topic.md    # Raw moved files (zero data loss)
├── queue/
│   └── pending_jobs.jsonl          # Crash-safe outbox (drained on startup)
└── logs/
    └── worker_errors.jsonl         # Dead-letter log for failed extractions/roll-ups
```

---

## 5. Read Path Architecture (Pull-First, 0 ms Latency, KV-Cache Safe)

### 5.1 Read Lifecycle Sequence

```mermaid
sequenceDiagram
    participant U as User
    participant A as Main Agent (ContextView)
    participant S as ScopedMemoryStore
    participant T as read_memory Tool

    Note over A,S: Session Start (Once per session)
    A->>S: load_active_index(scope)
    S-->>A: Compact ACTIVE_INDEX.md (<= 100 lines, ~1.5K tok max)
    Note over A: Frozen inside Static System Prefix (KV-Cache Safe)

    U->>A: User Prompt (Turn N)
    Note over A: 0 ms memory overhead (no retrieval LLM call)
    A->>A: Main LLM scans frozen index semantically

    alt Index shows relevant topic (e.g., mem_042 or arc_2026_11)
        A->>T: read_memory(id="mem_042") or read_memory(query="...")
        T->>S: Direct file lookup / Archive digest lookup / Lexical fallback
        S-->>T: Grounded memory body + metadata (budget-capped)
        T-->>A: Tool result returned in current turn
    else No prior-session context needed
        Note over A: Zero memory tool calls; zero extra tokens
    end
    A-->>U: Personalized Final Response
```

### 5.2 Compact Active Index Format
Every line in `ACTIVE_INDEX.md` is strictly formatted for maximum semantic density (~12–18 tokens per line):

```markdown
## Persistent Memory Index (Call `read_memory(id)` to load full details)
- [mem_001 | 2026-12-11 | global | pinned] Communication Style: Formal, structured headings, config-driven, no hardcoded values
- [mem_042 | 2026-12-30 | workspace] Logicore Memory v2: Option B pull-first index + async Ollama daemon + 100-line roll-up
- [arc_2026_11 | 2026-11-01..2026-11-30 | archive] 34 archived topics: Nemotron Metal tuning, Whisper ITN, Logicore P1-P4
```

### 5.3 On-Demand `read_memory` Tool Contract
Registered as a `BaseTool` with `is_read_only() = True` and `is_concurrency_safe() = True` (so `ParallelBatcher` can run it alongside other read-only tools):

- **Parameters:**
  - `memory_id: Optional[str]` — Direct O(1) lookup by ID (e.g., `"mem_042"` or `"arc_2026_11"`).
  - `query: Optional[str]` — Fallback keyword/regex search across active entries and `archive/` (reusing `SessionStore._match_text()` scoring logic, 0 LLM calls).
  - `include_archive: bool = True` — Whether to include archived digests and `archive/files/` in search results.
  - `max_chars: int = 4000` — Hard output ceiling to protect context budget.
- **Behavior:**
  - If `memory_id` matches an active file (`entries/<id>_*.md`), return its metadata + body and asynchronously touch `last_accessed`.
  - If `memory_id` matches an archive pointer (`arc_YYYY_MM`), return `archive/digests/<YYYY-MM>_digest.md` plus the list of underlying archived file IDs in case the agent needs verbatim drill-down.
  - If `query` is provided, rank matches across active files + archive digests + `archive/files/` and return the top 3 concise snippets with their IDs.

---

## 6. Write Path Architecture (Async Daemon Worker — When, How, What)

### 6.1 End-to-End Write Flow

```mermaid
flowchart LR
    T1["AFTER_TURN Hook<br/>(Main Thread, < 0.2 ms)"] --> BUF["Session Delta Buffer<br/>(Incremental Turn Window)"]
    COMP["Context Compaction Hook<br/>(WorkingState.episodic)"] --> BUF

    BUF --> TR{"Boundary Trigger Fired?<br/>1. Idle >= 90s<br/>2. Compaction Event<br/>3. >= 6 Salient Turns<br/>4. Session Close / atexit"}
    TR -->|"Not yet"| WAIT["Hold in Buffer"]
    TR -->|"Triggered"| SG{"Zero-LLM Salience Gate<br/>(Non-trivial content?)"}

    SG -->|"Noise / Ack only"| DISCARD["Advance Cursor & Drop<br/>(0 LLM Calls)"]
    SG -->|"Substantive"| PQ["Append to pending_jobs.jsonl<br/>+ queue.put_nowait(job)"]

    PQ --> WK["Background Daemon Thread<br/>(Single Worker Loop)"]
    WK --> LLM["1 Lightweight LLM Call<br/>(Ollama Nemotron)<br/>Input: Delta + ACTIVE_INDEX"]
    LLM --> VAL{"Pydantic + Grounding<br/>Validation"}
    VAL -->|"Invalid / Error"| RET{"Retries < max?"}
    RET -->|"Yes"| BACK["Exponential Backoff"] --> LLM
    RET -->|"No"| DLQ["Write to worker_errors.jsonl<br/>(Main Agent Unaffected)"]
    VAL -->|"Valid Ops"| APPLY["Atomic File Write +<br/>Rebuild ACTIVE_INDEX.md"]
    APPLY --> ACK["Remove Job from<br/>pending_jobs.jsonl"]
    ACK --> ROLL["Trigger Roll-Up Check"]
```

### 6.2 When the Worker Fires (Boundary Triggers)
To eliminate per-turn extraction waste while ensuring durability:
1. **Idle Debounce (`idle_flush_seconds = 90.0`):** A lightweight timer resets on every user turn. When the user pauses for 90s, the buffered delta is enqueued automatically.
2. **Compaction Piggyback:** When `ExperimentContextAdapter` compacts conversation history into `WorkingState.episodic`, the already-summarized episodic block is enqueued directly—avoiding re-processing raw transcripts.
3. **Salient-Turn Checkpoint (`checkpoint_salient_turns = 6`):** During long uninterrupted sessions, once 6 substantive turns accumulate since the last cursor, a checkpoint job is enqueued so crashes never lose an hour of context.
4. **Session Close / `atexit` Drain:** `agent.cleanup()` or process exit triggers a bounded drain (`drain_timeout = 2.0s`, matching `SnapshotWorker`). Any job not completed within 2s stays in `queue/pending_jobs.jsonl` and is recovered automatically on the next startup.

### 6.3 Zero-LLM Salience Gate (Inside Daemon Worker)
Runs before invoking the worker LLM. Drops the job (0 LLM calls) if:
- Total non-system user+assistant character count in the delta is below `min_delta_chars` (default `80`).
- All user turns match trivial acknowledgment/control patterns (`ok`, `thanks`, `continue`, `yes`, `try again`, `looks good`).
- The delta contains only failed/retried mechanical tool calls with no user preferences, decisions, facts, or outcomes.

### 6.4 What the Background LLM Receives & Outputs
- **Input (strictly bounded, typically < 2,500 tokens):**
  1. `ACTIVE_INDEX.md` (the compact `<= 100`-line table of contents).
  2. The **incremental delta** since `last_extracted_seq`: either the `WorkingState.episodic` summary or clipped `user` / `assistant` final messages (raw verbose tool outputs are stripped).
- **Output Schema (Pydantic-validated JSON array):**
  ```json
  [
    {
      "action": "create",
      "memory_id": "mem_043",
      "slug": "ollama_nemotron_config",
      "scope": "workspace",
      "domain": "knowledge",
      "kind": "fact",
      "stability": "evolving",
      "importance": 0.8,
      "pinned": false,
      "index_summary": "Ollama Nemotron Config: Local 4B worker model on port 11434 with 90s debounce",
      "tags": ["ollama", "nemotron", "memory"],
      "body": "Concrete grounded facts extracted from the delta..."
    }
  ]
  ```
- **Supported Actions:** `create`, `update` (merges into existing `memory_id`, preserving prior valid facts and refreshing `updated_at`), or `[]` (no-op).
- **Grounding Guard:** Reuse `ExtractionWorker._is_grounded(body)` to reject empty or bare-timestamp memories before writing to disk.

---

## 7. Dual-Condition Index Cap & Zero-Data-Loss Roll-Up Policy

### 7.1 Decision Logic

```mermaid
flowchart TD
    START["Post-Write Index Check<br/>Count N = active lines in ACTIVE_INDEX.md"] --> C1{"N <= max_active_index_lines<br/>(Default: 100)?"}
    C1 -->|"YES"| KEEP["Condition 1 Met:<br/>Keep all entries in ACTIVE_INDEX.md<br/>(No clipping, even if > 30 days old)"]
    C1 -->|"NO (N > 100)"| C2["Condition 2 Triggered:<br/>Select Roll-Up Candidates (Exclude pinned=true)"]

    C2 --> P1{"Any non-pinned entries<br/>older than retention_days (30d)?"}
    P1 -->|"YES"| SEL1["Select all non-pinned entries<br/>with updated_at < now - 30d"]
    P1 -->|"NO (Busy single month)"| SEL2["Fallback: Select oldest<br/>rollup_batch_size (25-30) entries<br/>by updated_at"]

    SEL1 --> SUM["Background Worker LLM:<br/>Summarize selected entries into<br/>archive/digests/<YYYY-MM>_digest.md"]
    SEL2 --> SUM

    SUM --> MOVE["Move raw files:<br/>entries/*.md -> archive/files/*.md<br/>(ZERO DATA LOSS)"]
    MOVE --> AIDX_UP["Append details to<br/>archive/ARCHIVE_INDEX.md"]
    AIDX_UP --> PTR["Replace rolled-up lines in ACTIVE_INDEX.md<br/>with 1 compact Archive Pointer line:<br/>[arc_YYYY_MM | date_range | archive] ..."]
    PTR --> ATOMIC["Atomic Write ACTIVE_INDEX.md<br/>(Active lines now <= ~75)"]
```

### 7.2 Corner Cases Handled
- **Pinned / Core Identity Protection:** Memories marked `pinned: true` (or `domain == identity` with `stability == stable`) are never evicted by the roll-up pass so core user preferences remain permanently visible in the static prefix.
- **High-Volume Single Month (> 100 topics within 30 days):** Priority 2 kicks in automatically, rolling up the oldest 25–30 non-pinned topics into a period digest (e.g., `2026-12_part1_digest.md`) so the active index never grows unboundedly even under extreme usage.
- **Repeated Roll-Ups in the Same Month:** If a monthly digest file already exists, the worker appends/merges into that period's digest and updates the single pointer line count rather than creating duplicate pointer lines.
- **Worker Failure During Roll-Up:** Because raw files are only moved *after* the digest file is atomically written, a crash mid-roll-up leaves the store completely consistent with zero lost files.

---

## 8. Concurrency, Observability & Failure Isolation

| Concern | Implementation Mechanism |
|---|---|
| **Thread / Async Isolation** | Dedicated daemon `threading.Thread(name="memory-worker", daemon=True)` with `queue.Queue` (identical lifecycle to `SnapshotWorker`). Calls async providers via an isolated worker-owned event loop or sync HTTP client so it never contends with the main `asyncio` loop. |
| **Multi-Agent Workspace Safety** | Advisory file lock (`fcntl.flock` on POSIX / lockfile fallback) around `ACTIVE_INDEX.md` and `entries/` writes + atomic write (`write temp -> fsync -> os.replace`). |
| **Transient LLM Failures** | Reuse `logicore.providers.policies.RetryPolicy` with exponential backoff + circuit breaker (pauses worker for `cooldown_seconds` after `N` consecutive failures so an offline Ollama instance does not spin CPU). |
| **Observability** | `memory.health()` returns `{running, queue_depth, circuit_open, total_extractions, total_rollups, failed_jobs, last_error, active_index_lines}`. Failed jobs are persisted to `logs/worker_errors.jsonl` for post-mortem debugging. |

---

## 9. Phased Implementation Plan (For Coding Agent)

1. **Phase 1 — Config & Scoped Storage (`logicore/memory/config.py`, `storage.py`, `types.py`):**
   - Create `PersistentMemoryConfig` dataclass (zero hardcoded thresholds).
   - Extend `MemoryMetadata` with `memory_id`, `scope`, `pinned`, `last_accessed`.
   - Implement `ScopedMemoryStore` with atomic writes, `ACTIVE_INDEX.md` parser/serializer, `archive/` directory management, and file locking.
2. **Phase 2 — Read Plane & `read_memory` Tool (`logicore/memory/reader.py`, `tools.py`):**
   - Implement `MemoryReader` (O(1) ID lookup, archive digest lookup, lexical fallback search using `SessionStore._match_text()`).
   - Wrap as `ReadMemoryTool(BaseTool)` with `is_read_only() = True`, `is_concurrency_safe() = True`.
3. **Phase 3 — Async Daemon Write Worker & Salience Gate (`logicore/memory/worker.py`, `salience.py`):**
   - Implement `SalienceGate` (deterministic rule filter).
   - Implement `MemoryDaemonWorker` following `SnapshotWorker` (`queue.Queue`, `pending_jobs.jsonl` crash recovery, `atexit` drain, idle debounce timer, circuit breaker, `worker_errors.jsonl`).
   - Reuse Pydantic validation and `_is_grounded()` from existing `extraction/worker.py`.
4. **Phase 4 — Dual-Condition Roll-Up (`logicore/memory/rollup.py`):**
   - Implement the `<= 100` vs. `> 100` (+ `> 30d` / oldest batch fallback) roll-up pass triggered inside the daemon worker after writes.
5. **Phase 5 — `PersistentMemory` Plugin & `Agent.use()` Wiring (`logicore/memory/plugin.py`, `logicore/agent/base.py`, `experiment_adapter.py`):**
   - Implement `PersistentMemory` facade (`attach_to`, `detach_from`, `flush`, `health`, `stats`).
   - Add `agent.use()` / `agent.unuse()` and `memory=` kwarg to `Agent`.
   - Wire frozen `ACTIVE_INDEX.md` injection into session start (`ContextView` static prefix) and `AFTER_TURN` delta capture hook.
6. **Phase 6 — Verification Suite (`test_cases/memory_v2/`):**
   - **Offline unit tests:** Opt-in zero-overhead check, 0 ms hot-path latency assertion, KV-cache prefix immutability across turns, SalienceGate filtering, Dual-Condition Roll-Up (both `> 30d` and `> 100` within 30d), crash recovery from `pending_jobs.jsonl`, and dead-letter logging on simulated worker failure.
   - **Live smoke test:** End-to-end 2-session personalization test using local Ollama (`nemotron`) as the background worker verifying cross-session recall via `read_memory()`.
