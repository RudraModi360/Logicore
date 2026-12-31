# Retry, Failover & Self-Healing Recovery

Logicore does not rely on a single naive retry loop. Instead, every `Agent` ships with a **5-layer recovery stack** spanning transport retries, runtime config thresholds, per-attempt one-shot circuit breakers, per-turn self-healing nudges, and idempotent tool-level auto-recovery.

---

## Architecture Overview (5 Recovery Layers)

| Layer | Component | Module | Scope | Configurable via |
|---|---|---|---|---|
| **1. Transport & Failover** | `ResilientGateway` + `RetryPolicy` + `ModelAvailabilityService` | `logicore/gateway/resilient.py`, `logicore/gateway/policies.py` | Network errors, 5xx, 429 rate limits, pre-first-token stream drops, multi-provider failover | `agent.gateway = get_resilient_gateway(...)` |
| **2. Runtime Thresholds** | `RuntimeConfig` (`RetryConfig`, `LoopDetectionConfig`, `ToolConfig`) | `logicore/runtime/config.py` | Orchestrator retry limits, backoff/jitter, loop detection escalation, tool timeouts & dedup | `agent.runtime_config` or `LOGICORE_*` env vars |
| **3. Per-Attempt Guards** | `TurnRetryState` + `TransitionReason` | `logicore/agent/turn_retry_state.py` | Prevents infinite blind retries on a single API call via 11 one-shot guards (`max_retries=3`) | Automatic per-iteration (`ChatOrchestrator`) |
| **4. Per-Turn Self-Healing** | `TurnRecoveryController` | `logicore/agent/turn_recovery.py` | Truncation/`IncompleteOutput`, server output caps, narrated-next-step, parrot loops, approach pivots, premature finish | Automatic per-turn (`ChatOrchestrator`) |
| **5. Tool Recovery & Hooks** | `ToolExecutor` + `FeedbackHandler` + `register_builtin_hooks` | `logicore/agent/tool_executor.py`, `feedback_handler.py`, `builtin_hooks.py` | Idempotent tool retries, `edit_file` read-before-edit auto-heal, user correction hints, stop/output hooks | `ToolExecutor(...)`, `HookSystem`, `FeedbackHandler` |

---

## Layer 1: Gateway Transport Retry & Failover (`agent.gateway`)

`Agent.__init__` automatically wraps `self.provider` in `get_resilient_gateway(self.provider)` using `DEFAULT_RETRY_POLICY`. You can replace `agent.gateway` at any time to customize retry aggressiveness, stream retry limits, or multi-provider failover.

### `ResilientGateway` Constructor Parameters

| Parameter | Type | Default | Description |
|---|---|---|---|
| `provider` | `LLMProvider` | *(required)* | Primary provider instance. |
| `availability` | `ModelAvailabilityService \| None` | `None` | Optional health tracker & priority-ordered failover registry. |
| `retry_policy` | `RetryPolicy \| None` | `DEFAULT_RETRY_POLICY` | Backoff and attempt-count policy. |
| `enable_failover` | `bool` | `True` | Automatically falls over to the next healthy provider in `availability.get_fallback_chain()`. |
| `enable_stream_retry` | `bool` | `True` | Retries transient mid-stream transport disconnects (`stream`, `chunk`, `incomplete`, `partial`, `connection reset`, `connection closed`). |
| `max_stream_retries` | `int` | `3` | Maximum pre-first-token stream retries (`0.5s * 2^(attempt-1)` backoff). |

### Built-In `RetryPolicy` Presets (`logicore.gateway.policies`)

| Preset | `max_attempts` | `base_delay` | `max_delay` | `exponential_base` | `jitter` |
|---|---|---|---|---|---|
| `DEFAULT_RETRY_POLICY` | `5` | `1.0s` | `60.0s` | `2.0` | `0.1` |
| `AGGRESSIVE_RETRY_POLICY` | `10` | `0.5s` | `30.0s` | `2.0` | `0.1` |
| `CONSERVATIVE_RETRY_POLICY` | `3` | `2.0s` | `120.0s` | `2.0` | `0.1` |
| `NO_RETRY_POLICY` | `1` | `1.0s` | `60.0s` | `2.0` | `0.1` |

### Key Safety Invariants

