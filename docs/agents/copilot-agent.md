# `CopilotAgent` (`logicore.agent.variants.copilot`)

`CopilotAgent` is a coding-specialized subclass of `Agent`. It uses the same 7-argument core constructor, configures `role="copilot"`, pre-loads the `"copilot"` tool preset, and adds high-level developer helpers (`explain_code`, `review_file`, `write_code`, `fix_bug`, and an isolated general-chat `discuss` method).

---

## Installation

```bash
pip install logicore
# Plus your preferred provider extra, e.g.:
pip install "logicore[ollama]"
```

---

## Configuration Reference

### Constructor Parameters (`CopilotAgent.__init__`)

| Parameter | Type | Default | Description |
|---|---|---|---|
| `provider` | `LLMProvider \| str` | `"ollama"` | Provider factory name or pre-built `LLMProvider`. |
| `model` | `str \| None` | `None` | Model or deployment ID. |
| `api_key` | `str \| None` | `None` | Explicit API key override. |
| `endpoint` | `str \| None` | `None` | Explicit endpoint override. |
| `system_prompt` | `str \| None` | `None` | Optional override; when `None`, uses the `"copilot"` role system prompt. |
| `max_iterations` | `int` | `40` | Maximum LLM ↔ tool iterations per turn. |
| `model_config` | `dict \| None` | `None` | `ModelProfile` & provider capability overrides (see [Configuration Parameters](#configuration-parameters)). |

### Coding Helper Methods

| Method | Signature | Description |
|---|---|---|
| `await explain_code(code, language=None)` | `(str, Optional[str]) -> str` | Explains a code snippet concisely inside a fenced language block. |
| `await review_file(filepath)` | `(str) -> str` | Instructs the agent to read `filepath` first and review it for bugs, improvements, and security issues. |
| `await write_code(description, language="python")` | `(str, str) -> str` | Generates code in `language` matching `description`. |
| `await fix_bug(code, error=None)` | `(str, Optional[str]) -> str` | Diagnoses and fixes bugs in `code`, optionally incorporating a stack trace or error message. |
| `await discuss(user_input)` | `(str) -> str` | Runs a general-purpose conversation in an isolated `session_id="general"` using `role="general"` so casual questions never pollute coding sessions. |

---

## Configuration Parameters

`CopilotAgent` inherits all `model_config` (`ModelProfile`) and `context_policy` options from [`Agent`](./core-agent.md):

| Key | Type | Default | Description |
|---|---|---|---|
| `context_length` *(alias `context_window`)* | `int` | Registry / `64000` | Context window budget for multi-file codebase reads. |
| `model_tier` | `str` | `"standard"` | `"small"`, `"standard"`, or `"large"` compaction tier. |
| `masking_ratio` / `compression_ratio` | `float` | Tier default | Tool-output masking & history summarization ratios. |
| `preserve_recent_count` / `reserved_response_cap` | `int` | Auto / `4096` | Preserves recent edits/diffs and reserves response tokens. |

---

## Streaming vs. Non-Streaming

`CopilotAgent` inherits all `Agent` streaming methods (`stream_run`, `astream`, `stream`, `stream_sync`) alongside non-streaming `chat()` and its 5 coding helper methods.

> **If streaming is unsupported by your provider/proxy or you want a single buffered review/patch:** call `await copilot.chat(...)`, `await copilot.review_file(...)`, or `await copilot.fix_bug(...)`.

### Streaming (`stream_sync()` in a CLI workflow)

```python
from logicore import CopilotAgent

copilot = (
    CopilotAgent(provider="ollama", model="qwen2.5-coder:14b")
    .configure_permissions(
        workspace_root="./my_repo",
        allow_tools={"read_file", "search_text", "list_files"},
    )
)

copilot.stream_sync(
    "Trace where database connections are opened and check for leaks.",
    on_token=lambda d: print(d, end="", flush=True),
)
```

### Non-Streaming (Coding Helpers)

```python
import asyncio
from logicore import CopilotAgent

async def main():
    copilot = CopilotAgent(provider="openai", model="gpt-4o").configure_permissions(
        workspace_root="./my_repo",
        allow_tools={"read_file", "search_text", "list_files"},
    )
    review = await copilot.review_file("src/auth/jwt.py")
    print(review)

    # Separate non-coding chat without polluting the coding session
    note = await copilot.discuss("Remind me of the difference between OAuth2 and OIDC.")
    print(note)
    await copilot.cleanup()

asyncio.run(main())
```

---

## Capabilities

| Capability | Status | Notes |
|---|---|---|
| `"copilot"` tool preset | Pre-loaded | File reading/editing, code search, directory listing, and shell tools (approval-gated). |
| Coding helper methods | Supported | `explain_code`, `review_file`, `write_code`, `fix_bug`, `discuss`. |
| Workspace confinement | Supported | Always set `.configure_permissions(workspace_root=...)` so edits stay inside your repo. |
| Fluent `configure_*()` & `.use()` | Supported | Full chaining parity with core `Agent`. |
| Deferred MCP `tool_search_regex` | **Unsupported** | Use [`MCPAgent`](./mcp-agent.md) for large external MCP tool catalogs. |

---

## Usage Recipes

### 1. Automated Bug-Fix Helper with Approval Callback

```python
copilot = (
    CopilotAgent(provider="gemini", model="gemini-2.5-flash")
    .configure_permissions(
        workspace_root="./app",
        allow_tools={"read_file", "search_text", "list_files", "edit_file"},
    )
)
fixed = await copilot.fix_bug(
    code="def avg(xs): return sum(xs) / len(xs)",
    error="ZeroDivisionError: division by zero",
)
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `review_file()` cannot access file outside directory | `workspace_root` confines filesystem tools to the configured directory. | Point `configure_permissions(workspace_root="./repo")` to the repository root. |
| `edit_file` or `bash` pauses waiting for approval | Mutating and shell tools require approval by default. | Add specific tools to `allow_tools={...}` or register `set_callbacks(on_tool_approval=...)`. |
| `discuss()` doesn't remember code edits | By design, `discuss()` uses `session_id="general"` with `role="general"`. | Use `copilot.chat(..., session_id="default")` to keep questions in the coding session. |
