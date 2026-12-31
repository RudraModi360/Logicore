# Experiment context engine — backlog

Status key: **Open** = not started, by design out of scope for the import.
Items marked **Done (phase 1)** landed with the import; remaining sub-items stay open.

## B1 — Vision / multimodal (Open, biggest item)
Today the experiment strategies are text-only. Phase-1 guard: the adapter
stores joined text in manager history and the original content-parts in
`_meta["parts"]`; deviation #5 in DEVIATIONS.md makes `clean_message`
re-emit the parts. Open work when vision sessions must run through
experiment mode end-to-end:
- Token counting: experiment counter counts joined text only (images cost
  ~0). Logicore's estimator charges a flat 1000/image. Unify per-part costs.
- Strategies must never stub/clear/emergency-truncate media parts; the
  summarizer must carry image references through compaction instead of
  summarizing them as text or dropping them.
- `gemini_content` replay keys now pass through (deviation #5) but compacted
  Gemini turns still lose thought signatures — needs turn-level preservation.
- No provider advertises `ProviderCapability.VISION`
  (`providers/base.py:_capabilities` is `{CHAT, STREAMING}` for all), and
  `runtime/context/capabilities.py` has no vision flag. Declare per-model
  capability and gate experiment mode on it.
- Ollama gateway disables tools entirely when images are present —
  interaction with tool-call history units needs a decision.
- InputEnricher path: role-less parts messages the orchestrator stores
  verbatim are converted to `user` text by the adapter (pre-existing
  orchestrator bug, fix belongs in orchestrator/InputEnricher).

## B2 — Config unification (Open)
Four overlapping config surfaces remain: `settings.CONTEXT_*`,
`RuntimeConfig.ContextConfig` (legacy engine), `ContextV2Policy` (dict-only
loader; `providers/tiers/models` sections cannot even be populated through
`PolicyLoader`), and the experiment `Config` built by
`experiment_adapter._build_cfg`. Also open:
- File-based policy loading (YAML/TOML) — none exists in the repo today.
- `Agent.update_context_policy()` does not sync `context_engine.policy/mode`.
- `runtime/context/flags.py` (`LOGICORE_CONTEXT_MODE`: active/shadow/off) is
  dead code with a conflicting vocabulary vs adapter modes
  (off/new_active/experiment).
- Variants (Basic/Copilot/Smart/MCP) do not expose `context_*` kwargs;
  they inherit the experiment default only because they don't override it.

## B3 — Persistence dual-write (Open; transcript flag landed)
`session.messages` (Logicore, SQL storage opt-in) remains canonical; the
experiment `SessionStore` additionally writes transcript/episodic/spill
files under `<workspace>/context_experiment/sessions/<session_id>/`
(workspace-local by design, so transcripts sit next to the code being
debugged; the folder is gitignored).
Landed: `save_transcripts` flag (`Agent(save_transcripts=...)` or
`LOGICORE_SAVE_TRANSCRIPTS=1`; default **False**). Off: transcript/
episodic/context-event writes suppressed (counters advance in memory),
no debug dumps; spill files still written (functional). On: full
`transcript.jsonl` plus per-prepare wire dumps (`debug/prepare_NNNN.json`
— exact view handed to the gateway, manager history, WorkingState/
FileTracker snapshots, limits, hints) and summarizer-call captures
(`debug/summarizer_NNNN.json` — request prompts + responses) so payload
bugs (e.g. endpoint safety-screening rejections) can be debugged from
evidence instead of guesses. Open: restore/divergence semantics on
restart, `stream_run` not calling `_persist_session`, spill
retention/prune ownership, per-session manager lifecycle/eviction,
summarizer loop capture under `stream_sync` threads, and gateway-level
raw-byte capture (dumps are pre-gateway-conversion views).
Also landed after the silly-game comparison run: walkthrough synthetic
user prompts are ephemeral in the adapter (never persisted to history/
transcript); FileTracker is populated from synced tool results
(`note_read`/`note_write`) so freshness marking works in Logicore
sessions; tool-envelope `success` is parsed into `_meta.ok` honestly;
`maintain()` reduction is skipped for <4-unit histories and the
effective window is floored above fixed overhead (Logicore's ~46k-char
system prompt + ~10k-token schemas otherwise put even turn 1 "over
trigger" at a 32k window, causing summarizer calls on trivial input).
Budget ratios are now also re-expressed against working room
(prompt_limit − system_tokens) at session creation and on system-prompt
change, spill aliases in the view are rewritten to absolute paths, and
a text-only harness note (no image viewing, verification budget,
don't re-read unchanged files) is appended to the view system message.
Residual: fixed overhead still makes experiment mode impractical below
~64k windows — system-prompt/tool-schema diet is a Logicore-side project.

## B4 — Tool-result `_meta` fidelity (Open)
Adapter synthesizes `path/version/range/display` from tool-call args +
disk stat (backlog item noted at import). Proper fix: ToolExecutor result
envelope (`{success, content, error, _classification}`) gains optional
file meta from filesystem tools (`path/version/range/edit_span`).
Note sessions also have a VFS `files` dict that FileTracker (real-disk
stat) does not model.

## B5 — Memory tools (Open)
`search_history/read_history/save_note/update_plan` do not exist in
Logicore. Consequences today: view hints about them are suppressed
(`history_tools=False`), `BASE_PROMPT` is NOT used (Logicore system prompt
is injected instead), and compacted turns are not retrievable. Either
register these as internal tools backed by manager state/store, or strip
the experiment hints permanently.

## B6 — Gateway hang fixes (**Done phase 1**, residuals open)
Landed with the import: `_queue_stream`/`_async_iter_stream` helpers
(non-blocking waits, `heartbeat` events every 15s idle, `StreamIdleTimeout`
after 180s instead of silent partial returns) used by OpenAI/Groq/Azure/
Gemini streams; Ollama stream bounded the same way; client timeouts added
(Gemini http_options 180s, Ollama httpx 180s, Azure-Anthropic 120s);
streaming `usage` capture fixed (was always None for OpenAI-family);
`finish_reason` added to `NormalizedMessage` and populated per gateway;
`StreamEventType.HEARTBEAT` added.
Residuals: non-stream `chat()` sync SDK calls still block the event loop
(OpenAI/Gemini/Ollama gateways) — move to `asyncio.to_thread`; worker
threads abandoned on idle-timeout still linger until their own socket
timeout; `ResilientGateway` (retry/failover) is still unused by `Agent`
(plain gateway at `agent/base.py`).

Also landed (endpoint-capability pass): OpenAI-compatible endpoints are
now explicit — `provider="openai"` with a custom endpoint requires the
exact served model id (no silent `gpt-4`), `openai-compatible`/`nvidia`/
`llama-cpp`/`vllm`/`lm-studio` aliases route to CustomProvider, pasted
`/chat/completions` suffixes are normalized off base URLs, and
`stream_options`/`tool_choice`/token-limit params are only sent when the
provider declares support (`supports_stream_options` etc. via kwargs or
`model_config`); undeclared endpoints get one logged retry without the
400-rejected field. Endpoint HTTP failures raise `ProviderEndpointError`
(status + body snippet + endpoint + model) across OpenAI/Azure/Gemini/
Ollama gateways. Azure `stream_options` is gated on api_version
>= 2023-09-01-preview unless declared. Residual: tool *schemas* are still
sent verbatim to generic endpoints (some stricter servers reject
pydantic-style schemas) — per-endpoint schema simplification (like
Ollama's) is open if a target server demands it.

## B7 — Dead-code cleanup (Open, after experiment validation on benchmarks)
In order: delete `logicore/runtime/context_legacy/` (dead duplicate, zero
importers); delete `logicore/context_engine/` barrel + fix 4 patch strings
in `test_cases/integration/test_integration.py:109,117,127,141`; then —
only if experiment fully replaces it — delete v2 `engine.py`/`stages/`/
`store.py`/`render.py`/`ledger.py`/`units.py`/`measure.py`/`shadow.py`/
`capabilities.py`/`factory.py` (raises NotImplementedError)/`flags.py`;
remove dead `ContextOwnershipAdapter` instantiation (`agent/base.py:237`)
and unused `_core_context_engine`; unify mode vocabulary. Legacy
`manager.py` stays until `agent_runtime.py`/scripts are migrated.

## B8 — Orchestrator interplay (Open)
`ProgressiveCompressor` still runs after experiment `prepare_messages`
(>70% window) — possible double compression; gate it off in experiment
mode once benchmarks confirm. Hint semantics: experiment hints are
one-shot-visible-until-removed via the view's volatile tail; legacy
system-message injection semantics differ. `BEFORE_MODEL` hooks see the
experiment view (intended; document for hook authors).

## B9 — Summarizer cost/latency (Open)
Compaction now spends real LLM calls (v2 engine never did; legacy
compression also did). Budget/retry policy, recursion guard (summarizer
call must never re-enter prepare), and per-provider `temperature` support
(gateway `chat` has no temperature param; bridge ignores it) are open.

## B10 — Validation (Open)
Promotion gate: run the upstream experiment benchmark sets text-only
against Logicore+experiment mode and compare vs legacy. Port
`Experiments/tests/` (context memory, reasoning recovery, nudge) against
the Logicore wiring (upstream tests target the experiment `IntelligentAgent`
loop, which was deliberately not imported). LongMemEval evals exist upstream.

## B11 — Tool execution surface (partially landed)
Landed: `bash` is the only execution tool. `execute_command` and
`code_execute` removed from the registry (all presets + categories),
`ALL_TOOL_SCHEMAS`, prompts (`config/prompts.py`, `prompt_builder.py`),
feedback hints, hooks, executor non-cachable list (now includes `bash`),
activity classification, and scripts. `CodeExecuteTool` class deleted;
the former `ExecuteCommandTool` survives only as `_BashEngine`, the
internal engine backing `SmartBashTool` in `tools/bash.py`.
Open (from the bash audit report, not yet done):
- Tool results reach the model as a JSON envelope string
  (`{"tool": ..., "success": ..., "content": "STDOUT:\n..."}`) instead of
  clean text; the envelope belongs in telemetry, stdout/stderr in context.
  Upstream of `bash.py`: `_serialize_tool_result_for_model` /
  `distill_tool_result` in agent/base.py + compat.py.
- `success` maps to exit-code==0, so non-zero exits with useful output
  read as failures and invite retry loops. Map success to "tool ran",
  carry exit code in content.
- Approval: `bash` is not in SAFE_TOOLS, so non-interactive runs hang on
  approval (or time out as `needs_approval`) — reads as breakage. Decide
  a documented default for scripts/headless use.
- Audit leftovers in tools/bash.py/_BashEngine: process-group kill on
  timeout (headless Chrome class leaks), output cap preserving stderr
  tail, shell-string vs argv quoting fragility.