- **Zero-token stream invariant**: `ResilientGateway.chat_stream()` only retries or fails over when `accumulated_content` is empty. Once a single token has been emitted to the consumer, errors propagate cleanly rather than duplicating streamed output.
- **Deterministic errors bypass transport retry**: HTTP `400`, `401`, `403`, `404`, `413`, `422`, `429`, `IncompleteOutput`, `server_capped`, and context-length errors skip stream transport retries so higher layers (`TurnRecoveryController` / `TurnRetryState` / `FallbackResolver`) can resolve them immediately.
- **Transparent attribute forwarding**: `ResilientGateway` proxies `think` (`__setattr__`) and provider-specific methods such as Gemini cache helpers (`__getattr__`) directly to the active inner gateway.

### Configuring `agent.gateway` on an `Agent`

```python
from logicore import Agent
from logicore.providers import create_provider
from logicore.providers.availability import ModelAvailabilityService
from logicore.gateway.resilient import get_resilient_gateway
from logicore.gateway.policies import RetryPolicy, CONSERVATIVE_RETRY_POLICY

# Option A: Custom RetryPolicy on a single provider
agent = Agent(provider="openai", model="gpt-4o-mini")
agent.gateway = get_resilient_gateway(
    agent.provider,
    retry_policy=RetryPolicy(max_attempts=4, base_delay=1.5, max_delay=30.0, jitter=0.15),
    enable_stream_retry=True,
    max_stream_retries=2,
)

# Option B: Multi-provider failover chain
availability = ModelAvailabilityService()
availability.register_provider("primary", create_provider("openai", model="gpt-4o"), priority=1)
availability.register_provider("fallback", create_provider("groq", model="qwen/qwen3.8-27b"), priority=2)
availability.register_provider("local", create_provider("ollama", model="nemotron-3.5-bolt:e4b"), priority=3)

agent.gateway = get_resilient_gateway(
    agent.provider,
    availability=availability,
    retry_policy=CONSERVATIVE_RETRY_POLICY,
    enable_failover=True,
)
```

---

## Layer 2: `RuntimeConfig` Retry, Loop Detection & Tool Config (`agent.runtime_config`)

`Agent.__init__` loads `self.runtime_config = RuntimeConfig.from_settings()`. You can tune it in Python directly on `agent.runtime_config` or via environment variables before initializing the agent.

### `RetryConfig` (`agent.runtime_config.retry`)

| Field | Env Variable | Default | Description |
|---|---|---|---|
| `max_attempts` | `LOGICORE_RETRY_MAX_ATTEMPTS` | `3` | Max orchestrator-level retry attempts for retryable LLM errors. |
| `base_delay_ms` | `LOGICORE_RETRY_BASE_DELAY` | `1000` *(500 via `from_settings`)* | Initial backoff delay in milliseconds. |
| `use_exponential_backoff` | `LOGICORE_RETRY_EXPONENTIAL` | `True` | Exponential vs. linear backoff scaling. |
| `max_delay_ms` | — | `30000` | Maximum delay cap in milliseconds. |
| `jitter_factor` | — | `0.1` | Random jitter factor (`0.0–1.0`). |
| `retryable_patterns` | — | `["empty", "tool calls", "model output must contain", "output text or tool calls", "unexpected", "internal server error", "status code: -1", "status code: 500", "status code: 502", "status code: 503", "timeout", "connection"]` | Case-insensitive error substrings eligible for retry. |

### `LoopDetectionConfig` (`agent.runtime_config.loop_detection`)

| Field | Env Variable | Default | Description |
|---|---|---|---|
| `enabled` | `LOGICORE_LOOP_DETECTION_ENABLED` | `True` | Enables loop detection & recovery escalation. |
| `tool_call_threshold` | `LOGICORE_LOOP_TOOL_THRESHOLD` | `5` | Consecutive identical tool calls before flagging a loop. |
| `content_repetition_threshold` | `LOGICORE_LOOP_CONTENT_THRESHOLD` | `10` | Repeated content chunk threshold (`content_chunk_size=50`, `max_content_history=5000`). |
| `llm_check_after_turns` | `LOGICORE_LOOP_LLM_CHECK_AFTER` | `20` | Turn threshold before activating LLM-based semantic loop checks (`llm_check_interval=10`, range `5..15`, `llm_confidence_threshold=0.9`). |
| `use_llm_fallback` | `LOGICORE_LOOP_LLM_FALLBACK` | `True` | Enables LLM-based semantic loop fallback. |
| `stagnant_turns_threshold` | — | `5` | Turns with no measurable state progress before escalation. |
| `result_similarity_threshold` | — | `0.95` | Similarity threshold for near-identical tool outputs. |
| `escalation_levels` | — | `[GUIDANCE, TOOL_COOLDOWN, TERMINATE]` | Ordered `RecoveryEscalationLevel` progression. |
| `max_recovery_attempts_per_level` | — | `2` | Attempts per escalation tier before moving to the next level. |

