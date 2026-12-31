# Provider & Gateway Architecture

Logicore separates **provider configuration** (`LLMProvider`), **runtime resilience & failover** (`ResilientGateway`), and **wire-protocol translation** (`ProviderGateway`) into a strict layered pipeline. Agents interact only with normalized contracts (`NormalizedMessage` and `StreamEvent`), allowing any backend or self-hosted server to be swapped without modifying agent, tool, or memory logic.

![Multi-Provider Gateway Architecture](../assets/multi-provider-gateway.gif)

---

## Full-System Architecture Flow

```text
Agent (Agent / BasicAgent / SmartAgent / CopilotAgent / MCPAgent)
  │
  ▼
LLMProvider (logicore/providers/)
  │  Holds credentials, SDK client(s), endpoint, ModelProfile, capability flags
  │  Delegates chat() / chat_stream() via get_gateway_for_provider(self)
  ▼
ResilientGateway (logicore/gateway/resilient.py)
  │  Applies RetryPolicy (exponential backoff + jitter)
  │  Reports success/failure to ModelAvailabilityService
  │  Enforces pre-first-token stream retry invariant (max_stream_retries=3)
  │  Executes priority-ordered failover chain via FallbackResolver
  ▼
ProviderGateway (logicore/gateway/{ollama,openai,gemini,azure}_gateway.py)
  │  Translates OpenAI-style messages/tools ↔ native SDK payloads
  │  Encodes local images to base64 & flushes deferred tool images
  │  Runs _create_with_param_retry() on HTTP 400/422 optional param rejections
  │  Wraps sync/async streams with 15s heartbeats & 180s StreamIdleTimeout
  ▼
Provider SDK / HTTP Service
  │  ollama.Client | openai.OpenAI | google.genai.Client | groq.Groq |
  │  openai.AzureOpenAI | anthropic.AnthropicFoundry | httpx.AsyncClient
  ▼
NormalizedMessage / StreamEvent  ──(on failure)──▶  Failover / ModelAvailabilityService
```

---

## Supported Providers & Aliases

Every built-in provider and OpenAI-compatible alias registered in `logicore/providers/factory.py` maps to a concrete `LLMProvider` class and `ProviderGateway`:

| Factory Name(s) | Provider Class | Gateway Class | Default Model | Detailed Guide |
|---|---|---|---|---|
| `ollama` | `OllamaProvider` | `OllamaGateway` | `gpt-oss:20b-cloud` | [Ollama](./ollama.md) |
| `openai` | `OpenAIProvider` | `OpenAIGateway` | `gpt-4` *(official endpoint only)* | [OpenAI](./openai.md) |
| `gemini` | `GeminiProvider` | `GeminiGateway` | `gemini-pro` | [Google Gemini](./gemini.md) |
| `groq` | `GroqProvider` | `OpenAIGateway` | `llama-3.3-70b-versatile` | [Groq](./groq.md) |
| `azure` | `AzureProvider` | `AzureGateway` *(delegates `responses` → `OpenAIGateway`)* | *(required — no default)* | [Azure AI](./azure.md) |
| `custom`, `openai-compatible`, `openai_compatible`, `openai-compat`, `compatible` | `CustomProvider` | `OpenAIGateway` | *(required via arg or env)* | [Custom Endpoints](./custom-endpoints.md) |
| `vllm` | `CustomProvider` | `OpenAIGateway` | *(required)* — default localhost port `8000` `/v1` | [Custom Endpoints](./custom-endpoints.md) |
| `llama-cpp`, `llamacpp`, `llama.cpp` | `CustomProvider` | `OpenAIGateway` | *(required)* — default localhost port `8080` `/v1` | [Custom Endpoints](./custom-endpoints.md) |
| `lm-studio`, `lm_studio` | `CustomProvider` | `OpenAIGateway` | *(required)* — default localhost port `1234` `/v1` | [Custom Endpoints](./custom-endpoints.md) |
| `nvidia`, `nim`, `nvidia-nim` | `CustomProvider` | `OpenAIGateway` | *(required)* — NVIDIA Integrate `/v1` | [Custom Endpoints](./custom-endpoints.md) |
| *(custom via `register_provider`)* | User subclass of `LLMProvider` | User subclass of `ProviderGateway` | User-defined | [Custom Provider Guide](./custom-provider-guide.md) |

---

## Layer 1: `LLMProvider` & `ModelProfile`

