# Getting Started

## 1. Installation

```bash
git clone <your-repo-url>
cd Logicore
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
```

Logicore ships `logicore/py.typed` (PEP 561) for inline type checking.

## 2. Configure Providers

Set credentials via environment variables (or a `.env` file loaded by `logicore.config`):

| Provider | `provider=` | Required Env / Args |
|---|---|---|
| **Ollama (local)** | `"ollama"` | Local Ollama daemon (`OLLAMA_URL`, default `http://localhost:11434`) |
| **Groq** | `"groq"` | `GROQ_API_KEY` |
| **Google Gemini** | `"gemini"` | `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) |
| **Azure OpenAI / AI Foundry** | `"azure"` | `AZURE_API_KEY` + `AZURE_API_ENDPOINT` (auto-routes classic Chat Completions and `/openai/v1` `/responses` endpoints) |
| **OpenAI** | `"openai"` | `OPENAI_API_KEY` |
| **Custom OpenAI-compatible** | `"custom"` | `CUSTOM_PROVIDER_API_KEY` + `endpoint=` |

## 3. Choose the Right Agent Variant

All four convenience variants share the same core P1–P4 runtime options (`context_policy`, `context_profile`, `context_services`, `context_mode`, `vision`, `vision_model`, `reasoning_level`, `save_transcripts`, `custom_instructions`, `skill_roots`):

| Class | Default Role / Preset | Best For |
|---|---|---|
| `Agent` | `role="general"` | Full control, library integrations, custom modular prompts |
| `BasicAgent` / `create_agent()` | `chatbot` (or **only** your custom tools when `tools=[...]`) | Fast custom bots with `@tool` Python functions |
| `SmartAgent` | `smart` (~35 tools incl. memory, bash, docs, cron, web) | General autonomous problem-solving |
| `CopilotAgent` | `copilot` (coding, git, `write_file_chunked`, memory, web) | Software engineering & repo editing |
| `MCPAgent` | `role="mcp"` (supports `deferred_tools=True` + `tool_search_regex`) | Large MCP tool catalogs without prompt bloat |

## 4. Modular Prompt Templates (Keep Prompts Lean)

Instead of writing sprawling system prompts, compose compact domain prompts with `build_modular_prompt()`:

```python
from logicore.config.prompts import PROMPT_TEMPLATES, build_modular_prompt

print(list(PROMPT_TEMPLATES.keys()))
# ['minimal', 'default', 'general', 'engineer', 'copilot', 'research', 'coder', 'mcp']

prompt = build_modular_prompt(
    "research",
    model_name="gemini-3.1-flash-lite",
    custom_instructions="Cite exact [DOC-XX] IDs. Say 'not found' if a source is missing.",
    workspace_root="./data",
)
```

`build_runtime_env_block()` automatically injects dynamic OS, shell, path separator, temp directory, Python executable, and userland notes (Windows PowerShell vs. macOS BSD vs. Linux GNU/POSIX) once per session so static prompts remain 100% OS-agnostic.

## 5. Approvals & Non-Interactive Scripts

By default, state-changing and external tools prompt for interactive confirmation (`y/a/n`). In scripts, APIs, tests, or background jobs:

```python
# Option A: Allow specific tools only (recommended for production)
agent = Agent(provider="groq", model="openai/gpt-oss-20b",
              tools=["read_file", "search_files", "edit_file"],
              allow_tools={"read_file", "search_files"})

# Option B: Auto-approve all enabled tools (e.g. sandboxed / automated runners)
agent.tool_executor.set_auto_approve(True)
```

When uncached interactive approval is required, Logicore automatically serializes those tool calls so prompts never overlap.

## 6. Streaming & Cancellation

```python
# Sync callback streaming
agent.stream_sync("Summarize README.md", on_token=lambda tok: print(tok, end="", flush=True))

# Async event streaming (SSE-ready via logicore.stream.sse.events_to_sse)
async for event in agent.stream("Explain architecture"):
    print(event.type, event.data)
```

## 7. Key Environment Flags

| Variable | Default | Purpose |
|---|---|---|
| `LOGICORE_SAVE_TRANSCRIPTS` | unset (`0`) | Set to `1` to persist raw request/response wire dumps for debugging |
| `LOGICORE_BASH_TIMEOUT` | `30` | Default shell command timeout in seconds |
| `LOGICORE_BASH_TIMEOUT_MAX` | `300` | Hard shell command timeout ceiling in seconds |
| `LOGICORE_BASH_MAX_OUTPUT_BYTES` | `1000000` | Byte cap before terminating noisy commands |
| `LOGICORE_LIVE_TESTS` | unset (`0`) | Set to `1` to enable live multi-provider E2E pytest suites |
