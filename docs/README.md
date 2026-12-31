# Logicore Developer Documentation

Welcome to **Logicore** — a batteries-included, OS-agnostic Python AI agent runtime built for reliability on cloud, free-tier, and local models alike.

## Why Developers Choose Logicore

Most agent frameworks hand you a thin loop (`max_iterations`) or require hand-wiring a state graph before you can run a tool. When models loop, hit output caps, blow past context limits, or mangle CRLF line endings, you end up building the runtime yourself.

Logicore solves those production failure modes **inside the default runtime**:

- **Lean, modular prompts (~740 tokens default, ~160 `minimal`)** — fits free-tier cloud limits (e.g., Groq ~8k TPM) and keeps local 4B models fast.
- **Built-in semantic loop guard & recovery** — catches period 2–4 oscillations, deduplicates cross-spelling calls, tracks read-line coverage, pivots approaches (`tools=None` reflection), and salvages partial outputs on `IncompleteOutput`.
- **Safe parallel read-only batching** — runs contiguous, distinct, approval-free read/search/fetch calls concurrently (`read_file`, `search_files`, `search_text`, `list_files`, `web_search`, `url_fetch`, `read_document`, `search_history`, read-only `bash`) while automatically serializing dependent writes, duplicate keys, and approval prompts.
- **Compaction-proof working memory** — separated Text (`FileTracker`), Visual (`VisualMemory`), and Temporal (`SessionStore` transcripts/spills/episodic archive) planes, backed by `update_plan`, `mark_milestone`, `save_note`, `search_history`, and `read_history`.
- **Cross-OS hardened execution & safe multi-root skills** — atomic CRLF/BOM-preserving edits, parallel `write_file_chunked` with syntax checks, benign exit-1 handling across POSIX/PowerShell/`cmd`, SSRF-safe `url_fetch` with spill-and-page, and JSON-quoted untrusted skill metadata with traversal/symlink/binary rejection.

## Documentation Map

| Guide | What It Covers |
|---|---|
| [Getting Started](getting-started.md) | Install, provider setup (Ollama, Groq, Gemini, Azure, OpenAI, Custom), choosing agent variants, custom prompts, approvals, streaming |
| [Base Classes & API Reference](api-reference.md) | LangChain-style reference for every `ABC`, `Protocol`, data contract, constructor arg, type, and return payload (`Agent`, `BaseTool`, `LLMProvider`, `ProviderGateway`, `HookSystem`, `StreamEvent`, storage/doc/skill bases) |
| [Architecture & Runtime](architecture-and-runtime.md) | Core loop, P1 context engine, P2 vision pipeline, P3 loop guard & parallelism policy, P4 cross-OS hardening, security boundaries, env flags |
| [Framework Comparison](framework-comparison.md) | Honest technical comparison vs. LangChain, LangGraph, CrewAI, Microsoft Agent Framework, Google Antigravity (`agy` CLI / SDK), Gemini CLI & Google ADK |
| [Tools & Multi-Root Skills](skills-and-tools.md) | Built-in tool catalog, safety flags, presets, custom `@tool` / `BaseTool` authoring, `SKILL.md` multi-root discovery & URL bundle installer |
| [Case Studies & Recipes](case-studies-and-recipes.md) | Ready-to-run RAG, News/Web, Financial Advisor, Educator, Coder, Hybrid Vision, and Long-Running Memory recipes + verified test matrix |
| [Handover Guide](../ARCHITECTURE.md) | Concise repository map for maintainers and contributors |

## Pick Your Starting Point

| You Are… | Start Here |
|---|---|
| Building your first agent in 5 minutes | [Getting Started](getting-started.md) → [Case Studies & Recipes](case-studies-and-recipes.md) |
| Migrating from LangChain / subclassing base classes | [Base Classes & API Reference](api-reference.md) (incl. LangChain → Logicore map) |
| Authoring custom tools, hooks, or `SKILL.md` bundles | [Tools & Multi-Root Skills](skills-and-tools.md) + [API Reference §2, §5, §9](api-reference.md) |
| Implementing a custom provider, gateway, or DB backend | [API Reference §3 & §10](api-reference.md) |
| Contributing to core runtime safety / loop guards | [Architecture & Runtime](architecture-and-runtime.md) + [Handover Guide](../ARCHITECTURE.md) |

## 5-Line Quick Start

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
    model="nemotron-3.5-bolt:e4b",
    tools=[kpi_lookup],
    custom_instructions="Always verify numbers with kpi_lookup before replying.",
)
bot.agent.tool_executor.set_auto_approve(True)  # required for non-interactive scripts
print(asyncio.run(bot.chat("What are our ARR and churn?")))
```
