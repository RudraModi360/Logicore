# Ollama Provider (`OllamaProvider` & `OllamaGateway`)

`OllamaProvider` connects Logicore to local or remote Ollama servers using the official `ollama` Python SDK (`ollama.Client`). It supports streaming, tool calling with schema simplification, JSON mode, automatic vision detection via `client.show()`, 3-tier `num_ctx` resolution (`config` → `ollama.ps()` → `ModelProfile`), KV-cache residency (`keep_alive=-1`), and native `think` reasoning streams.

---

## Installation

```bash
pip install "logicore[ollama]"
# or directly:
pip install ollama
```

---

## Configuration Reference

### Constructor Parameters (`OllamaProvider.__init__` / `create_provider("ollama", ...)`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` / `model_name` | `str` | `"gpt-oss:20b-cloud"` | Ollama model tag (e.g., `"qwen3:8b"`, `"llama3.2-vision:11b"`, `"deepseek-r1:14b"`). |
| `endpoint` / `base_url` | `str \| None` | `None` | Explicit Ollama host URL. Mapped to `ollama.Client(host=endpoint)`. Omit to use the `ollama` SDK default (`OLLAMA_HOST` or local port `11434`). |
| `api_key` | `str \| None` | `None` | Ignored by local Ollama unless forwarded via custom `headers` in `**kwargs` for an authenticated proxy. |
| `timeout` | `float` | `180.0` | HTTP read timeout in seconds forwarded to `ollama.Client(timeout=...)`. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & capability overrides (see [Configuration Parameters](#configuration-parameters)). |
| `supports_vision` | `bool \| None` | `None` | `None` triggers auto-discovery via `client.show(model_name)` (`"vision"` in capabilities). Pass `True`/`False` to override. |
| `supports_keep_alive` | `bool` | `True` | When `True`, sends `keep_alive=-1` so the model stays resident in VRAM/RAM (preserving KV cache). Set `False` for older Ollama servers that reject `keep_alive`. |
| `**kwargs` | `Any` | — | Additional kwargs (e.g., `headers={"Authorization": "..."}`) forwarded to `ollama.Client(**kwargs)` after stripping `OPENAI_CAPABILITY_KEYS`. |

### Environment Variables

| Variable | Effect |
|---|---|
| `OLLAMA_HOST` | Read automatically by `ollama.Client()` when `endpoint` is omitted. |
| `LOGICORE_OLLAMA_URL` | Optional app-level default URL if configured by your runtime/CLI. |

---

## Configuration Parameters

Pass these keys inside `model_config={...}` to control `ModelProfile` context budgeting (`logicore/runtime/model_profile.py`) and Ollama-specific behavior.

### Context Window (`num_ctx`) 3-Tier Resolution
`OllamaProvider.get_context_window()` resolves `num_ctx` in strict priority order and records the winner in `provider.context_window_source`:
1. **`model_config["context_length"]`** (`"config"`) — explicit VRAM-safe window (highest priority).
2. **`client.ps()`** (`"ollama_ps"`) — active `context_length` of the currently loaded model on the Ollama server.
3. **`ModelProfile` fallback** (`"profile"`) — registry, name heuristic (`small` = `32768`, `large` = `200000`), or `64000` default.

### `model_config` Keys (`ModelProfile` + Wire Flags)

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | `64000` *(or `ollama.ps()` / registry)* | Context window sent as `options["num_ctx"]` and used by the Context Engine. |
| `model_tier` | `str` | `"standard"` | Tier preset (`"small"`/`"tiny"`, `"standard"`/`"medium"`, `"large"`/`"xl"`). Sets default `masking_ratio` (`0.55`/`0.65`/`0.70`) and `compression_ratio` (`0.75`/`0.80`/`0.85`). |
| `masking_ratio` | `float` `(0..1)` | Tier default (`0.65`) | Fraction of context window triggering tool-output masking. |
| `compression_ratio` | `float` `(0..1)` | Tier default (`0.80`) | Fraction of context window triggering history summarization. |
| `min_prunable_ratio` / `min_prunable_tokens` | `float` / `int` | `0.125` *(min 500)* | Minimum token volume required before pruning fires. |
| `distillation_threshold_ratio` / `distillation_threshold_tokens` | `float` / `int` | `0.10` *(min 500)* | Threshold for distilling large tool outputs. |
| `distillation_excerpt_divisor` | `int` | `40` | Controls excerpt character length (`max(200, context_length // divisor)`). |
| `preserve_recent_ratio` / `preserve_recent_count` | `float` / `int` | `0.30` / `clamp(ctx//4000, 5, 40)` | Budget and minimum count of recent turns preserved verbatim. |
| `reserved_response_ratio` / `reserved_response_cap` | `float` / `int` | `0.25` / `4096` | Tokens reserved for model output generation. |
| `hard_limit_margin` | `float` `(0..1)` | `0.05` | Safety margin below `context_length - reserved_response_tokens`. |
| `system_prompt_ratio` / `system_prompt_cap` | `float` / `int` | `0.15` / `16000` | Maximum token budget allocated to the system prompt (alias: `system_prompt_max_tokens`). |
| `supports_keep_alive` | `bool` | `True` | Sends `keep_alive=-1` to retain KV cache in memory. |
| `supports_vision` | `bool \| None` | `None` (auto) | Overrides `client.show()` vision detection. |

---

## Streaming vs. Non-Streaming

`OllamaProvider` supports both streaming (`chat_stream()` / `agent.stream()`) and non-streaming (`chat()` / `agent.chat()`).

> **If streaming is unsupported by a proxy/model or you want a single buffered response:** call `await provider.chat(...)` directly (or `await agent.chat(...)` on an `Agent`). Do not use `chat_stream()` when an upstream reverse proxy buffers or strips chunked responses.

### Streaming (`chat_stream()`)

Runs `client.chat(..., stream=True)` in a daemon worker thread via `_queue_stream` (emits `heartbeat` every `15s`, raises `StreamIdleTimeout` after `180s` silence):

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("ollama", model="qwen3:8b")

    def on_token(delta: str):
        print(delta, end="", flush=True)

    def on_event(event_type: str, data: dict):
        if event_type == "reasoning":
            pass  # Thinking tokens arrive here separately from final answer

    msg = await provider.chat_stream(
        messages=[{"role": "user", "content": "Explain SQLite WAL mode in 3 bullets."}],
        on_token=on_token,
        on_event=on_event,
        reasoning_effort="medium",
    )
    print("\nUsage:", msg.usage)

asyncio.run(main())
```

### Non-Streaming (`chat()`)

```python
import asyncio
from logicore.providers import create_provider

async def main():
    provider = create_provider("ollama", model="qwen3:8b")
    msg = await provider.chat(
        messages=[{"role": "user", "content": "Explain epoll vs kqueue in 2 sentences."}],
        temperature=0.2,
        max_tokens=256,
    )
    print("Answer:", msg.content)
    if msg.reasoning:
        print("Thinking:", msg.reasoning)
    print("Usage:", msg.usage)

asyncio.run(main())
```

---

## Capabilities

| `ProviderCapability` | Status | Notes |
|---|---|---|
| `CHAT` | Supported | Native `ollama.Client.chat(..., stream=False)`. Retries empty responses up to 5 times (`0.5s` backoff). |
| `STREAMING` | Supported | Native `ollama.Client.chat(..., stream=True)` with `15s` heartbeats and `180s` idle timeout. |
| `TOOLS` | Supported | Schemas auto-simplified via `simplify_tool_schema()`; text-fallback extraction recovers fenced JSON tool calls. |
| `VISION` | Conditional (Auto-detected) | Auto-detected via `client.show(model_name)`. **Unsupported** on text-only models unless overridden with `supports_vision=True`. |
| `JSON_MODE` | Supported | Supported natively. |
| `EMBEDDINGS` | **Unsupported** | Not declared on `OllamaProvider`; use a dedicated embedding client. |

---

## Usage Recipes

### 1. Native `ollama` Library Default vs. Explicit Remote Endpoint vs. OpenAI `/v1`

```python
import os
from logicore.providers import create_provider

# Mode A: Native ollama library default (uses OLLAMA_HOST or local port 11434)
local_prov = create_provider("ollama", model="qwen3:8b")

# Mode B: Explicit remote Ollama host (GPU box / Docker container)
remote_prov = create_provider(
    "ollama",
    model="qwen3:32b",
    endpoint=os.environ["OLLAMA_HOST"],
    model_config={"context_length": 32768, "model_tier": "standard"},
)

# Mode C: OpenAI-compatible /v1 endpoint (only if behind an OpenAI-only proxy;
# loses ollama.ps(), pull_model(), and native think control)
v1_prov = create_provider(
    "custom",
    model="qwen3:8b",
    endpoint=os.environ["OLLAMA_V1_ENDPOINT"],
)
```

### 2. Auto-Pulling Missing Models (`pull_model()`)

```python
provider = create_provider("ollama", model="qwen3:8b")
if provider.pull_model():
    print("Model ready locally.")
```

### 3. Controlling Reasoning (`think` & `treat_thinking_as_content`)

- Pass `reasoning_effort="low" | "medium" | "high"` to enable `think=True`, or `"off"` / `"none"` for `think=False` (also synced from `agent.configure_reasoning()`).
- If a model places its entire answer inside thinking tokens, set `treat_thinking_as_content=True` on `OllamaGateway` to promote thinking text into `content`.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ConnectionError` / connection refused | Ollama daemon is stopped or listening on another host/port. | Start `ollama serve` or pass `endpoint=os.environ["OLLAMA_HOST"]`. |
| Model forgets earlier context in long chats | Server defaulted `num_ctx` to 2048/4096. | Set `model_config={"context_length": 32768}` (within your VRAM budget). |
| Model reloads from disk every turn | KV cache evicted between turns. | Keep `supports_keep_alive=True` (default) so `keep_alive=-1` is sent. |
| Older Ollama server rejects `keep_alive` | Server predates `keep_alive` parameter. | Pass `supports_keep_alive=False`. |
| Vision images rejected on a VLM | Custom GGUF omitted `"vision"` in `client.show()`. | Pass `supports_vision=True`. |
| `StreamIdleTimeout` after 180s | Prompt eval on a huge context exceeded 180s before the first token. | Lower `context_length`, use a smaller quantization, or verify GPU offload in `ollama ps`. |
