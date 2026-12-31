# OpenAI Provider (`OpenAIProvider` & `OpenAIGateway`)

`OpenAIProvider` connects Logicore to the official OpenAI API (and optionally to OpenAI-compatible proxies when given a custom `endpoint`). It supports both the **Responses API** and **Chat Completions**, automatic parameter rewrites (`max_tokens` → `max_completion_tokens`) for reasoning models, multimodal vision with deferred tool-image flushing, and streaming with usage accounting.

---

## Installation

```bash
pip install openai
# (included in logicore[all], logicore[groq], and logicore[azure])
```

---

## Configuration Reference

### Constructor Parameters (`OpenAIProvider.__init__` / `create_provider("openai", ...)`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` / `model_name` | `str` | `"gpt-4"` *(official endpoint only)* | OpenAI model ID (e.g., `"gpt-4o"`, `"gpt-4o-mini"`, `"o3-mini"`). Raises `ValueError` if custom `endpoint` is passed without an explicit `model`. |
| `api_key` | `str \| None` | `os.getenv("OPENAI_API_KEY")` | OpenAI API key. Raises `ValueError` if missing. |
| `endpoint` / `base_url` | `str \| None` | `None` | Custom base URL. Normalized via `normalize_openai_base_url()` (strips trailing `/`, `/chat/completions`, `/responses`). |
| `timeout` | `float` | `120.0` | SDK request timeout in seconds. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & capability overrides (see [Configuration Parameters](#configuration-parameters)). |
| `supports_responses_api` | `bool` | `True` (official) / `False` (custom) | Routes via `client.responses.create` vs. `client.chat.completions.create`. |
| `supports_stream_options` | `bool` | `True` (official) / `False` (custom) | Sends `stream_options={"include_usage": True}` on Chat Completions streams. |
| `supports_tool_choice` | `bool` | `True` (official) / `False` (custom) | Sends `tool_choice="auto"` when `tools` are provided. |
| `max_tokens_param` | `str` | `"max_tokens"` | Parameter key for output token limits (`"max_tokens"` or `"max_completion_tokens"`). |
| `supports_vision` | `bool \| None` | `True` | Declares `ProviderCapability.VISION`. |

### Environment Variables

| Variable | Effect |
|---|---|
| `OPENAI_API_KEY` | Fallback API key when `api_key` is omitted. |

---

## Configuration Parameters

Pass these keys inside `model_config={...}` to tune `ModelProfile` (`logicore/runtime/model_profile.py`) and wire behavior. Built-in registry entries include `gpt-4o` (`128000`, `standard`) and `gpt-4o-mini` (`128000`, `small`).

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | Registry or `64000` | Total context window budget for the Context Engine. |
| `model_tier` | `str` | `"standard"` | Tier preset (`"small"`, `"standard"`, `"large"`). Sets default `masking_ratio` (`0.55`/`0.65`/`0.70`) and `compression_ratio` (`0.75`/`0.80`/`0.85`). |
| `masking_ratio` | `float` `(0..1)` | Tier default | Fraction of context window triggering tool-output masking. |
| `compression_ratio` | `float` `(0..1)` | Tier default | Fraction of context window triggering history summarization. |
| `min_prunable_ratio` / `min_prunable_tokens` | `float` / `int` | `0.125` *(min 500)* | Minimum prunable token threshold. |
| `distillation_threshold_ratio` / `distillation_threshold_tokens` | `float` / `int` | `0.10` *(min 500)* | Threshold for distilling large tool outputs. |
| `distillation_excerpt_divisor` | `int` | `40` | Controls excerpt character length (`max(200, context_length // divisor)`). |
| `preserve_recent_ratio` / `preserve_recent_count` | `float` / `int` | `0.30` / `clamp(ctx//4000, 5, 40)` | Budget and count of recent turns preserved verbatim. |
| `reserved_response_ratio` / `reserved_response_cap` | `float` / `int` | `0.25` / `4096` | Tokens reserved for model replies. |
| `hard_limit_margin` | `float` `(0..1)` | `0.05` | Safety margin below `context_length - reserved_response_tokens`. |
| `system_prompt_ratio` / `system_prompt_cap` | `float` / `int` | `0.15` / `16000` | Max system prompt token budget (alias: `system_prompt_max_tokens`). |
| `supports_responses_api` | `bool` | `True` (official) / `False` (custom) | Wire flag override for Responses API vs. Chat Completions. |
| `supports_stream_options` | `bool` | `True` (official) / `False` (custom) | Wire flag override for `stream_options={"include_usage": True}`. |
| `supports_tool_choice` | `bool` | `True` (official) / `False` (custom) | Wire flag override for `tool_choice="auto"`. |
| `max_tokens_param` | `str` | `"max_tokens"` | Set `"max_completion_tokens"` for o-series reasoning models to skip initial 400 retry. |

---

## Streaming vs. Non-Streaming

`OpenAIProvider` supports both streaming (`chat_stream()` / `agent.stream()`) and non-streaming (`chat()` / `agent.chat()`).

> **If streaming is unsupported by a specific model/org tier (e.g., restricted reasoning models) or proxy:** use `await provider.chat(...)` or `await agent.chat(...)` instead of `chat_stream()` / `agent.stream()`.

### Streaming (`chat_stream()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("openai", model="gpt-4o")

    def on_token(delta: str):
        print(delta, end="", flush=True)

    msg = await provider.chat_stream(
        messages=[{"role": "user", "content": "List 3 Python asyncio pitfalls."}],
        on_token=on_token,
        max_tokens=400,
    )
    print("\nUsage:", msg.usage)

asyncio.run(main())
```

### Non-Streaming (`chat()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("openai", model="gpt-4o-mini")
    msg = await provider.chat(
        messages=[{"role": "user", "content": "Define idempotency in one sentence."}],
        temperature=0.0,
        max_tokens=128,
    )
    print(msg.content)
    print("Usage:", msg.usage)

asyncio.run(main())
```

---

## Capabilities

| `ProviderCapability` | Status | Notes |
|---|---|---|
| `CHAT` | Supported | Routes to Responses API (`supports_responses_api=True`) or Chat Completions (`False`). |
| `STREAMING` | Supported | Threaded queue stream with `15s` heartbeats, `180s` idle timeout, and `response.completed` / `stream_options` usage capture. |
| `TOOLS` | Supported | Automatic tool schema conversion between Chat Completions and Responses API formats. |
| `VISION` | Supported | Local images auto-encoded to base64; tool-returned images flushed into a labeled follow-up user turn. |
| `JSON_MODE` | Supported | Supported natively. |
| `EMBEDDINGS` | **Unsupported** | Not declared on `OpenAIProvider`; use a dedicated embedding client. |

---

## Usage Recipes

### 1. Reasoning Models (`o3-mini`, `o1`, etc.)

```python
provider = create_provider(
    "openai",
    model="o3-mini",
    max_tokens_param="max_completion_tokens",
    model_config={"context_length": 200000, "model_tier": "large"},
)
msg = await provider.chat(
    messages=[{"role": "user", "content": "Prove sqrt(2) is irrational."}],
    reasoning_effort="medium",
    max_tokens=1024,
)
print("Reasoning:", msg.reasoning)
print("Answer:", msg.content)
```

> Even if `max_tokens_param` is left at `"max_tokens"` or `temperature` is passed, `_create_with_param_retry()` automatically rewrites `max_tokens` → `max_completion_tokens` and strips unsupported fields on HTTP 400.

### 2. Forcing Chat Completions Instead of Responses API

```python
provider = create_provider(
    "openai",
    model="gpt-4o-mini",
    supports_responses_api=False,
)
```

### 3. Official Endpoint vs. Custom Proxy

When a custom `endpoint` is supplied, `supports_responses_api`, `supports_stream_options`, and `supports_tool_choice` all default to `False`, and `model` is required. For non-OpenAI servers without `OPENAI_API_KEY`, use [`CustomProvider`](./custom-endpoints.md).

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ValueError: OpenAI API key is required` | `OPENAI_API_KEY` not set and `api_key` omitted. | Export `OPENAI_API_KEY` or pass `api_key="..."`. |
| `ValueError` on custom `endpoint` without `model` | Guard prevents silently sending `"gpt-4"` to a foreign endpoint. | Pass an explicit `model="..."`. |
| `404` on `/responses` via proxy | Proxy only serves `/chat/completions`. | Pass `supports_responses_api=False` (default on custom endpoints). |
| `400 Unsupported parameter: max_tokens` | Reasoning model requires `max_completion_tokens`. | Auto-retried by `_create_with_param_retry()`, or pass `max_tokens_param="max_completion_tokens"`. |
| Missing `usage` in streamed responses | `supports_stream_options=False` on a custom endpoint that supports it. | Pass `supports_stream_options=True`. |