`LLMProvider` (`logicore/providers/base.py`) is the thin configuration and identity layer:
- Stores `model_name`, `api_key`, `endpoint`, SDK client instance(s), and capability flags.
- Strips `OPENAI_CAPABILITY_KEYS` (`supports_stream_options`, `supports_tool_choice`, `supports_responses_api`, `supports_keep_alive`, `supports_vision`, `max_tokens_param`) before initializing SDK clients so unknown keys never crash third-party SDK constructors.
- Calls `setup_model_profile(model_config)` to attach a `ModelProfile` (`logicore/runtime/model_profile.py`), which resolves context window size and compaction ratios in 4 priority tiers:
  1. Explicit `model_config` dict (`source="config"`)
  2. `KNOWN_REGISTRY` lookup (`source="registry"`)
  3. Name heuristic (`small` = `32768`, `large` = `200000`, `source="heuristic"`)
  4. Fallback (`standard` tier, `64000` context, `source="fallback"`)

---

## Layer 2: `ProviderGateway` & `NormalizedMessage`

### Canonical Output Contract (`NormalizedMessage`)

Every gateway's `chat()` and `chat_stream()` returns a `NormalizedMessage` (`logicore/gateway/base.py`):

| Field | Type | Description |
|---|---|---|
| `role` | `str` | Always `"assistant"` for model outputs. |
| `content` | `str` | Final assistant text (empty string when tool-only or reasoning-only). |
| `tool_calls` | `list[dict]` | OpenAI-normalized calls: `{"id", "type": "function", "function": {"name", "arguments"}}`. |
| `usage` | `dict \| None` | Canonical usage (`prompt_tokens`, `completion_tokens`, `total_tokens`, optional `prompt_tokens_details.cached_tokens` and `output_tokens_details.reasoning_tokens`). |
| `finish_reason` | `str \| None` | Stop reason (`"stop"`, `"tool_calls"`, `"length"`, `"max_tokens"`, `"incomplete"`, etc.). |
| `reasoning` | `str \| None` | Thinking / chain-of-thought text (Ollama `thinking`, Gemini `part.thought`, OpenAI/Groq/Azure `reasoning_content`, Anthropic `thinking`). |
| `reasoning_tokens` | `int \| None` | Dedicated reasoning token count when reported. |
| `thought_signature` | `bytes \| None` | Cryptographic signature from Gemini 2.5/3 thinking models (see [Gemini](./gemini.md)). |
| `server_capped` | `bool` | Indicates server-enforced output truncation. |
| `.is_truncated` | `bool` *(property)* | `True` when `finish_reason` is in `TRUNCATED_FINISH_REASONS` (`length`, `max_tokens`, `max_tokens_reached`, `max_output_tokens`, `token_limit`, `incomplete`). |

### Streaming Lifecycle (`_queue_stream`, `_async_iter_stream`, `StreamEmitter`)

- Sync SDK iterators (`OpenAIGateway`, `AzureGateway`, `OllamaGateway`, and `GeminiGateway` fallback) run in a daemon `threading.Thread` pushing into `queue.Queue`, drained asynchronously by `_queue_stream(q, on_event)` so the `asyncio` event loop never blocks.
- Native async streams (`GeminiGateway` primary path) are wrapped in `_async_iter_stream(stream, on_event)`.
- Both helpers enforce:
  1. **15-second `heartbeat` events** during upstream silence (prompt evaluation or long reasoning).
  2. **180-second `StreamIdleTimeout`** to prevent hung sockets.
- `ProviderGateway.stream(...)` wraps `chat_stream(...)` onto `StreamEmitter`, yielding `StreamEvent`s: `token`, `reasoning`, `tool_call_chunk`, `heartbeat`, `usage`, `done`, `error`.

### Automatic Wire-Protocol Compatibility Guards

1. **`_create_with_param_retry()` (up to 4 attempts)**: Catches HTTP `400`/`422` errors caused by unsupported optional parameters and automatically strips `stream_options`, `tool_choice`, `max_output_tokens`, `reasoning_effort`, `temperature`, `stop`, or rewrites `max_tokens` ↔ `max_completion_tokens`. Non-recoverable failures raise `ProviderEndpointError` with `status_code`, `body_snippet` (500 chars), `endpoint`, and `model`.
2. **`_flush_deferred_tool_images()`**: Moves `image_url` blocks out of `role="tool"` messages into a labeled follow-up `role="user"` message for strict OpenAI-compatible servers (and `types.Part.from_bytes` in [GeminiGateway](./gemini.md)).
3. **`extract_tool_calls_from_text()`**: Recovers fenced JSON tool calls emitted as plain text by open-weights models that omit native `tool_calls`.
4. **Safety vs. Vision Disambiguation (`logicore/gateway/errors.py`)**: `is_image_capability_error(exc)` returns `False` whenever `is_safety_error(exc)` is `True`, preventing moderation refusals from being misclassified as missing vision support.

