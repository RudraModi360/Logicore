# Google Gemini Provider (`GeminiProvider` & `GeminiGateway`)

`GeminiProvider` connects Logicore to Google's `google-genai` SDK. It features native async token-by-token streaming (with automatic sync worker fallback), implicit and explicit server-side context caching, Gemini 2.5 / 3 thinking blocks with cryptographic `thought_signature` preservation across tool turns, and automatic JSON Schema sanitization for tool declarations.

---

## Installation

```bash
pip install "logicore[gemini]"
# or directly:
pip install google-genai
```

---

## Configuration Reference

### Constructor Parameters (`GeminiProvider.__init__` / `create_provider("gemini", ...)`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` / `model_name` | `str` | `"gemini-pro"` | Gemini model ID (e.g., `"gemini-2.5-flash"`, `"gemini-2.5-pro"`, `"gemini-2.0-flash"`). |
| `api_key` | `str \| None` | `GEMINI_API_KEY` or `GOOGLE_API_KEY` | Google AI Studio / Gemini API key. Raises `ValueError` if missing. |
| `endpoint` / `base_url` | `str \| None` | `None` | Optional custom endpoint passed via `types.HttpOptions(base_url=endpoint, timeout=180_000)`. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & capability overrides (see [Configuration Parameters](#configuration-parameters)). |

> **Client Timeout & Tool-Call Wire Contract**: `GeminiProvider` initializes `google.genai.Client` with `types.HttpOptions(timeout=180_000)` (180 seconds in milliseconds). `GeminiGateway` automatically converts OpenAI-style `role="tool"` messages into `role="user"` `function_response` parts (merging consecutive parallel tool responses into a single turn) so Gemini 2.5 / 3.x models never reject tool replays with HTTP 400.

> **Recommended Models (Live-Verified)**: `gemini-3.5-flash-lite` (fast, high-quota default for tool chaining & RAG), `gemini-3.1-flash-lite`, and `gemini-2.5-flash`. Avoid retired `gemini-2.0-flash`.

### Environment Variables

| Variable | Priority | Effect |
|---|---|---|
| `GEMINI_API_KEY` | 1st | Primary API key env var. |
| `GOOGLE_API_KEY` | 2nd | Fallback API key env var. |

---

## Configuration Parameters

Pass these keys inside `model_config={...}` to tune `ModelProfile` (`logicore/runtime/model_profile.py`). Built-in registry entries include `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-1.5-flash`, and `gemini-1.5-pro` (all `1,000,000` context, `"large"` tier).

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | `1000000` *(registry)* or `64000` | Context window budget for the Context Engine (set lower, e.g. `128000`, to cap token cost). |
| `model_tier` | `str` | `"large"` *(for 1.5/2.5)* / `"standard"` | Tier preset (`"small"`, `"standard"`, `"large"`). Sets default `masking_ratio` (`0.55`/`0.65`/`0.70`) and `compression_ratio` (`0.75`/`0.80`/`0.85`). |
| `masking_ratio` | `float` `(0..1)` | Tier default (`0.70` for large) | Fraction of context window triggering tool-output masking. |
| `compression_ratio` | `float` `(0..1)` | Tier default (`0.85` for large) | Fraction of context window triggering history summarization. |
| `min_prunable_ratio` / `min_prunable_tokens` | `float` / `int` | `0.125` *(min 500)* | Minimum prunable token threshold. |
| `distillation_threshold_ratio` / `distillation_threshold_tokens` | `float` / `int` | `0.10` *(min 500)* | Threshold for distilling large tool outputs. |
| `distillation_excerpt_divisor` | `int` | `40` | Controls excerpt character length (`max(200, context_length // divisor)`). |
| `preserve_recent_ratio` / `preserve_recent_count` | `float` / `int` | `0.30` / `clamp(ctx//4000, 5, 40)` | Budget and count of recent turns preserved verbatim. |
| `reserved_response_ratio` / `reserved_response_cap` | `float` / `int` | `0.25` / `4096` | Tokens reserved for model replies. |
| `hard_limit_margin` | `float` `(0..1)` | `0.05` | Safety margin below `context_length - reserved_response_tokens`. |
| `system_prompt_ratio` / `system_prompt_cap` | `float` / `int` | `0.15` / `16000` | Max system prompt token budget (alias: `system_prompt_max_tokens`). |
| `supports_vision` | `bool` | `True` | Declares multimodal image support. |

---

## Streaming vs. Non-Streaming

`GeminiProvider` supports both native async streaming (`client.aio.models.generate_content_stream`, with automatic daemon-thread sync fallback) and non-streaming (`chat()` / `agent.chat()`).

> **If streaming is unsupported by a custom proxy or you need a single buffered response:** use `await provider.chat(...)` or `await agent.chat(...)` instead of `chat_stream()` / `agent.stream()`.

### Streaming (`chat_stream()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("gemini", model="gemini-2.5-flash")

    def on_token(delta: str):
        print(delta, end="", flush=True)

    def on_event(event_type: str, data: dict):
        if event_type == "reasoning":
            pass  # Gemini thinking blocks (part.thought == True) stream here

    msg = await provider.chat_stream(
        messages=[{"role": "user", "content": "Explain Raft leader election step by step."}],
        on_token=on_token,
        on_event=on_event,
    )
    print("\nUsage:", msg.usage)

asyncio.run(main())
```

### Non-Streaming (`chat()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("gemini", model="gemini-2.5-flash")
    msg = await provider.chat(
        messages=[
            {"role": "system", "content": "Answer concisely."},
            {"role": "user", "content": "Compare B-tree vs LSM-tree tradeoffs."},
        ],
        temperature=0.2,
        max_tokens=512,
        stop=["END"],
    )
    print(msg.content)
    print("Usage:", msg.usage)

asyncio.run(main())
```

---

## Capabilities

| `ProviderCapability` | Status | Notes |
|---|---|---|
| `CHAT` | Supported | Maps `stop` → `stop_sequences`, `max_tokens` → `max_output_tokens`, and captures `thoughts_token_count` + `cached_content_token_count`. |
| `STREAMING` | Supported | Native `aio` stream with `15s` heartbeats, `180s` idle timeout, and automatic sync-thread fallback. |
| `TOOLS` | Supported | Sanitizes `anyOf`/`oneOf`/`allOf`/nullable types & strips `additionalProperties`; preserves `thought_signature` (or injects `DUMMY_THOUGHT_SIGNATURE` when migrating history from another provider). |
| `VISION` | Supported | Encodes image bytes into `types.Part.from_bytes`; flushes tool-returned images into the next user turn. |
| `JSON_MODE` | Supported | Supported natively. |
| `EMBEDDINGS` | **Unsupported** | Not declared on `GeminiProvider`; use a dedicated embedding client. |

---

## Usage Recipes

### 1. Explicit Context Caching (`create_cache` / `set_cache`)

Gemini 2.5+ performs implicit prefix caching automatically (`cached_tokens` appears in `msg.usage["prompt_tokens_details"]`). For large static corpora reused across many turns, use `GeminiGateway`'s explicit cache API:

```python
from logicore.providers import create_provider
from logicore.gateway import get_gateway_for_provider

provider = create_provider("gemini", model="gemini-2.5-flash")
gateway = get_gateway_for_provider(provider)

cache_name = gateway.create_cache(
    contents=[{"role": "user", "parts": [{"text": large_reference_doc}]}],
    system_instruction="Answer strictly from the reference document.",
    display_name="docs-cache",
    ttl_seconds=3600,
)
gateway.set_cache(cache_name)

# Inspect or clean up later
print(gateway.list_caches())
gateway.clear_cache()
gateway.delete_cache(cache_name)
```

### 2. Capping Cost on 1M-Context Models

```python
provider = create_provider(
    "gemini",
    model="gemini-2.5-flash",
    model_config={"context_length": 128000, "compression_ratio": 0.75},
)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ValueError: Gemini API key not found` | Neither `api_key`, `GEMINI_API_KEY`, nor `GOOGLE_API_KEY` is set. | Export `GEMINI_API_KEY` or pass `api_key="..."`. |
| `ValueError: Gemini returned an empty response` | Safety block or `max_tokens` exhausted entirely by hidden thinking tokens. | Increase `max_tokens` (Gemini counts `thoughts_token_count` inside `max_output_tokens`). |
| `ValueError: Gemini model '...' does not support this image/data type` | Unsupported MIME type or text-only model received an image. | Use a multimodal model (`gemini-2.5-flash`) with `image/png`, `image/jpeg`, or `image/webp`. |
| Explicit `create_cache()` rejected | Cached content below Gemini's minimum token threshold. | Use explicit caches only for large static prefixes; rely on implicit caching for smaller prompts. |
