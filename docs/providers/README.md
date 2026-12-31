# Providers & Gateways

Logicore decouples provider configuration (`LLMProvider`), wire-protocol translation (`ProviderGateway`), and runtime resilience (`ResilientGateway`) so any agent (`Agent`, `BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent`) can switch between local runtimes, cloud APIs, and custom OpenAI-compatible servers without changing agent or tool code.

---

## Supported Providers

| Provider | Description | Documentation | Streaming |
|---|---|---|---|
| **Ollama** (`ollama`) | Local or remote Ollama servers via the native `ollama` SDK with `num_ctx` auto-detection, `keep_alive=-1`, vision auto-discovery, and native `think` mode. | [ollama.md](./ollama.md) | ✓ |
| **OpenAI** (`openai`) | Official OpenAI API (Responses API & Chat Completions) with reasoning-model parameter auto-rewrite and optional custom endpoint support. | [openai.md](./openai.md) | ✓ |
| **Google Gemini** (`gemini`) | Google `google-genai` SDK with native async streaming, implicit & explicit context caching, `thought_signature` replay, and schema sanitization. | [gemini.md](./gemini.md) | ✓ |
| **Groq** (`groq`) | Dual-client LPU inference (`groq.Groq` for Chat Completions + `openai.OpenAI` Responses client for prompt-caching telemetry). | [groq.md](./groq.md) | ✓ |
| **Azure AI** (`azure`) | Unified Azure OpenAI & Azure AI Foundry provider supporting 4 backends: `openai`, `anthropic` (Claude on Foundry), `responses`, and `inference` (MaaS). | [azure.md](./azure.md) | ✓ |
| **Custom OpenAI-Compatible** (`custom`, `vllm`, `llama-cpp`, `lm-studio`, `nvidia`, `nim`, `openai-compatible`) | Any OpenAI-compatible `/v1` server (vLLM, `llama-server`, LM Studio, NVIDIA NIM, LiteLLM, OpenRouter, corporate proxies) with safe capability defaults. | [custom-endpoints.md](./custom-endpoints.md) | ✓ |

---

## Architecture & Internals

Read **[Architecture & Internals](./architecture.md)** for the full end-to-end request pipeline (`Agent → LLMProvider → ResilientGateway → ProviderGateway → Provider SDK → NormalizedMessage`), streaming event lifecycle (`StreamEmitter`, 15s heartbeats, 180s idle timeout), automatic 400/422 parameter downgrades, `RetryPolicy` presets, `ModelAvailabilityService` health states, and multi-provider failover chains.

---

## Per-Provider Guides

- **[Ollama](./ollama.md)** — Library default (`OLLAMA_HOST`) vs. explicit `endpoint` vs. `/v1`, `num_ctx` 3-tier resolution, `pull_model()`, `think` mode.
- **[OpenAI](./openai.md)** — Official vs. custom endpoint defaults, Responses API vs. Chat Completions, `max_completion_tokens`, `reasoning_effort`.
- **[Google Gemini](./gemini.md)** — `google-genai` SDK, `create_cache()` / `set_cache()`, async streaming + sync fallback, `thought_signature`.
- **[Groq](./groq.md)** — Dual-client architecture, prompt caching via Responses API, custom endpoint fallback, `supports_vision` opt-in.
- **[Azure AI](./azure.md)** — `openai`, `anthropic` (Claude Foundry), `responses`, and `inference` (MaaS) backends, `api_version` gating.
- **[Custom OpenAI-Compatible Endpoints](./custom-endpoints.md)** — `CustomProvider` and built-in aliases (`vllm`, `llama-cpp`, `lm-studio`, `nvidia`/`nim`, `openai-compatible`).

---

## Capabilities & Configuration Summary

### 1. Factory Entry Point (`create_provider`)

```python
from logicore.providers import create_provider

provider = create_provider(
    provider_name="ollama",   # Case-insensitive; accepts built-ins, aliases, or registered names
    model="qwen3:8b",         # Required for azure, custom/aliases, and openai with custom endpoint
    api_key=None,             # Falls back to provider-specific env var
    endpoint=None,            # Alias: base_url (endpoint takes precedence)
    model_config={"context_length": 32768, "model_tier": "standard"},
)
```

### 2. `ProviderCapability` Flags

Every `LLMProvider` exposes `provider.supports(cap)` and `provider.get_capabilities()` over `ProviderCapability`:

| Capability | Meaning |
|---|---|
| `CHAT` | Standard non-streaming completion (`provider.chat(...)`). |
| `STREAMING` | Incremental token/event streaming (`provider.chat_stream(...)`). |
| `TOOLS` | Function / tool calling and structured `tool_calls` output. |
| `VISION` | Multimodal image input (auto-detected on Ollama; opt-in on Groq & Custom). |
| `JSON_MODE` | Structured JSON output support. |
| `EMBEDDINGS` | Embedding generation (not declared on built-in chat providers). |

### 3. Shared Capability & `model_config` Keys

All providers accept a `model_config` dict (resolved by `ModelProfile.resolve()` in `logicore/runtime/model_profile.py`) plus shared wire capability flags (`OPENAI_CAPABILITY_KEYS`, stripped before SDK client init):

- **ModelProfile keys**: `context_length` (legacy alias `context_window`), `model_tier` (`"small"` / `"standard"` / `"large"`), `masking_ratio`, `compression_ratio`, `min_prunable_ratio`, `distillation_threshold_ratio`, `preserve_recent_ratio`, `preserve_recent_count`, `reserved_response_ratio`, `reserved_response_cap`, `hard_limit_margin`, `system_prompt_ratio`, `system_prompt_cap` (alias `system_prompt_max_tokens`), `min_prunable_tokens`, `distillation_threshold_tokens`, `distillation_excerpt_divisor`.
- **Wire capability keys**: `supports_stream_options`, `supports_tool_choice`, `supports_responses_api`, `supports_keep_alive`, `supports_vision`, `max_tokens_param`.

---

## Creating Your Own Provider

Need to integrate a proprietary SDK or non-OpenAI wire protocol (e.g., AWS Bedrock, Cohere, internal gRPC)? See **[Building & Registering a Custom Provider](./custom-provider-guide.md)** for subclassing `LLMProvider` and `ProviderGateway`, registering via `register_provider()`, and wiring into `ResilientGateway`.