### `ToolConfig` & Top-Level `RuntimeConfig` Settings

| Field | Env Variable | Default | Description |
|---|---|---|---|
| `max_turns` | `LOGICORE_MAX_TURNS` | `40` | Maximum turns per chat session. |
| `max_history_messages` | `LOGICORE_MAX_HISTORY` | `100` | Maximum message history length. |
| `http_timeout_seconds` | `LOGICORE_HTTP_TIMEOUT` | `20.0` *(30.0 via `from_settings`)* | Default HTTP timeout in seconds. |
| `tool.max_output_chars` | `LOGICORE_TOOL_MAX_OUTPUT` | `12000` | Maximum tool output characters kept inline (`max_output_tokens=3000`). |
| `tool.execution_timeout_seconds` | `LOGICORE_TOOL_TIMEOUT` | `300` *(60 via `from_settings`)* | Tool execution timeout setting. |
| `tool.default_cooldown_seconds` | `LOGICORE_TOOL_COOLDOWN` | `30` *(60 via `from_settings`)* | Cooldown applied to a tool during `TOOL_COOLDOWN` escalation. |
| `tool.enable_deduplication` | `LOGICORE_TOOL_DEDUP` | `True` | Enables tool call deduplication (`dedup_window_seconds=5`, `cache_ttl_seconds=300`). |
| `tool.result_cache_max_entries` / `ttl` | `LOGICORE_DEDUP_RESULT_CACHE_MAX` / `_TTL` | `500` / `600s` | Layer 1 persistent tool result cache limits. |
| `tool.file_cache_max_entries` / `bytes` | `LOGICORE_DEDUP_FILE_CACHE_MAX` / `_BYTES` | `100` / `25 MiB` | Layer 3 file state cache limits. |

### Tuning `agent.runtime_config` at Runtime

```python
from logicore import Agent
from logicore.runtime.config import RecoveryEscalationLevel

agent = Agent(provider="ollama", model="qwen3:8b")

# Tune orchestrator retry behavior
agent.runtime_config.retry.max_attempts = 5
agent.runtime_config.retry.base_delay_ms = 750
agent.runtime_config.retry.max_delay_ms = 15000

# Tighten loop detection for deterministic automation
agent.runtime_config.loop_detection.tool_call_threshold = 3
agent.runtime_config.loop_detection.stagnant_turns_threshold = 4
agent.runtime_config.loop_detection.escalation_levels = [
    RecoveryEscalationLevel.GUIDANCE,
    RecoveryEscalationLevel.TOOL_COOLDOWN,
    RecoveryEscalationLevel.TERMINATE,
]
```

---

## Layer 3: Per-Attempt One-Shot Guards (`TurnRetryState`)

`TurnRetryState` (`logicore/agent/turn_retry_state.py`) is instantiated fresh on every outer turn-loop iteration (`max_retries=3`). Each recovery branch is protected by a **one-shot boolean guard** so the same fix can never fire in an infinite loop on a single API call:

| Category | One-Shot Boolean Guard(s) | Purpose |
|---|---|---|
| **Auth / Credentials** | `credential_rotation_attempted`, `oauth_refresh_attempted` | Rotates API keys or refreshes OAuth tokens at most once per attempt. |
| **Payload / Format** | `format_recovery_attempted`, `thinking_signature_retry_attempted`, `image_shrink_retry_attempted`, `multimodal_content_retry_attempted`, `invalid_encrypted_content_retry_attempted` | Strips invalid thinking signatures, shrinks oversized images, downgrades unsupported multimodal parts, or recovers malformed encrypted content once. |
| **Transport / Rate Limit** | `rate_limit_retry_attempted`, `transient_error_retry_attempted` | Allows one orchestrator-level recovery retry after gateway exhaustion. |
| **Context / Output** | `context_compression_attempted`, `max_output_tokens_escalated` | Triggers emergency context compression (`restart_with_compressed_messages`) or output-token continuation (`restart_with_length_continuation`) at most once. |

