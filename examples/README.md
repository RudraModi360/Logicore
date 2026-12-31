# Logicore Examples (Production Showcases)

Every upgraded showcase shares [\_common.py](_common.py) and works across all four verified providers with one consistent CLI (`--provider {azure,gemini,groq,ollama}`):

- **Azure AI Foundry:** `DeepSeek-V4.1-Flash-1017`
- **Gemini:** `gemini-3.5-flash-lite`
- **Groq:** `qwen/qwen3.8-27b` *(automatically uses a lean prompt for free-tier TPM limits)*
- **Ollama (local):** `nemotron-3.5-bolt:e4b`

## Featured Production Showcases

| Example | What It Demonstrates | Quick Run |
|---|---|---|
| [01_basics/real_world_ops_agent.py](01_basics/real_world_ops_agent.py) | Custom typed tools (`query_service_logs`, `get_service_slo`, `create_incident_ticket`), `RetryPolicy`, fluent `.configure_*()` API | `python examples/01_basics/real_world_ops_agent.py --provider gemini` |
| [04_rag/local_rag_agent.py](04_rag/local_rag_agent.py) | Zero-ML-dep hybrid **BM25 + TF-IDF cosine** RAG pipeline with section-aware chunking & grounded citations | `python examples/04_rag/local_rag_agent.py --provider azure --docs docs/` |
| [05_mcp/mcp_real_server_agent.py](05_mcp/mcp_real_server_agent.py) | `MCPAgent` wired to real open-source MCP servers (`@modelcontextprotocol/server-filesystem`, `server-memory`, `server-everything`, or `--mcp-cmd`) | `python examples/05_mcp/mcp_real_server_agent.py --provider gemini --server filesystem` |
| [06_skills/skill_agent.py](06_skills/skill_agent.py) | Fixed 2-tier lazy skill discovery & execution (`logicore/skills/defaults`, `~/.agents/skills`, `~/.logicore/skills`) | `python examples/06_skills/skill_agent.py --list-skills` |
| [08_advanced/memory_and_storage_agent.py](08_advanced/memory_and_storage_agent.py) | Opt-in **Persistent Memory v2** (`.use(PersistentMemory(...))`) + modular **`StorageManager`** (`SqliteBackend` + `LocalMediaBackend`) | `python examples/08_advanced/memory_and_storage_agent.py --provider gemini` |
| [08_advanced/multi_provider_benchmark.py](08_advanced/multi_provider_benchmark.py) | Live side-by-side tool-calling benchmark across Azure, Gemini, Groq, and Ollama | `python examples/08_advanced/multi_provider_benchmark.py` |
| [08_advanced/sse_server.py](08_advanced/sse_server.py) | Live SSE web server streaming `await agent.astream(msg)` via `run_result.to_sse()` | `python examples/08_advanced/sse_server.py` |

> Legacy heavy RAG modules (`04_rag/ingest.py`, `04_rag/rag_system/`) keep their optional ML dependencies isolated in [04_rag/requirements.txt](04_rag/requirements.txt).
