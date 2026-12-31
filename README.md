<p align="center">
    <img src="./Poster_logicore.png" alt="Logicore v3 Hero Poster" width="480" />
</p>

<p align="center">
    <strong>Modular, multi-provider Python framework for AI agents</strong>
</p>

## Demo & Video Walkthroughs

<p align="center">
    <a href="./docs/assets/animations/logicore-v3-rag-showcase-4k.mp4">
        <img src="./docs/assets/animations/logicore-v3-hero.gif" alt="Watch the Logicore V3 Demo Video (4K MP4)" width="720" />
    </a>
    <br />
    <sub>▶ <a href="./docs/assets/animations/logicore-v3-rag-showcase-4k.mp4"><strong>Click to watch the full Logicore V3 Demo Video (4K MP4)</strong></a></sub>
</p>

- **Full Demo (4K MP4):** [Watch the Logicore V3 Demo Video](./docs/assets/animations/logicore-v3-rag-showcase-4k.mp4) — end-to-end showcase of Logicore V3 in action.
- **Context Engine & Pipeline Walkthrough (4K MP4):** New to Logicore or want to understand how the 3-plane context engine and compaction pipeline work? See the **[Context Engine & Persistent Memory Visual Walkthrough](./docs/context-and-memory/README.md#architecture--visual-walkthrough)** or open [logicore-context-engine-4k.mp4](./docs/assets/animations/logicore-context-engine-4k.mp4) directly.

## Why Logicore

Logicore lets you build an AI agent **once** and run it across multiple LLM providers and OpenAI-compatible endpoints without rewriting agent logic.

Every core subsystem is **opt-in and modular** — a bare `Agent()` performs zero disk writes, spawns zero background threads, and loads zero hidden tools until you attach what you need through fluent `configure_*()` calls and `.use()` plugins.

<p align="center">
    <img src="./docs/assets/logicore-architecture.gif" alt="Logicore V3 Modular Architecture" width="100%" />
</p>

## Quickstart

### 1. Install

```bash
pip install logicore
```

Need a specific provider or MCP client? See the install command inside that component's guide below.

### 2. Run Your First Agent

```python
import asyncio
from logicore import BasicAgent, tool

@tool("Check current weather for a city.")
def check_weather(city: str) -> dict:
    return {"success": True, "content": f"72°F and sunny in {city}"}

async def main():
    agent = (
        BasicAgent(
            name="WeatherBot",
            description="Answers weather questions using check_weather.",
            provider="ollama",
            model="qwen3:8b",
            tools=[check_weather],
        )
        .configure_permissions(allow_tools={"check_weather"})
    )
    print(await agent.chat("What's the weather in Seattle?"))

asyncio.run(main())
```

### 3. Compose Production Capabilities with `.configure_*()` and `.use()`

```python
from logicore import Agent
from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager
from logicore.memory import PersistentMemory, PersistentMemoryConfig

storage = StorageManager.from_backends(
    db=SqliteBackend("./sessions.db"),
    media=LocalMediaBackend("./media"),
)
memory = PersistentMemory(PersistentMemoryConfig(scope="hybrid"))

agent = (
    Agent(provider="gemini", model="gemini-2.5-flash")
    .configure_tools(tool_preset="smart")
    .configure_permissions(workspace_root="./workspace", allow_tools={"read_file", "search_text"})
    .configure_telemetry(telemetry=True)
    .use(storage)
    .use(memory)
)
```

## Component Documentation

| Component | Guide | Highlights |
|---|---|---|
| **Hub & Overview** | [docs/README.md](./docs/README.md) | Architecture overview, core design principles, full navigation map |
| **Getting Started** | [docs/getting-started.md](./docs/getting-started.md) | Install, quickstart, fluent API, approvals, streaming, environment variables |
| **Agents & Plugins** | [docs/agents/README.md](./docs/agents/README.md) | [Architecture](./docs/agents/architecture.md) + dedicated specs for [Core Agent](./docs/agents/core-agent.md), [BasicAgent](./docs/agents/basic-agent.md), [SmartAgent](./docs/agents/smart-agent.md), [CopilotAgent](./docs/agents/copilot-agent.md), [MCPAgent](./docs/agents/mcp-agent.md), [Retry & Recovery](./docs/agents/retry-and-recovery.md), and [Sessions & Plugins](./docs/agents/sessions-and-plugins.md) |
| **Providers & Gateways** | [docs/providers/README.md](./docs/providers/README.md) | Architecture + dedicated specs for [Ollama](./docs/providers/ollama.md), [OpenAI](./docs/providers/openai.md), [Gemini](./docs/providers/gemini.md), [Groq](./docs/providers/groq.md), [Azure](./docs/providers/azure.md), [Custom Endpoints](./docs/providers/custom-endpoints.md), and [Custom Providers](./docs/providers/custom-provider-guide.md) |
| **Storage (SQLite & Cloud)** | [docs/storage/README.md](./docs/storage/README.md) | [Architecture](./docs/storage/architecture.md) + dedicated specs for [SQLite](./docs/storage/sqlite-backend.md), [Media & Snapshots](./docs/storage/media-and-snapshots.md), [Execution Logs & Telemetry](./docs/storage/execution-logs-and-telemetry.md), and [Custom Cloud Backends](./docs/storage/custom-cloud-backends.md) |
| **Context & Persistent Memory** | [docs/context-and-memory/README.md](./docs/context-and-memory/README.md) | [Architecture](./docs/context-and-memory/architecture.md) + dedicated specs for [Context Engine](./docs/context-and-memory/context-engine.md), [Policy & Compaction](./docs/context-and-memory/policy-and-compaction.md), and [Persistent Memory v2](./docs/context-and-memory/persistent-memory-v2.md) |
| **Tools, Approvals & Parallelism** | [docs/tools/README.md](./docs/tools/README.md) | [Architecture](./docs/tools/architecture.md) + dedicated specs for [Built-In Tools & Presets](./docs/tools/builtin-tools-and-presets.md), [Custom Tools](./docs/tools/custom-tools.md), and [Permissions & Parallelism](./docs/tools/permissions-and-parallelism.md) |
| **Model Context Protocol (MCP)** | [docs/mcp/README.md](./docs/mcp/README.md) | [Architecture](./docs/mcp/architecture.md) + dedicated specs for [Client & Config](./docs/mcp/client-and-config.md) and [Deferred Tool Loading](./docs/mcp/deferred-tool-loading.md) |
| **Skills System** | [docs/skills/README.md](./docs/skills/README.md) | [Architecture](./docs/skills/architecture.md) + dedicated specs for [Built-In Skills](./docs/skills/builtin-skills.md) and [Authoring & Installing](./docs/skills/authoring-and-installing.md) |
| **Streaming, Hooks & Telemetry** | [docs/runtime/README.md](./docs/runtime/README.md) | [Streaming & SSE](./docs/runtime/streaming-and-sse.md), [Execution Hooks](./docs/runtime/hooks.md), and [Telemetry, Tasks, Planning & Cron](./docs/runtime/telemetry-tasks-cron.md) |
| **Base Classes & API Reference** | [docs/api-reference.md](./docs/api-reference.md) | Complete reference of ABCs, Protocols, data models, constructor signatures, and return payloads |

## Examples

| Example | Description |
|---|---|
| [Production Ops Triage](./examples/01_basics/real_world_ops_agent.py) | Custom typed tools, `RetryPolicy`, fluent `.configure_*()` API across all 4 providers |
| [Hybrid Local RAG](./examples/04_rag/local_rag_agent.py) | Zero-ML-dep BM25 + TF-IDF cosine RAG with section-aware chunking & citations |
| [Sandboxed NCERT RAG Challenge](./examples/04_rag/run_ncert_rag_agent_challenge.py) | Autonomous Azure `DeepSeek-V4.1-Flash-1017` build + 48/48 pytest + LLM-in-tool threaded eval |
| [External MCP Server](./examples/05_mcp/mcp_real_server_agent.py) | `MCPAgent` wired to real `@modelcontextprotocol/*` stdio servers |
| [Skills Agent](./examples/06_skills/skill_agent.py) | Multi-root 2-tier lazy `SKILL.md` discovery & execution |
| [Persistent Memory & Storage](./examples/08_advanced/memory_and_storage_agent.py) | Opt-in `PersistentMemory` v2 + `StorageManager` (`SqliteBackend` + `LocalMediaBackend`) |
| [4-Provider Benchmark](./examples/08_advanced/multi_provider_benchmark.py) | Live tool-calling comparison across Azure, Gemini, Groq & Ollama |
| [SSE Server](./examples/08_advanced/sse_server.py) | Streaming `StreamEvent` frames via `await agent.astream()` + `run_result.to_sse()` |
| [DeepEval Evaluation Suite](./test_cases/evals/test_logicore_evals.py) | 20 real-world scenarios across Easy, Intermediate & Complex tasks |

## Latest Release

- **Current Version**: `v1.0.3` (`logicore` on PyPI, Python 3.10+)
- **Install**: `pip install logicore` or `pip install "logicore[all]"`
- **Highlights**: Modular 7-arg `Agent` core, opt-in `.use()` plugins (`StorageManager`, `PersistentMemory` v2), 3-plane Context Engine, multi-provider `ResilientGateway` (Ollama, OpenAI, Gemini, Groq, Azure AI Foundry, OpenAI-compatible servers), MCP deferred tool loading, and multi-root `SKILL.md` skills.

## Contributions & Acknowledgments

Contributions are welcome! See [docs/contributing.md](./docs/contributing.md) for development setup, test commands, and PR guidelines.

### Contribution Log
- **`@RudraModi360` (Rudra Modi)** — Creator & Maintainer (V1 → V3 architecture, multi-provider gateway, 3-plane context engine, pluggable SQLite/cloud storage, Persistent Memory v2, MCP & skills runtime).

### Special Thanks
On behalf of **`@RudraModi360` (Rudra Modi)**, a sincere thank you to **OpenCode** and **AntiGravity** for their guidance in planning, architectural design, and writing code throughout the development of Logicore.

## License

Logicore is released under the **Apache License 2.0** (`Apache-2.0`). See [LICENSE](./LICENSE) for full terms.