---

## Layer 3: Resilience, Health Tracking & Failover

### Error Classification (`classify_endpoint_error`)

`logicore/gateway/errors.py` maps raw exceptions to canonical categories: `safety_moderation`, `auth` (`401`/`403`), `rate_limit` (`429`), `image_capability`, `context_length`, `param_unsupported` (`400`/`422`), `transient` (`5xx`), `timeout` (`408`/`TimeoutError`), and `unknown`.

### `RetryPolicy` (`logicore/providers/policies.py`)

Backoff formula: `delay = min(base_delay * (exponential_base ** (attempt - 1)), max_delay)` (doubled for `RATE_LIMIT`), plus random `jitter`.

| Preset | `max_attempts` | `base_delay` | `max_delay` | `exponential_base` | `jitter` |
|---|---|---|---|---|---|
| `DEFAULT_RETRY_POLICY` | `5` | `1.0s` | `60.0s` | `2.0` | `0.1` |
| `AGGRESSIVE_RETRY_POLICY` | `10` | `0.5s` | `30.0s` | `2.0` | `0.1` |
| `CONSERVATIVE_RETRY_POLICY` | `3` | `2.0s` | `120.0s` | `2.0` | `0.1` |
| `NO_RETRY_POLICY` | `1` | `1.0s` | `60.0s` | `2.0` | `0.1` |

- **Retried**: `RATE_LIMIT`, `NETWORK`, `TIMEOUT`, `SERVER_ERROR`, `UNKNOWN`.
- **Terminal (fail fast / failover immediately)**: `AUTH`, `QUOTA_EXCEEDED`, `MODEL_NOT_FOUND`, `INVALID_REQUEST`.

### `ModelAvailabilityService` (`logicore/providers/availability.py`)

Thread-safe health state machine per `provider_id`, paired with priority-ordered failover via `FallbackResolver`:

![ModelAvailabilityService Health State Machine & Failover](../assets/provider-resilience-state-machine.gif)

`AvailabilityConfig` defaults: `failure_threshold=3`, `terminal_threshold=10`, `base_cooldown_seconds=5.0` (`4x` on `RATE_LIMIT`, `2x` on `SERVER_ERROR`, exponential up to `32x`), `max_cooldown_seconds=300.0`, `terminal_check_interval=30m`, `auto_health_check=True`, `health_check_interval=5m`.

### `ResilientGateway` Invariants (`logicore/gateway/resilient.py`)

- **Pre-first-token stream retry**: Retries transient stream failures up to `max_stream_retries=3` **only when zero tokens have been emitted**. Once streaming output has begun, errors propagate cleanly rather than corrupting partial text.
- **No blind transport retries on deterministic errors**: HTTP `400`, `401`, `403`, `404`, `413`, `422`, `429`, `IncompleteOutput`, `server_capped`, and context-length errors bypass stream transport retry so `TurnRecoveryController` or `FallbackResolver` can act immediately.
- **Dynamic attribute forwarding**: `ResilientGateway` forwards `think` (`__setattr__`) and provider-specific helper attributes such as Gemini context cache methods (`__getattr__`) transparently to `_inner_gateway`.
- **Media attachment size limit (`LOGICORE_MAX_MEDIA_BYTES`)**: Shared media encoding utilities (`logicore/providers/utils.py`) enforce a configurable byte ceiling via the `LOGICORE_MAX_MEDIA_BYTES` environment variable.

### Multi-Provider Failover Example

```python
from logicore.providers import create_provider
from logicore.providers.availability import ModelAvailabilityService
from logicore.providers.policies import FallbackResolver, CONSERVATIVE_RETRY_POLICY

availability = ModelAvailabilityService()
availability.register_provider("primary", create_provider("openai", model="gpt-4o"), priority=1)
availability.register_provider("secondary", create_provider("groq", model="llama-3.3-70b-versatile"), priority=2)
availability.register_provider("local", create_provider("ollama", model="qwen3:8b"), priority=3)

resolver = FallbackResolver(availability, retry_policy=CONSERVATIVE_RETRY_POLICY)

async def ask(messages):
    return await resolver.execute_with_fallback(
        lambda prov, msgs: prov.chat(msgs),
        messages,
    )
```