Every recovery transition is appended to `TurnRetryState.transition_history` with an auditable `TransitionReason` (`INITIAL`, `TOOL_USE`, `CONTEXT_COMPRESSED`, `CREDENTIAL_ROTATED`, `RATE_LIMITED`, `EMPTY_RESPONSE`, `MAX_OUTPUT_TOKENS_ESCALATED`, `FORMAT_RECOVERY`, `PERMISSION_DENIED`, `STOP_HOOK_BLOCKING`).

---

## Layer 4: Per-Turn Self-Healing Controller (`TurnRecoveryController`)

`TurnRecoveryController` (`logicore/agent/turn_recovery.py`) tracks multi-step turn health and injects targeted recovery nudges so models recover automatically instead of stalling or returning half-finished output:

| Recovery Mechanism | Default Limit / Threshold | Behavior |
|---|---|---|
| **Server-capped truncation (`server_capped`)** | `server_cap_retries < 3` | Injects `server_cap_nudge()` instructing the model to split large writes via `write_file_chunked` or `write_file(append=true)` instead of retrying a single-shot huge output. |
| **Budget-raisable `IncompleteOutput`** | `reasoning_retry_max=2`, `reasoning_retry_multiplier=4`, `reasoning_retry_effort="minimal"` | Calls `capped_retry_budget()` (bounded by `num_ctx - prompt_est - 256`), lowers reasoning effort if thinking consumed ≥45% of output tokens, and retries. Falls back to salvaging `partial_text` with a truncation notice if exhausted. |
| **Narrated next-step detection** | `MAX_NARRATED_RETRIES=2` | Detects replies like *"Let me check the file..."* that omitted the tool call (`announces_next_step()`) and nudges the model to emit the tool call immediately. |
| **Same-response parrot detection** | `MAX_CONSECUTIVE_SAME_RESPONSE=3` | Hashes prose replies (`MD5`) and drops reasoning echo (`should_echo_reasoning()`) when the model repeats verbatim. |
| **Approach pivots + reflection** | `max_loop_pivots=2`, `loop_pivot_reflection=True` | Pauses tools for a single 3-bullet root-cause reflection (`build_reflection_prompt()`), sanitizes it, then re-enables tools with `build_pivot_execute_prompt()`. |
| **Step-health & goal checkpoints** | `step_failure_nudge_threshold=2`, `goal_checkpoint_interval=8`, `goal_stall_steps=8` | Injects `step_health_prompt()` after consecutive unproductive steps and `goal_check_prompt()` past `soft_steps` (escalating if `turn_mutations == 0`). |
| **Premature-finish verification** | `max_premature_finish_checks=1` | Blocks premature final answers when plan items, open tasks, loop-blocked calls, or unresolved failures remain (`premature_finish_prompt()`). |
| **Free bookkeeping refund** | `MAX_FREE_BOOKKEEPING=6` | Refunds a step counter when a batch consisted purely of bookkeeping calls with zero blocked calls. |
| **Mechanical wrap-up** | On hard stop / budget exhaustion | Synthesizes a grounded summary of touched files, milestone statuses, recent step issues, and notes (`mechanical_wrap_up()`). |

---

## Layer 5: Tool-Level Auto-Recovery, Feedback & Built-In Hooks

### 1. Idempotent Tool Auto-Retry & `edit_file` Auto-Heal (`ToolExecutor`)

Inside `ToolExecutor.execute()` (`logicore/agent/tool_executor.py`):
- **Error classification (`classify_tool_error`)**: Failed tool outputs are classified into a `RecoveryAction`. Auto-retry is **strictly gated to idempotent `safe` tools** (excluding `_NON_CACHABLE_TOOLS`: `delete_file`, `bash`, `git_command`):
  - `RecoveryAction.ROTATE_CREDENTIAL` → rotates MCP/OAuth credentials via `_rotate_credentials()` and retries once.
  - `RecoveryAction.RETRY_SAME` → waits `0.5s` and retries once.
  - `RecoveryAction.BACKOFF_AND_RETRY` → waits `retry_after_seconds` (or `5.0s` on HTTP 429, `1.0s` on 5xx, clamped to `0.1s–15.0s`) and retries once.
