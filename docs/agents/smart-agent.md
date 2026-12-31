# `SmartAgent` (`logicore.agent.variants.smart`)

`SmartAgent` is a subclass of `Agent` optimized for complex, multi-step research, file/document analysis, and structured problem solving. It shares the exact 7-argument core constructor, pre-loads the `"smart"` tool preset, and installs Logicore's solo reasoning system prompt automatically.

---

## Installation

```bash
pip install logicore
# Recommended extras for full smart-preset document & provider support:
pip install "logicore[tools,ollama]"
```

---

## Configuration Reference

### Constructor Parameters (`SmartAgent.__init__`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `provider` | `LLMProvider \| str` | `"ollama"` | Provider factory name or pre-built `LLMProvider`. |
| `model` | `str \| None` | `None` | Model or deployment ID. |
| `api_key` | `str \| None` | `None` | Explicit API key override. |
| `endpoint` | `str \| None` | `None` | Explicit endpoint override. |
| `system_prompt` | `str \| None` | `None` | Optional override; when `None`, installs `get_smart_agent_solo_prompt(...)` automatically. |
| `max_iterations` | `int` | `40` | Maximum LLM ↔ tool iterations per turn. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & provider capability overrides (see [Configuration Parameters](#configuration-parameters)). |

### Variant-Specific Methods

| Method | Signature | Description |
|---|---|---|
| `await reason(problem, session_id=None)` | `(str, Optional[str]) -> str` | Wraps `problem` in an explicit step-by-step reasoning prompt instructing the agent to use the `think` tool before concluding. |
| `status()` | `() -> dict` | Returns `{"model": str, "tools_loaded": int, "sessions_active": int}`. |
| `configure_prompt(...)` | *(override)* | Calls `super().configure_prompt(...)` and automatically rebuilds the solo reasoning prompt (unless an explicit `system_prompt` was supplied). |
| `configure_permissions(...)` | *(override)* | Calls `super().configure_permissions(...)` and automatically refreshes `workspace_root` inside the solo reasoning prompt. |

---

## Configuration Parameters

`SmartAgent` inherits all `model_config` (`ModelProfile`) and `context_policy` options from [`Agent`](./core-agent.md):

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | Registry / `64000` | Context window budget for multi-step tool runs. |
| `model_tier` | `str` | `"standard"` | `"small"`, `"standard"`, or `"large"` compaction tier. |
| `masking_ratio` / `compression_ratio` | `float` | Tier default | Tool-output masking & history summarization ratios. |
| `preserve_recent_count` / `reserved_response_cap` | `int` | Auto / `4096` | Recent turn preservation & response token reserve. |

---

## Streaming vs. Non-Streaming

`SmartAgent` inherits all `Agent` execution methods: `await chat(...)`, `await reason(...)`, `await stream_run(...)` / `await astream(...)`, `stream(...)`, and `stream_sync(...)`.

> **If streaming is unsupported by your provider/proxy or you want a single reasoned result:** call `await agent.chat(...)` or `await agent.reason(...)`.

### Streaming (`stream()`)

```python
import asyncio
from logicore import SmartAgent

async def main():
    agent = (
        SmartAgent(provider="gemini", model="gemini-2.5-flash")
        .configure_permissions(workspace_root="./research")
        .configure_reasoning("high")
    )
    async for ev in agent.stream("Inspect all CSVs in ./research and summarize anomalies."):
        if ev.type == "token":
            print(ev.data.get("delta", ""), end="", flush=True)
    await agent.cleanup()

asyncio.run(main())
```

### Non-Streaming (`reason()` & `chat()`)

```python
result = await agent.reason(
    "Design a zero-downtime SQLite-to-Postgres migration plan for 50M rows.",
    session_id="arch-review",
)
print(result)
print(agent.status())
```

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| `"smart"` tool preset | Pre-loaded | Filesystem, search, web, document parsing, `think`, and task tools. |
| Solo reasoning system prompt | Pre-loaded | Automatically stays in sync with `workspace_root`, `custom_instructions`, and loaded skills. |
| Fluent `configure_*()` & `.use()` | Supported | Full chaining parity with core `Agent`. |
| Step-by-step `reason()` helper | Supported | Direct wrapper around `think`-guided reasoning. |
| Coding helpers (`review_file`, `fix_bug`) | **Unsupported** | Use [`CopilotAgent`](./copilot-agent.md) for dedicated coding workflows. |
| Deferred MCP `tool_search_regex` | **Unsupported** | Use [`MCPAgent`](./mcp-agent.md) for large MCP tool catalogs. |

---

## Usage Recipes

### 1. Research Agent with Persistent Memory & Storage

```python
from logicore import SmartAgent
from logicore.storage import SqliteBackend, LocalMediaBackend, StorageManager
from logicore.memory import PersistentMemory, PersistentMemoryConfig

storage = StorageManager.from_backends(
    db=SqliteBackend("./smart_sessions.db"),
    media=LocalMediaBackend("./smart_media"),
)
memory = PersistentMemory(PersistentMemoryConfig(scope="hybrid"))

agent = (
    SmartAgent(provider="ollama", model="qwen3:14b", model_config={"context_length": 32768})
    .configure_permissions(workspace_root="./docs", allow_tools={"read_file", "search_text", "list_files"})
    .configure_telemetry(telemetry=True)
    .use(storage)
    .use(memory)
)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Mutating tools pause for approval | `"smart"` preset includes write/shell tools gated by `ToolExecutor`. | Pre-authorize safe read/write tools via `configure_permissions(allow_tools={...})` or attach `on_tool_approval`. |
| Document tools fail to parse PDF/DOCX/XLSX | Optional document parsers not installed. | Run `pip install "logicore[tools]"`. |
| Custom `system_prompt` replaced on `configure_prompt` | Passing `system_prompt=None` triggers solo-prompt rebuild. | Pass `custom_instructions="..."` to augment the solo prompt, or pass `system_prompt="..."` explicitly. |
