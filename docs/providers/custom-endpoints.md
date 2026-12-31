# Custom OpenAI-Compatible Endpoints (`CustomProvider`)

`CustomProvider` connects Logicore to **any OpenAI-compatible `/v1` server**—including **vLLM**, **`llama.cpp` (`llama-server`)**, **LM Studio**, **NVIDIA NIM**, **LiteLLM**, **OpenRouter**, **Together**, **Fireworks**, **DeepInfra**, or internal enterprise proxies—using `openai.OpenAI` + `OpenAIGateway`.

Because third-party servers vary in which optional OpenAI parameters they accept, `CustomProvider` defaults all optional wire flags (`supports_stream_options`, `supports_tool_choice`, `supports_responses_api`) to **`False`** and pairs with `_create_with_param_retry()` for automatic HTTP 400/422 recovery.

---

## Installation

```bash
pip install openai
# (included in logicore[all], logicore[groq], and logicore[azure])
```

---

## Configuration Reference

### Built-In Factory Aliases (`create_provider`)

| Factory Alias(es) | Default Endpoint (when `endpoint` omitted) | Target Server |
|---|---|---|
| `custom`, `openai-compatible`, `openai_compatible`, `openai-compat`, `compatible` | `CUSTOM_PROVIDER_ENDPOINT` / `CUSTOM_MODEL_ENDPOINT` | Any OpenAI-compatible server or proxy |
| `vllm` | Localhost port `8000`, path `/v1` | vLLM OpenAI API server |
| `llama-cpp`, `llamacpp`, `llama.cpp` | Localhost port `8080`, path `/v1` | `llama-server` from `llama.cpp` |
| `lm-studio`, `lm_studio` | Localhost port `1234`, path `/v1` | LM Studio local server |
| `nvidia`, `nim`, `nvidia-nim` | NVIDIA Integrate API `/v1` | NVIDIA NIM cloud or self-hosted NIM |