- **`edit_file` read-before-edit auto-heal**: If `edit_file` fails with `"file must be read before editing"`, `ToolExecutor` automatically runs `read_file` on `file_path` and retries `edit_file` once.
- **Dual-layer execution timeouts**: Controlled by `default_tool_timeout` (`LOGICORE_TOOL_TIMEOUT`, default `30s`) and `max_tool_timeout` (`LOGICORE_TOOL_TIMEOUT_MAX`, default `300s`). `bash` receives a `+5.0s` grace buffer so its internal process-tree killer finishes cleanly before `asyncio.wait_for` cancels it.

### 2. User Feedback & Correction Injection (`FeedbackHandler`)

`ChatOrchestrator` clones a per-session `FeedbackHandler` (`logicore/agent/feedback_handler.py`) backed by `FeedbackDetector(min_confidence=0.6)`:
- Detects mid-conversation user corrections (with optional LLM fallback) and records them on `session.add_correction(...)`.
- Injects targeted recovery hints on tool denials (`handle_tool_denied()`) and tool-specific failure hints (`handle_tool_failed()`) for `bash`, `write_file`, `edit_file`, `read_file`, and `list_files`.

### 3. Built-In Verification & Output Hooks (`register_builtin_hooks`)

`logicore/agent/builtin_hooks.py` provides four built-in hooks that can be toggled individually via `register_builtin_hooks(hook_system, enabled={...})`:

| Hook Name | Hook Point | Priority | Purpose |
|---|---|---|---|
| `verification_stop` | `AFTER_TURN` | `100` | Warns if zero tools ran after iteration 1, open tasks remain after iteration 3, or the same tool was called ≥3 times in one turn. |
| `error_rate_stop` | `AFTER_TURN` | `110` | Warns if ≥3 of the last 10 messages are tool errors, prompting a strategy shift. |
| `tool_error_injection` | `AFTER_TOOL_EXECUTION` | `50` | Appends actionable hints for `"not found"`, `"permission denied"`, `"timeout"`, and `"invalid"` tool errors. |
| `tool_output_validation` | `AFTER_TOOL_EXECUTION` | `60` | Flags empty outputs on read/search tools, error keywords inside `"success": True` results, unconfirmed `write_file` creations, silent `bash` runs, and missing `read_file` targets. |

```python
from logicore.agent.builtin_hooks import register_builtin_hooks

# Disable specific built-in hooks if you want raw, unmodified tool results:
register_builtin_hooks(
    hook_system,
    enabled={
        "verification_stop": True,
        "error_rate_stop": True,
        "tool_error_injection": True,
        "tool_output_validation": False,
    },
)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Agent fails immediately on transient 502/503 or rate limit | `NO_RETRY_POLICY` or `LOGICORE_RETRY_MAX_ATTEMPTS=1` is set. | Use `DEFAULT_RETRY_POLICY` (or `AGGRESSIVE_RETRY_POLICY`) on `agent.gateway` and keep `agent.runtime_config.retry.max_attempts >= 3`. |
| Streaming response aborts instead of failing over mid-sentence | `ResilientGateway` enforces the zero-token stream invariant to prevent duplicated output. | Expected safety behavior; catch the error in your caller or use non-streaming `agent.chat()` if full-response failover is required. |
| Destructive tool (e.g., `bash`, `delete_file`) is not auto-retried on transient failure | `ToolExecutor` restricts auto-retry strictly to idempotent `safe` tools. | Intentional safety boundary; let the LLM inspect the error and decide whether to retry. |
| Agent stops early with `[APPROACH PIVOT]` or `Stopped early (...)` | `LoopDetectionConfig` or `TurnRecoveryController` detected repeated identical calls or stagnant steps. | Increase `agent.runtime_config.loop_detection.tool_call_threshold` / `stagnant_turns_threshold`, or inspect `agent.print_execution_summary()` to see which tool stalled. |
