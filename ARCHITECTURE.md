# Logicore Architecture & Handover Guide

This document summarizes the live architecture after merging the core runtime intelligence (`P0`–`P5`) so any engineer can navigate, extend, and verify the framework in minutes.

## 1. Core Layers

| Layer | Key Modules | Responsibility |
|---|---|---|
| **Agent API & Variants** | [base.py](logicore/agent/base.py), [basic.py](logicore/agent/variants/basic.py), [smart.py](logicore/agent/variants/smart.py), [copilot.py](logicore/agent/variants/copilot.py), [mcp.py](logicore/agent/variants/mcp.py) | Unified kwargs across `Agent`, `BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent`: `context_policy`, `context_profile`, `context_services`, `context_mode`, `vision`, `vision_model`, `reasoning_level`, `save_transcripts`, `custom_instructions`, `skill_roots`. |
| **Chat Loop & Recovery (P3)** | [chat_orchestrator.py](logicore/agent/chat_orchestrator.py), [shell_classifier.py](logicore/agent/shell_classifier.py), [tool_call_parser.py](logicore/agent/tool_call_parser.py), [semantic_loop_guard.py](logicore/agent/semantic_loop_guard.py), [parallel_batcher.py](logicore/agent/parallel_batcher.py), [turn_recovery.py](logicore/agent/turn_recovery.py) | Semantic loop & oscillation detection, mutation-surviving result ledger, XML/JSON text tool-call recovery, `IncompleteOutput` salvage + approach-pivot reflection, bounded parallel execution of contiguous distinct approval-free read-only tools. |
| **Context Engine (P1)** | [experiment_adapter.py](logicore/runtime/context/experiment_adapter.py), [compat.py](logicore/runtime/context/compat.py), `logicore/runtime/context/experiment/` | Active default `context_mode="experiment"`. Three separated memory planes: Text (`FileTracker`), Visual (`VisualMemory` + `attachments/`), Temporal (`SessionStore` transcripts/spills/episodic archive). `context_legacy/` has been removed. |
| **Providers & Gateways (P0/P2)** | `logicore/providers/`, `logicore/gateway/` | Unified async gateway over Ollama, Groq, Google Gemini, Azure (Chat Completions + Responses API), OpenAI, and Custom providers; `ResilientGateway` retries only transport failures (never `413` / context-length / `IncompleteOutput`). |
| **Prompts (P4)** | [prompts.py](logicore/config/prompts.py), [prompt_builder.py](logicore/config/prompt_builder.py) | Lean OS-agnostic prompts (~740–760 tok default, ~162 tok `minimal`). Modular `PROMPT_TEMPLATES` + `build_modular_prompt()` for custom agents. Dynamic `build_runtime_env_block()` injects OS/shell/userland notes once per session. |
| **Tools (P2/P4)** | [filesystem.py](logicore/tools/filesystem.py), [execution.py](logicore/tools/execution.py), [bash.py](logicore/tools/bash.py), [web.py](logicore/tools/web.py), [vision.py](logicore/tools/vision.py), [memory.py](logicore/tools/memory.py), [skill_loader.py](logicore/tools/skill_loader.py), [registry.py](logicore/tools/registry.py) | Atomic CRLF/BOM-safe file tools + parallel `write_file_chunked`; cross-OS hardened `bash`; SSRF-safe `url_fetch` with spill-and-page truncation; `view_image`; compaction-proof `update_plan`, `mark_milestone`, `save_note`, `search_history`, `read_history`; explicit `is_read_only()`/`is_concurrency_safe()`/`is_destructive()` flags. |
| **Multi-Root Skills (P4)** | [installer.py](logicore/skills/installer.py), [loader.py](logicore/skills/loader.py), [skill_loader.py](logicore/tools/skill_loader.py) | Discovers skills across workspace (`.agents/skills`, `_agents/skills`, `.agent/skills`, `_agent/skills`), custom `skill_roots`, `~/.agents/skills`, and defaults. Rejects traversal/symlinks/native binaries; JSON-quotes untrusted metadata; `load_skill` never rebuilds the system prompt prefix mid-turn (KV-cache safe). |

## 2. Building a Customized Agent

```python
from logicore import BasicAgent, Agent
from logicore.config.prompts import build_modular_prompt

def kb_retrieve(query: str) -> dict:
    """Retrieve grounded snippets from your knowledge base."""
    return {"success": True, "content": f"[DOC-1] Snippet matching {query}"}

prompt = build_modular_prompt(
    "research",
    model_name="gemini-3.1-flash-lite",
    custom_instructions="Always cite [DOC-X] IDs; say 'not found' when absent.",
)
agent = Agent(
    provider="gemini",
    model="gemini-3.1-flash-lite",
    system_prompt=prompt,
    tools=[kb_retrieve, "load_skill"],
    skill_roots=["./my_skills"],
)
# In non-interactive scripts/services, explicitly opt in to auto-approval or allow_tools:
agent.tool_executor.set_auto_approve(True)
```

## 3. Parallel Tool Execution Policy

`parallel_batcher.py` runs contiguous, distinct, approval-free read-only tool calls concurrently on isolated daemon threads (via `ToolExecutor._dispatch` with `contextvars.copy_context()`):
- Eligible tools include `read_file`, `search_files`, `search_text`, `list_files`, `web_search`, `url_fetch`, `image_search`, `read_document`, `media_search`, `datetime`, `search_history`, `read_history`, `load_skill`, read-only process inspection tools, and read-only `bash` commands.
- Any mutating tool splits the batch sequentially (e.g. `[read A, write A, read A]` -> 3 sequential steps).
- Duplicate identical keys and uncached approval-required calls serialize automatically.

## 4. Key Runtime Env Flags

- `LOGICORE_SAVE_TRANSCRIPTS=1`: persist raw wire dumps / transcripts for debugging (off by default).
- `LOGICORE_BASH_TIMEOUT` / `LOGICORE_BASH_TIMEOUT_MAX` / `LOGICORE_BASH_MAX_OUTPUT_BYTES`: shell execution bounds (defaults: `30s` / `300s` / `1 MB`).
- `LOGICORE_LIVE_TESTS=1`: enable opt-in live multi-provider E2E pytest suites.

## 5. Verification Commands

```bash
# Full offline regression suite (P0-P4 + P5 + core packages)
pytest test_cases/p5/ test_cases/p4/ test_cases/p3/ test_cases/p2/ test_cases/p1/ test_cases/p0/ \
       test_cases/context/ test_cases/providers/ test_cases/tools/ \
       --ignore=test_cases/p0/test_p0_live_providers.py \
       --ignore=test_cases/p2/test_p2_live_providers.py \
       --ignore=test_cases/p3/test_p3_live_providers.py \
       --ignore=test_cases/p4/test_p4_live_providers.py \
       --ignore=test_cases/p5/test_p5_live_providers.py -q

# Live multi-provider E2E suite (real API calls across Groq, Gemini, Azure, Ollama)
LOGICORE_LIVE_TESTS=1 pytest test_cases/p4/test_p4_live_providers.py test_cases/p5/test_p5_live_providers.py -v -s
```