### Constructor Parameters (`CustomProvider.__init__` / `create_provider(...)`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` / `model_name` | `str` | `CUSTOM_PROVIDER_MODEL` or `CUSTOM_MODEL_NAME` | Required model identifier served by the endpoint. |
| `endpoint` / `base_url` | `str` | Alias default or `CUSTOM_PROVIDER_ENDPOINT` / `CUSTOM_MODEL_ENDPOINT` | Base `/v1` endpoint URL. Normalized via `normalize_openai_base_url()` (strips trailing `/`, `/chat/completions`, `/responses`). |
| `api_key` | `str` | `CUSTOM_PROVIDER_API_KEY` or `"not-needed"` | Bearer token. Defaults to `"not-needed"` so unauthenticated local servers work immediately. |
| `timeout` | `float` | `120.0` | SDK request timeout in seconds. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & capability overrides (see [Configuration Parameters](#configuration-parameters)). |
| `supports_stream_options` | `bool` | `False` | Set `True` if your server (e.g., vLLM, LiteLLM, OpenRouter) accepts `stream_options={"include_usage": True}`. |
| `supports_tool_choice` | `bool` | `False` | Set `True` if your server supports `tool_choice="auto"`. |
| `supports_responses_api` | `bool` | `False` | Set `True` only if the server implements `/v1/responses`. |
| `supports_vision` | `bool \| None` | `None` (`False`) | Set `True` for multimodal VLMs (e.g., Qwen2.5-VL on vLLM or `llama-server --mmproj`). |
| `max_tokens_param` | `str` | `"max_tokens"` | Parameter key for output token limits. |

### Environment Variables

| Variable | Effect |
|---|---|
| `CUSTOM_PROVIDER_MODEL` / `CUSTOM_MODEL_NAME` | Default model ID when `model` is omitted. |
| `CUSTOM_PROVIDER_ENDPOINT` / `CUSTOM_MODEL_ENDPOINT` | Default base URL when `endpoint` is omitted. |
| `CUSTOM_PROVIDER_API_KEY` | Default bearer token (falls back to `"not-needed"`). |
| `CUSTOM_PROVIDER_CTX_WINDOW` | Optional integer context window override. |

---

## Configuration Parameters

Because self-hosted models use arbitrary identifiers, explicitly passing `context_length` and `model_tier` in `model_config` ensures `ModelProfile` (`logicore/runtime/model_profile.py`) and `CustomProvider.get_context_window()` match your server's configured `--max-model-len` / `-c` value.

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | `CUSTOM_PROVIDER_CTX_WINDOW` or `64000` | Server context length for the Context Engine. |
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
| `supports_stream_options` | `bool` | `False` | Enable `stream_options={"include_usage": True}`. |
| `supports_tool_choice` | `bool` | `False` | Enable `tool_choice="auto"`. |
| `supports_responses_api` | `bool` | `False` | Enable `/v1/responses` routing. |
| `supports_vision` | `bool` | `False` | Enable multimodal image input. |

---

## Streaming vs. Non-Streaming

`CustomProvider` supports both streaming (`chat_stream()` / `agent.stream()`) and non-streaming (`chat()` / `agent.chat()`).

> **If your custom endpoint does not support SSE streaming (or a corporate proxy buffers responses):** call `await provider.chat(...)` or `await agent.chat(...)` instead of `chat_stream()` / `agent.stream()`.

### Streaming (`chat_stream()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider(
        "vllm",
        model="Qwen/Qwen2.5-32B-Instruct",
        supports_stream_options=True,
        supports_tool_choice=True,
        model_config={"context_length": 32768, "model_tier": "standard"},
    )
    msg = await provider.chat_stream(
        messages=[{"role": "user", "content": "Explain paged attention in 3 bullets."}],
        on_token=lambda d: print(d, end="", flush=True),
    )
    print("\nUsage:", msg.usage)

asyncio.run(main())
```

### Non-Streaming (`chat()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider(
        "llama-cpp",
        model="local-model",
        model_config={"context_length": 16384, "model_tier": "small"},
    )
    msg = await provider.chat(
        messages=[{"role": "user", "content": "Write a 1-line bash command to find large files."}],
    )
    print(msg.content)

asyncio.run(main())
```

---

## Capabilities

| `ProviderCapability` | Status | Notes |
|---|---|---|
| `CHAT` | Supported | Chat Completions by default; Responses API if `supports_responses_api=True`. |
| `STREAMING` | Supported | Threaded queue stream with `15s` heartbeats and `180s` idle timeout. |
| `TOOLS` | Supported | Native `tool_calls` plus `extract_tool_calls_from_text()` fallback for fenced JSON. |
| `VISION` | **Unsupported by default** *(Opt-in)* | Pass `supports_vision=True` for multimodal VLMs; tool-returned images flushed via `_flush_deferred_tool_images()`. |
| `JSON_MODE` | Supported | Dependent on backend server support. |
| `EMBEDDINGS` | **Unsupported** | Not declared on `CustomProvider`; use a dedicated embedding client. |

---

## Usage Recipes

### 1. LM Studio (Local Port `1234` `/v1`)

```python
provider = create_provider("lm-studio", model="qwen2.5-coder-14b-instruct")
```

### 2. NVIDIA NIM

```python
import os
from logicore.providers import create_provider

provider = create_provider(
    "nvidia",
    model="meta/llama-3.3-70b-instruct",
    api_key=os.environ["NVIDIA_API_KEY"],
    model_config={"context_length": 128000, "model_tier": "standard"},
)
```

### 3. Generic Proxy (LiteLLM / OpenRouter / Internal Gateway)

```python
import os
from logicore.providers import create_provider

provider = create_provider(
    "openai-compatible",
    model="deepseek/deepseek-chat",
    endpoint=os.environ["CUSTOM_PROVIDER_ENDPOINT"],
    api_key=os.environ["CUSTOM_PROVIDER_API_KEY"],
    supports_stream_options=True,
    supports_tool_choice=True,
    model_config={"context_length": 64000, "model_tier": "standard"},
)
```

### 4. Ollama via `/v1` (`_is_ollama` detection)

If `endpoint` contains `"11434"` or `"ollama"`, `CustomProvider` flags `self._is_ollama = True`. However, prefer [`create_provider("ollama", ...)`](./ollama.md) for native `ollama.ps()` context discovery, `keep_alive=-1`, `pull_model()`, and `think` mode.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `400` / `422` on `tool_choice` or `stream_options` | Backend rejects optional OpenAI fields. | Leave `supports_tool_choice=False` and `supports_stream_options=False`; `_create_with_param_retry()` also strips rejected fields automatically. |
| Tool calls appear as raw JSON text instead of `msg.tool_calls` | Server launched without tool parsing (`--enable-auto-tool-choice` on vLLM or `--jinja` on `llama-server`). | Enable native tool parsing on the server; `extract_tool_calls_from_text()` recovers fenced JSON as a fallback. |
| `ValueError: Model does not support image/media input` | Server lacks `--mmproj` or model is text-only. | Launch with multimodal projector / VLM model and pass `supports_vision=True`. |
| `Connection refused` | Server stopped or listening on a different port. | Verify port (`8000` vLLM, `8080` llama.cpp, `1234` LM Studio) or pass `endpoint=os.environ["CUSTOM_PROVIDER_ENDPOINT"]`. |
| Context truncation on long conversations | `CustomProvider` defaulted to `64000` or server context is smaller. | Match `model_config={"context_length": ...}` (or `CUSTOM_PROVIDER_CTX_WINDOW`) to your server's exact context length. |
