# Logicore Developer Documentation

**Logicore** is a modular, OS-agnostic Python AI agent runtime engineered for reliability across cloud APIs, free-tier rate-limited endpoints, and local models alike.

Every subsystem follows two core principles:
1. **Minimal core, explicit opt-in** — `Agent` takes 7 core arguments (`provider`, `model`, `api_key`, `endpoint`, `system_prompt`, `max_iterations`, `model_config`) and triggers zero disk writes, zero background threads, and zero hidden tools until you attach them via fluent `configure_*()` methods or `.use(plugin)`.
2. **Thin abstract interfaces** — Swap local SQLite for Postgres/Supabase by implementing 9 methods on `DatabaseBackend`; swap local disk for S3/GCS by implementing 4 methods on `MediaBackend`; swap any LLM provider or OpenAI-compatible server by changing a single string or subclassing `LLMProvider`.

![Logicore V3 Modular Architecture](assets/logicore-architecture.gif)

## Component Guides

Each guide starts with a high-level overview and architectural diagram, walks through built-in options with concise code examples, shows how to build custom extensions, and ends with a complete base-class and method API reference.

| Component | Guide | What You'll Find |
|---|---|---|
| **Getting Started** | [getting-started.md](getting-started.md) | Installation, 5-line quickstart, fluent configuration chain, approvals, streaming modes, and `.env` reference |
| **Agents, Variants & Plugins** | [agents/README.md](agents/README.md) | [Architecture](agents/architecture.md) + dedicated specs for [Core Agent](agents/core-agent.md), [BasicAgent](agents/basic-agent.md), [SmartAgent](agents/smart-agent.md), [CopilotAgent](agents/copilot-agent.md), [MCPAgent](agents/mcp-agent.md), [Retry & Recovery](agents/retry-and-recovery.md), and [Sessions & Plugins](agents/sessions-and-plugins.md) |
| **Providers & Gateways** | [providers/README.md](providers/README.md) | [Architecture](providers/architecture.md) + dedicated specs for [Ollama](providers/ollama.md), [OpenAI](providers/openai.md), [Gemini](providers/gemini.md), [Groq](providers/groq.md), [Azure](providers/azure.md), [Custom Endpoints](providers/custom-endpoints.md), and [Building a Custom Provider](providers/custom-provider-guide.md) |
| **Storage (SQLite & Cloud)** | [storage/README.md](storage/README.md) | [Architecture](storage/architecture.md) + dedicated specs for [SQLite](storage/sqlite-backend.md), [Media & Snapshots](storage/media-and-snapshots.md), [Execution Logs & Telemetry](storage/execution-logs-and-telemetry.md), and [Custom Cloud Backends](storage/custom-cloud-backends.md) |
| **Context Engine & Persistent Memory** | [context-and-memory/README.md](context-and-memory/README.md) | [Architecture](context-and-memory/architecture.md) + dedicated specs for [Context Engine](context-and-memory/context-engine.md), [Policy & Compaction](context-and-memory/policy-and-compaction.md), and [Persistent Memory v2](context-and-memory/persistent-memory-v2.md) |
| **Tools, Approvals & Parallelism** | [tools/README.md](tools/README.md) | [Architecture](tools/architecture.md) + dedicated specs for [Built-In Tools & Presets](tools/builtin-tools-and-presets.md), [Custom Tools](tools/custom-tools.md), and [Permissions & Parallelism](tools/permissions-and-parallelism.md) |
| **Model Context Protocol (MCP)** | [mcp/README.md](mcp/README.md) | [Architecture](mcp/architecture.md) + dedicated specs for [Client & Config](mcp/client-and-config.md) and [Deferred Tool Loading](mcp/deferred-tool-loading.md) |
| **Skills System** | [skills/README.md](skills/README.md) | [Architecture](skills/architecture.md) + dedicated specs for [Built-In Skills](skills/builtin-skills.md) and [Authoring & Installing](skills/authoring-and-installing.md) |
| **Streaming, Hooks & Telemetry** | [runtime/README.md](runtime/README.md) | Dedicated specs for [Streaming & SSE](runtime/streaming-and-sse.md), [Execution Hooks](runtime/hooks.md), and [Telemetry, Tasks, Planning & Cron](runtime/telemetry-tasks-cron.md) |
| **Base Classes & API Reference** | [api-reference.md](api-reference.md) | Unified cross-framework reference of every `ABC`, `Protocol`, dataclass, constructor signature, and return payload |

## Additional Reference Guides

- [Architecture & Runtime Internals](architecture-and-runtime.md) — Deep dive into the chat loop, semantic loop guard, parallelism policy, and cross-OS hardening.
- [Persistent Memory v2 Design Spec](persistent-memory-v2-architecture.md) — Detailed engineering specification for the pull-first `ACTIVE_INDEX`, salience gate, crash-safe outbox, and roll-up.
- [Case Studies & Recipes](case-studies-and-recipes.md) — End-to-end recipes (RAG, web research, financial analysis, coding copilot, hybrid vision, long-running memory).
- [Framework Comparison](framework-comparison.md) — Architectural comparison with LangChain, LangGraph, CrewAI, Microsoft Agent Framework, and Google ADK.
- [Repository Handover Guide](../ARCHITECTURE.md) — Module map and offline/live pytest verification commands.
- [Contributing](contributing.md) — Development setup, linting, typing, and PR workflow.

## 5-Line Quickstart

```python
import asyncio
from logicore import BasicAgent, tool

@tool("Look up a quarterly KPI by name.")
def kpi_lookup(metric: str) -> dict:
    data = {"arr": "$4.2M", "churn": "1.8%"}
    val = data.get(metric.lower().strip())
    return {"success": bool(val), "content": val, "error": None if val else f"Unknown KPI: {metric}"}

bot = BasicAgent(
    name="KPIBot",
    description="Answers company KPI questions using kpi_lookup.",
    provider="ollama",
    model="qwen3:8b",
    tools=[kpi_lookup],
).configure_permissions(allow_tools={"kpi_lookup"})

print(asyncio.run(bot.chat("What are our ARR and churn?")))
```
