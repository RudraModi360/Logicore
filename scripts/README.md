# Scripts Directory

Minimal, up-to-date scripts for manually testing Logicore components with the
fluent `Agent` API (`configure_*()`, `.use()`, `make_console_stream_handler()`,
and built-in `agent.usage` / `agent.telemetry`).

## Interactive Manual Test Scripts

| Script | Focus | Example |
|---|---|---|
| `chat_basic.py` | Ultra-minimal `BasicAgent` with all default config | `python scripts/chat_basic.py` |
| `chat_mcp.py` | Minimal `MCPAgent` with optional `--mcp-config` | `python scripts/chat_mcp.py --mcp-config ./mcp.json` |
| `chat_simple.py` | Bare `Agent` + streaming + telemetry (toggle `--no-tools`, `--debug`) | `python scripts/chat_simple.py --provider ollama --model gemma4:cloud` |
| `chat_storage.py` | SQLite session persistence via `.use(storage)` + resume by `--session` | `python scripts/chat_storage.py --session dev-1` |
| `chat_memory.py` | Persistent Memory v2 via `.use(PersistentMemory(...))` (optional `--with-storage`) | `python scripts/chat_memory.py --scope hybrid --with-storage` |
| `chat_vision.py` | Vision routing via `.configure_vision()` + local image auto-enrichment | `python scripts/chat_vision.py --image ./sample.png` |
| `chat_research.py` | `SmartAgent` with explicit `system_prompt` + `SessionTracer` | `python scripts/chat_research.py --model gemma4:cloud` |
| `chatbot.py` | Full interactive validation REPL (variants, sandbox, MCP, custom tools) | `python scripts/chatbot.py` |

All `chat_*.py` scripts accept `--provider`, `--model`, and `--debug` (and most
accept `--api-key` / `--endpoint` or `PROVIDER` / `MODEL` / `API_KEY` / `ENDPOINT`
env vars).

## Diagnostics & Utilities

| Script | Purpose |
|---|---|
| `validate_structure.py` | Offline module/registry/import check (no LLM required) |
| `test_providers.py` | Quick connectivity ping across providers |
| `test_provider_tokens.py` | Provider-reported token usage check via `normalize_usage()` |
| `run_scenario.py` | Multi-turn scripted scenario runner with JSONL tracing |
| `session_trace.py` | Hook-based JSONL session tracer used by `chat_research.py` & `run_scenario.py` |
| `format_trace.py` / `format_trace_deep.py` | Format raw JSONL traces for inspection |
| `migrate_toml_to_env.py` | One-time helper for migrating legacy `logicore.toml` keys to `.env` |
