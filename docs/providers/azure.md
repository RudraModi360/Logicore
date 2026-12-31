# Azure AI Provider (`AzureProvider` & `AzureGateway`)

`AzureProvider` is a unified provider for **Azure OpenAI** and **Azure AI Foundry** deployments. One provider class supports **four distinct wire backends**—`openai` (Azure OpenAI Chat Completions), `anthropic` (Claude on Azure AI Foundry), `responses` (Azure AI Foundry Responses API), and `inference` (Azure AI Model Inference / MaaS for Llama, Mistral, Phi, DeepSeek)—with automatic backend detection or explicit `model_type` selection.

---

## Installation

```bash
pip install "logicore[azure]"
# Also install anthropic when targeting Claude on Azure AI Foundry:
pip install "logicore[anthropic]"
```

---

## Configuration Reference

### Constructor Parameters (`AzureProvider.__init__` / `create_provider("azure", ...)`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `model` / `model_name` | `str` | **Required (no default)** | Azure deployment name or Foundry model ID. `create_provider("azure")` raises `ValueError` if omitted. |
| `api_key` | `str \| None` | `AZURE_API_KEY` or `AZURE_OPENAI_API_KEY` | Azure resource API key. Raises `ValueError` if missing. |
| `endpoint` / `base_url` | `str \| None` | `AZURE_ENDPOINT` or `AZURE_OPENAI_ENDPOINT` | Azure resource endpoint. Raises `ValueError` if missing. |
| `model_type` | `str \| None` | Auto-detected | One of `"openai"`, `"anthropic"`, `"responses"`, `"inference"`. |
| `api_version` | `str \| None` | Backend-dependent | `"2024-10-21"` (`openai`), `"2023-06-01"` (`anthropic`), or `"2024-05-01-preview"` (`inference`). |
| `timeout` | `float` | `120.0` | SDK request timeout in seconds. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & capability overrides (see [Configuration Parameters](#configuration-parameters)). |
| `supports_stream_options` | `bool \| None` | `None` *(auto by `api_version`)* | When `None`, `AzureGateway` sends `stream_options={"include_usage": True}` only if `api_version >= "2023-09-01"`. Pass `True`/`False` to override. |
| `supports_tool_choice` | `bool` | `True` | Sends `tool_choice="auto"` when `tools` are provided on OpenAI-compatible backends. |
| `max_tokens_param` | `str` | `"max_tokens"` | Parameter key for output token caps (auto-rewritten to `max_completion_tokens` on 400 if required). |

### Environment Variables

| Variable | Priority | Effect |
|---|---|---|
| `AZURE_API_KEY` | 1st | Primary Azure API key. |
| `AZURE_OPENAI_API_KEY` | 2nd | Fallback Azure API key. |
| `AZURE_ENDPOINT` | 1st | Primary Azure endpoint (if your `.env` uses `AZURE_API_ENDPOINT`, export `AZURE_ENDPOINT="$AZURE_API_ENDPOINT"` or pass `endpoint=` explicitly). |
| `AZURE_OPENAI_ENDPOINT` | 2nd | Fallback Azure endpoint. |

> **DeepSeek Responses API Normalization**: When calling DeepSeek deployments (e.g. `DeepSeek-V4.1-Flash-1017`) via the Azure AI Foundry Responses API, `OpenAIGateway` automatically normalizes `reasoning.effort="minimal"` (used by `TurnRecoveryController`) to `"low"`, since DeepSeek only accepts `'none'`, `'low'`, `'high'`, and `'max'`.

---

## Configuration Parameters

Pass these keys inside `model_config={...}` to tune `ModelProfile` (`logicore/runtime/model_profile.py`) and Azure wire flags. Because Azure deployment names are user-defined (e.g., `"my-prod-gpt4o"`), explicitly setting `context_length` and `model_tier` is strongly recommended so Logicore does not fall back to the 64k default.

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | `64000` *(fallback if deployment name is custom)* | Context window budget for the Context Engine (e.g. `128000` for GPT-4o, `200000` for Claude/o3). |
| `model_tier` | `str` | `"standard"` | Tier preset (`"small"`, `"standard"`, `"large"`). Sets default `masking_ratio` (`0.55`/`0.65`/`0.70`) and `compression_ratio` (`0.75`/`0.80`/`0.85`). |
| `masking_ratio` | `float` `(0..1)` | Tier default (`0.65`) | Fraction of context window triggering tool-output masking. |
| `compression_ratio` | `float` `(0..1)` | Tier default (`0.80`) | Fraction of context window triggering history summarization. |
| `min_prunable_ratio` / `min_prunable_tokens` | `float` / `int` | `0.125` *(min 500)* | Minimum prunable token threshold. |
| `distillation_threshold_ratio` / `distillation_threshold_tokens` | `float` / `int` | `0.10` *(min 500)* | Threshold for distilling large tool outputs. |
| `distillation_excerpt_divisor` | `int` | `40` | Controls excerpt character length (`max(200, context_length // divisor)`). |
| `preserve_recent_ratio` / `preserve_recent_count` | `float` / `int` | `0.30` / `clamp(ctx//4000, 5, 40)` | Budget and count of recent turns preserved verbatim. |
| `reserved_response_ratio` / `reserved_response_cap` | `float` / `int` | `0.25` / `4096` | Tokens reserved for model replies (`anthropic` defaults `max_tokens=4096` if omitted). |
| `hard_limit_margin` | `float` `(0..1)` | `0.05` | Safety margin below `context_length - reserved_response_tokens`. |
| `system_prompt_ratio` / `system_prompt_cap` | `float` / `int` | `0.15` / `16000` | Max system prompt token budget (alias: `system_prompt_max_tokens`). |
| `supports_stream_options` | `bool \| None` | `None` (by `api_version`) | Explicit override for `stream_options={"include_usage": True}`. |
| `supports_tool_choice` | `bool` | `True` | Explicit override for `tool_choice="auto"`. |
| `max_tokens_param` | `str` | `"max_tokens"` | Set `"max_completion_tokens"` for Azure o-series reasoning deployments. |

---

## Streaming vs. Non-Streaming

All 4 Azure backends (`openai`, `anthropic`, `responses`, `inference`) support both streaming (`chat_stream()` / `agent.stream()`) and non-streaming (`chat()` / `agent.chat()`).

> **If streaming is unsupported by a specific Azure deployment, APIM policy, or raw MaaS HTTP fallback (`_chat_inference_http`):** call `await provider.chat(...)` or `await agent.chat(...)` instead of `chat_stream()` / `agent.stream()`.

### Streaming (`chat_stream()`)

```python
import asyncio
import os
from logicore.providers import create_provider

async def main():
    provider = create_provider(
        "azure",
        model="claude-sonnet-4-5",
        api_key=os.environ["AZURE_API_KEY"],
        endpoint=os.environ["AZURE_ANTHROPIC_ENDPOINT"],
        model_type="anthropic",
        model_config={"context_length": 200000, "model_tier": "large"},
    )

    def on_token(delta: str):
        print(delta, end="", flush=True)

    msg = await provider.chat_stream(
        messages=[{"role": "user", "content": "Explain zero-trust networking in 3 bullets."}],
        on_token=on_token,
        max_tokens=512,
    )
    print("\nUsage:", msg.usage)

asyncio.run(main())
```

### Non-Streaming (`chat()`)

```python
import asyncio
import os
from logicore.providers import create_provider

async def main():
    provider = create_provider(
        "azure",
        model="my-gpt4o-deployment",
        api_key=os.environ["AZURE_API_KEY"],
        endpoint=os.environ["AZURE_ENDPOINT"],
        model_type="openai",
        model_config={"context_length": 128000, "model_tier": "standard"},
    )
    msg = await provider.chat(
        messages=[{"role": "user", "content": "Summarize Azure Managed Identity in 2 sentences."}],
        max_tokens=200,
    )
    print(msg.content)
    print("Usage:", msg.usage)

asyncio.run(main())
```

---

## Capabilities

| `ProviderCapability` | Status | Notes |
|---|---|---|
| `CHAT` | Supported | Supported across all 4 `model_type` backends (`openai`, `anthropic`, `responses`, `inference`). |
| `STREAMING` | Supported | Supported across all 4 backends (threaded queue stream + `15s` heartbeats + `180s` idle timeout). |
| `TOOLS` | Supported | Translates to OpenAI tools, Responses flat tools, or Anthropic `input_schema` / `tool_result` blocks. |
| `VISION` | Supported | Base64 image blocks for OpenAI/Anthropic; deferred tool images flushed cleanly. |
| `JSON_MODE` | Supported | Supported on JSON-capable deployments. |
| `EMBEDDINGS` | **Unsupported** | Not declared on `AzureProvider`; use a dedicated embedding client. |

---

## Usage Recipes

### Selecting Between All 4 Azure `model_type` Backends

```python
import os
from logicore.providers import create_provider

# 1. Azure OpenAI Chat Completions (openai.AzureOpenAI, api_version="2024-10-21")
aoai = create_provider(
    "azure",
    model="my-gpt4o-deployment",
    api_key=os.environ["AZURE_API_KEY"],
    endpoint=os.environ["AZURE_ENDPOINT"],
    model_type="openai",
)

# 2. Claude on Azure AI Foundry (anthropic.AnthropicFoundry, api_version="2023-06-01")
claude = create_provider(
    "azure",
    model="claude-sonnet-4-5",
    api_key=os.environ["AZURE_API_KEY"],
    endpoint=os.environ["AZURE_ANTHROPIC_ENDPOINT"],
    model_type="anthropic",
)

# 3. Azure AI Foundry Responses API (delegates to OpenAIGateway, top-level instructions)
responses = create_provider(
    "azure",
    model="o3-mini-deployment",
    api_key=os.environ["AZURE_API_KEY"],
    endpoint=os.environ["AZURE_RESPONSES_ENDPOINT"],
    model_type="responses",
)

# 4. Azure AI Inference / MaaS (Llama, Mistral, Phi, DeepSeek; api_version="2024-05-01-preview")
maas = create_provider(
    "azure",
    model="Meta-Llama-3.3-70B-Instruct",
    api_key=os.environ["AZURE_API_KEY"],
    endpoint=os.environ["AZURE_INFERENCE_ENDPOINT"],
    model_type="inference",
)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `ValueError: Azure requires an explicit model/deployment name` | `model` was omitted in `create_provider("azure")`. | Pass `model="<your-deployment-name>"`. |
| `404 DeploymentNotFound` | `model` is the base model name instead of your Azure deployment name. | Match the exact deployment name in Azure Portal / Foundry. |
| `400 Invalid value: ''` on Foundry Responses (e.g., DeepSeek) | Endpoint rejects `role="developer"` inside `input`. | Ensure `model_type="responses"` so `OpenAIGateway` sends system prompts via top-level `instructions`. |
| `400 Unrecognized request argument: stream_options` | Legacy Azure `api_version` (`< 2023-09-01`). | Pass `supports_stream_options=False` or upgrade `api_version="2024-10-21"`. |
| `ImportError: anthropic` on Claude Foundry | `anthropic` extra not installed. | Run `pip install "logicore[anthropic]"`. |
