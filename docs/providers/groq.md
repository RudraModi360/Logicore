# Groq Provider (`GroqProvider` & `OpenAIGateway`)

`GroqProvider` connects Logicore to Groq's ultra-low-latency LPU inference cloud (and optionally to Groq-compatible custom endpoints). It uses a **dual-client architecture**: `groq.Groq` for Chat Completions and an `openai.OpenAI` `_responses_client` for Groq's Responses API so prompt-cache metrics (`cached_tokens`) are captured automatically on official Groq endpoints.

---

## Installation

```bash
pip install "logicore[groq]"
# or directly:
pip install groq openai
```

---

## Configuration Reference

### Constructor Parameters (`GroqProvider.__init__` / `create_provider("groq", ...)`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` / `model_name` | `str` | `"llama-3.3-70b-versatile"` | Groq model ID (e.g., `"llama-3.3-70b-versatile"`, `"qwen/qwen3-32b"`, `"openai/gpt-oss-120b"`). |
| `api_key` | `str \| None` | `os.getenv("GROQ_API_KEY")` | Groq API key. Raises `ValueError` if missing. |
| `endpoint` / `base_url` | `str \| None` | `None` | Custom base URL. When custom, `supports_responses_api`, `supports_stream_options`, and `supports_tool_choice` default to `False`. |
| `timeout` | `float` | `120.0` | Request timeout in seconds applied to both `client` and `_responses_client`. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & capability overrides (see [Configuration Parameters](#configuration-parameters)). |
| `supports_responses_api` | `bool` | `True` (official) / `False` (custom) | Routes via `_responses_client.responses.create` (returns `cached_tokens` in `response.completed`) vs. `client.chat.completions.create`. |
| `supports_stream_options` | `bool` | `True` (official) / `False` (custom) | Sends `stream_options={"include_usage": True}` on Chat Completions streams. |
| `supports_tool_choice` | `bool` | `True` (official) / `False` (custom) | Sends `tool_choice="auto"` when `tools` are provided. |
| `supports_vision` | `bool \| None` | `None` (`False`) | Opt-in flag for multimodal Groq models (e.g., Llama 4 Scout/Maverick). |
| `max_tokens_param` | `str` | `"max_tokens"` | Parameter key for output token caps. |

### Environment Variables

| Variable | Effect |
|---|---|
| `GROQ_API_KEY` | Fallback API key when `api_key` is omitted. |

---

## Configuration Parameters

Pass these keys inside `model_config={...}` to tune `ModelProfile` (`logicore/runtime/model_profile.py`) and stay inside tight Groq TPM budgets.

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | `64000` *(or heuristic)* | Context window budget for the Context Engine (set lower, e.g. `16384`–`32768`, on free-tier TPM caps). |
| `model_tier` | `str` | `"standard"` | Tier preset (`"small"`, `"standard"`, `"large"`). Sets default `masking_ratio` (`0.55`/`0.65`/`0.70`) and `compression_ratio` (`0.75`/`0.80`/`0.85`). |
| `masking_ratio` | `float` `(0..1)` | Tier default (`0.65`) | Fraction of context window triggering tool-output masking. |
| `compression_ratio` | `float` `(0..1)` | Tier default (`0.80`) | Fraction of context window triggering history summarization. |
| `min_prunable_ratio` / `min_prunable_tokens` | `float` / `int` | `0.125` *(min 500)* | Minimum prunable token threshold. |
| `distillation_threshold_ratio` / `distillation_threshold_tokens` | `float` / `int` | `0.10` *(min 500)* | Threshold for distilling large tool outputs. |
| `distillation_excerpt_divisor` | `int` | `40` | Controls excerpt character length (`max(200, context_length // divisor)`). |
| `preserve_recent_ratio` / `preserve_recent_count` | `float` / `int` | `0.30` / `clamp(ctx//4000, 5, 40)` | Budget and count of recent turns preserved verbatim. |
| `reserved_response_ratio` / `reserved_response_cap` | `float` / `int` | `0.25` / `4096` | Tokens reserved for model replies. |
| `hard_limit_margin` | `float` `(0..1)` | `0.05` | Safety margin below `context_length - reserved_response_tokens`. |
| `system_prompt_ratio` / `system_prompt_cap` | `float` / `int` | `0.15` / `16000` | Max system prompt token budget (alias: `system_prompt_max_tokens`). |
| `supports_responses_api` | `bool` | `True` (official) / `False` (custom) | Set `False` for Groq models that only support Chat Completions. |
| `supports_vision` | `bool` | `False` | Set `True` for vision-capable Groq models. |

---

## Streaming vs. Non-Streaming

`GroqProvider` supports both streaming (`chat_stream()` / `agent.stream()`) and non-streaming (`chat()` / `agent.chat()`).

> **If streaming is unsupported on a specific model or proxy:** call `await provider.chat(...)` or `await agent.chat(...)` instead of `chat_stream()` / `agent.stream()`.

### Streaming (`chat_stream()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("groq", model="qwen/qwen3-32b")

    def on_token(delta: str):
        print(delta, end="", flush=True)

    msg = await provider.chat_stream(
        messages=[{"role": "user", "content": "Compare mutex vs rwlock in 4 lines."}],
        on_token=on_token,
        reasoning_effort="low",
    )
    print("\nUsage:", msg.usage)

asyncio.run(main())
```

### Non-Streaming (`chat()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("groq", model="llama-3.3-70b-versatile")
    msg = await provider.chat(
        messages=[{"role": "user", "content": "Give 3 fast SQLite indexing tips."}],
        temperature=0.2,
        max_tokens=300,
    )
    print(msg.content)
    print("Usage:", msg.usage)

asyncio.run(main())
```

---

## Capabilities

| `ProviderCapability` | Status | Notes |
|---|---|---|
| `CHAT` | Supported | Responses API (default on official Groq) or Chat Completions. |
| `STREAMING` | Supported | Threaded queue stream with `15s` heartbeats and `180s` idle timeout. |
| `TOOLS` | Supported | Auto-converts schemas for Responses API; extracts `role="system"` into top-level `instructions` (preventing Qwen `role="developer"` errors). |
| `VISION` | **Unsupported by default** *(Opt-in)* | Pass `supports_vision=True` when using a vision-capable Groq model. |
| `JSON_MODE` | Supported | Supported natively. |
| `EMBEDDINGS` | **Unsupported** | Not declared on `GroqProvider`; use a dedicated embedding client. |

---

## Usage Recipes

### 1. Forcing Chat Completions (Models Without Responses API Support)

```python
provider = create_provider(
    "groq",
    model="llama-3.3-70b-versatile",
    supports_responses_api=False,
)
```

### 2. Vision-Capable Groq Models

```python
vision_provider = create_provider(
    "groq",
    model="meta-llama/llama-4-scout-17b-16e-instruct",
    supports_vision=True,
)
```

### 3. Tight TPM Budget Configuration (Free / Dev Tier)

```python
provider = create_provider(
    "groq",
    model="llama-3.3-70b-versatile",
    model_config={
        "context_length": 16384,
        "model_tier": "small",
        "masking_ratio": 0.50,
        "compression_ratio": 0.70,
    },
)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ValueError: Groq API key is required` | `GROQ_API_KEY` not set and `api_key` omitted. | Export `GROQ_API_KEY` or pass `api_key="..."`. |
| `400` / `404` on `/responses` | Selected Groq model only supports `/chat/completions`. | Pass `supports_responses_api=False`. |
| `429 Rate limit reached` | Groq TPM/RPM quota hit. | Lower `context_length` in `model_config`, or wrap with `ResilientGateway` / `FallbackResolver` (`RetryPolicy` doubles delay on `RATE_LIMIT`). |
| Image rejected before request is sent | `VISION` is disabled by default on `GroqProvider`. | Pass `supports_vision=True` for multimodal Groq models. |
