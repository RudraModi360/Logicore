# Providers & Gateways (Moved)

The Providers & Gateways documentation has moved to [`docs/providers/`](../providers/README.md), organized into an overview landing page, full architecture deep dive, and individual specification guides:

- **[Providers Overview & Capability Matrix](../providers/README.md)**
- **[Architecture & Resilience Internals](../providers/architecture.md)** (`Agent → LLMProvider → ResilientGateway → ProviderGateway → SDK`)
- **[Ollama](../providers/ollama.md)** (`OllamaProvider` & `OllamaGateway`)
- **[OpenAI](../providers/openai.md)** (`OpenAIProvider` & `OpenAIGateway`)
- **[Google Gemini](../providers/gemini.md)** (`GeminiProvider` & `GeminiGateway`)
- **[Groq](../providers/groq.md)** (`GroqProvider` & `OpenAIGateway`)
- **[Azure AI](../providers/azure.md)** (`AzureProvider` & `AzureGateway`)
- **[Custom OpenAI-Compatible Endpoints](../providers/custom-endpoints.md)** (`CustomProvider`, `vllm`, `llama-cpp`, `lm-studio`, `nvidia`/`nim`)
- **[Building a Custom Provider](../providers/custom-provider-guide.md)** (subclassing `LLMProvider` & `ProviderGateway`, `register_provider()`)
