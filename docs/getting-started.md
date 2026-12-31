# Getting Started

This guide takes you from installation to running a configured, streaming, persistent Logicore agent in minutes.

> **New here or want a visual walkthrough?**
> - **Full Demo:** [Watch Logicore V3 Demo on YouTube](https://youtu.be/HTziZbTYw-k)
> - **Context Engine & Pipeline Explained (Beginner to Intermediate):** [Watch on YouTube](https://youtu.be/vN-L9lY5AM4) or visit the [Context Engine & Persistent Memory guide](./context-and-memory/README.md#architecture--visual-walkthrough).
> - **Persistent Memory v2 Explained:** [Watch on YouTube](https://youtu.be/y3Kpjww_lgo) or visit the [Persistent Memory v2 guide](./context-and-memory/persistent-memory-v2.md).

## 1. Installation

Logicore requires **Python 3.10+**. The base package installs only four lightweight dependencies (`pydantic`, `requests`, `python-dotenv`, `pyyaml`); provider SDKs, MCP, and document parsers are optional extras so your runtime stays lean.

```bash
# Core framework only
pip install logicore

# Install everything (all providers, MCP, document/Office tools)
pip install "logicore[all]"
```

For individual provider or MCP extras, see the installation section in the corresponding guide under [Providers](./providers/README.md) or [MCP](./mcp/README.md).

For local development from source (clone the `RudraModi360/Logicore` repository, then install in editable mode):

```bash
cd Logicore
pip install -e ".[all,dev]"
```

### 60-Second Quick Start

```bash
# 1. Install Logicore with your provider extra
pip install "logicore[ollama]"

# 2. Run a minimal agent (or set OPENAI_API_KEY / GEMINI_API_KEY / GROQ_API_KEY for cloud)
python -c '
import asyncio
from logicore import Agent
agent = Agent(provider="ollama", model="qwen3:8b")
print(asyncio.run(agent.chat("Say hello in one sentence.")))
'
```

## 2. Configure Credentials

Copy `.env.example` to `.env` and set the API key for whichever provider you plan to use (Ollama needs no API key — just run `ollama serve`):

```bash
# Cloud providers (set only what you use)
OPENAI_API_KEY=sk-...
GEMINI_API_KEY=...
GROQ_API_KEY=gsk_...
AZURE_OPENAI_API_KEY=...
AZURE_ENDPOINT=https://<resource>.openai.azure.com

# Optional custom OpenAI-compatible server
CUSTOM_PROVIDER_ENDPOINT=http://localhost:8000/v1
CUSTOM_PROVIDER_MODEL=meta-llama/Llama-3.1-8B-Instruct
CUSTOM_PROVIDER_API_KEY=not-needed
```

You can also pass `api_key=...` and `endpoint=...` directly to any `Agent` or provider constructor.

## 3. Your First Agent

### Minimal Conversational Agent

```python
import asyncio
from logicore import Agent

async def main():
    agent = Agent(provider="ollama", model="qwen3:8b")
    reply = await agent.chat("Explain Python contextvars in three sentences.")
    print(reply)

asyncio.run(main())
```

A bare `Agent()` loads **zero** tools, touches **zero** files on disk, and starts **zero** background threads.

### Agent with Custom Tools (`BasicAgent` + `@tool`)

```python
import asyncio
from logicore import BasicAgent, tool

@tool("Convert temperature from Celsius to Fahrenheit.")
def c_to_f(celsius: float) -> dict:
    return {"success": True, "content": f"{celsius}°C = {celsius * 9 / 5 + 32:.1f}°F"}

async def main():
    agent = (
        BasicAgent(
            name="UnitHelper",
            description="Converts units accurately using its tools.",
            provider="groq",
            model="llama-3.3-70b-versatile",
            tools=[c_to_f],
        )
        .configure_permissions(allow_tools={"c_to_f"})
    )
    print(await agent.chat("Convert 37°C to Fahrenheit."))

asyncio.run(main())
```

## 4. Choosing an Agent Variant

| Class | Best For | Pre-Loaded Tools | Extra Constructor Args |
|---|---|---|---|
| `Agent` | Full control, custom runtimes, services | None (opt-in via `configure_tools`) | 7 core args only |
| `BasicAgent` | Custom Python functions / `BaseTool` agents | Passed `tools` (or `"chatbot"` if none) | `name`, `description`, `tools` |
| `SmartAgent` | Multi-step reasoning, files, web, docs, tasks | `"smart"` preset (40+ tools) | 7 core args only |
| `CopilotAgent` | Code review, bug fixing, repo editing | `"copilot"` preset + helper methods | 7 core args only |
| `MCPAgent` | External MCP servers & 20–100+ tool scaling | Default + MCP + deferred `tool_search_regex` | 5 keyword-only MCP args |

See [Agents, Variants & Plugins](agents/README.md) for full details and per-variant specifications.

## 5. Fluent Configuration & Opt-In Plugins

Every agent supports method chaining via `configure_*()` and `.use()` so you only pay for the features you enable:

```python
from logicore import Agent
from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager
from logicore.memory import PersistentMemory, PersistentMemoryConfig

storage = StorageManager.from_backends(
    db=SqliteBackend("./data/sessions.db"),
    media=LocalMediaBackend("./data/media"),
)
memory = PersistentMemory(PersistentMemoryConfig(scope="hybrid"))

agent = (
    Agent(provider="gemini", model="gemini-2.5-flash")
    .configure_prompt(custom_instructions="Be concise and cite file paths.")
    .configure_tools(tool_preset="copilot")
    .configure_permissions(
        workspace_root="./my_project",
        allow_tools={"read_file", "search_text", "list_files"},
        approval_timeout=60.0,
    )
    .configure_context(context_mode="experiment", save_transcripts=False)
    .configure_vision(vision="auto")
    .configure_reasoning("medium")
    .configure_skills(skill_roots=["./custom_skills"])
    .configure_telemetry(telemetry=True, debug=False)
    .use(storage)
    .use(memory)
)
```

When shutting down a long-lived script or server, call `await agent.cleanup()` to cleanly drain storage snapshot workers, flush persistent memory buffers, and close MCP server subprocesses.

## 6. Tool Approvals & Non-Interactive Services

Logicore separates tools into three safety tiers (`SAFE_TOOLS`, `APPROVAL_REQUIRED_TOOLS`, and `DANGEROUS_TOOLS`). Read-only tools execute automatically; mutating or shell tools require approval unless you explicitly pre-authorize them:

```python
# Option A: Pre-authorize specific tools (recommended for production)
agent.configure_permissions(
    workspace_root="./sandbox",
    allow_tools={"write_file", "edit_file", "web_search"},
    approval_timeout=30.0,
)

# Option B: Programmatic approval callback (e.g., UI modal or policy check)
agent.set_callbacks(
    on_tool_approval=lambda session_id, name, args: name in {"write_file", "edit_file"}
)

# Option C: Full auto-approve (trusted offline scripts/CI only)
agent.set_auto_approve_all(True)
```

## 7. Streaming Responses

Logicore provides four ways to consume output, from zero-async scripts to production SSE endpoints:

```python
# 1. Synchronous streaming (plain Python script, no asyncio boilerplate)
agent.stream_sync(
    "Summarize the repository layout.",
    on_token=lambda delta: print(delta, end="", flush=True),
)

# 2. Async event generator
async for ev in agent.stream("Summarize the repository layout.", session_id="s1"):
    if ev.type == "token":
        print(ev.data["delta"], end="", flush=True)
    elif ev.type == "tool_call_start":
        print(f"\n[tool] {ev.data['name']}({ev.data['args']})")

# 3. Background run handle (cancellable + awaitable final result)
run = await agent.stream_run("Analyze logs", session_id="s1")
async for ev in run.stream_events():
    sse_frame = ev.to_sse()   # "data: {...}\n\n"
final_text = await run
```

See [Streaming, Hooks & Telemetry](runtime/README.md) (and [Streaming & SSE](runtime/streaming-and-sse.md)) for all 14 `StreamEventType` values and FastAPI SSE integration.

## 8. Key Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `LOGICORE_STORAGE_ROOT` | `~/.logicore` | Master directory for local DB, memory, tasks, sessions, snapshots, assets |
| `LOGICORE_DEFAULT_PROVIDER` | `ollama` | Default provider name |
| `LOGICORE_DEFAULT_MODEL` | `gpt-oss:20b-cloud` | Default model when omitted |
| `LOGICORE_OLLAMA_URL` | `http://localhost:11434` | Ollama server base URL |
| `LOGICORE_SAVE_TRANSCRIPTS` | `0` | Set to `1` to persist raw wire transcripts for debugging |
| `LOGICORE_BASH_TIMEOUT` | `30` | Default shell tool timeout in seconds (`LOGICORE_BASH_TIMEOUT_MAX=300`) |
| `LOGICORE_BASH_MAX_OUTPUT_BYTES` | `1048576` | Max captured bytes from `bash` (1 MB) |
| `LOGICORE_APPROVAL_TIMEOUT` | `120.0` | Seconds before an unapproved tool call returns `needs_approval` |
| `LOGICORE_DEBUG` | `false` | Enable verbose debug logging |

## Next Steps

- [Agents, Variants & Plugins](agents/README.md) — Learn how `Agent`, pre-built variants, sessions, and custom plugins work.
- [Providers & Gateways](providers/README.md) — Connect Ollama, OpenAI, Gemini, Groq, Azure, or any OpenAI-compatible server.
- [Storage (SQLite & Cloud)](storage/README.md) — Persist sessions, execution logs, and media locally or in your cloud DB.
- [Context Engine & Persistent Memory](context-and-memory/README.md#architecture--visual-walkthrough) — Configure 3-plane context budgets, opt-in cross-session memory, and watch the [Context Engine](https://youtu.be/vN-L9lY5AM4) and [Persistent Memory v2](https://youtu.be/y3Kpjww_lgo) walkthrough videos.
- [Tools, Approvals & Parallelism](tools/README.md) — Use built-in presets, author custom tools, and configure permissions & parallel execution.
- [Model Context Protocol (MCP)](mcp/README.md) — Connect external MCP servers and deferred tool discovery.
