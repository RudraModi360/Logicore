# Tools, Approvals & Parallelism

Logicore V3 provides a fail-closed, concurrency-aware tool runtime that unifies **built-in tool presets**, **custom Python functions and `BaseTool` classes**, **skill tools**, and **MCP tools** behind a single execution, approval, caching, and error-recovery pipeline.

- **Built-In Presets & Categories (`ToolRegistry`)** — 7 curated `TOOL_PRESETS` (`lightweight`, `smart`, `copilot`, `chatbot`, `full`, `minimal`, `webdev`), 14 `TOOL_CATEGORIES`, lazy PEP-562 registries with zero import side effects, and `ToolBudgetConfig` progressive schema disclosure.
- **Custom Tools (`BaseTool`, `@tool`, `ToolRegistrar`)** — Author typed tools with Pydantic `args_schema`, fail-closed safety hooks (`is_read_only`, `is_destructive`, `is_concurrency_safe`), request-scoped `ToolContext`, or auto-introspected plain Python functions.
- **Permissions, Approvals & Parallelism (`PermissionSystem`, `ToolExecutor`, `ParallelBatcher`)** — 3-tier risk classification (`safe`, `approval`, `critical`), 4 `PermissionMode` levels (`default`, `auto`, `plan`, `bypassPermissions`), headless no-TTY auto-deny, session-scoped network-egress grouping, contiguous read-only parallel batching, and structured `ToolFailoverReason` recovery.

## Supported Subsystems

| Subsystem | Primary Entry Point | Default Safety Posture | Async / Parallel Execution | Spec |
| :--- | :--- | :--- | :--- | :--- |
| **Built-In Tools, Presets & Budget** | `ToolRegistry`, `TOOL_PRESETS`, `ToolBudgetConfig` | Lazy instantiation; risk-classified (`SAFE_TOOLS` / `APPROVAL_REQUIRED_TOOLS` / `DANGEROUS_TOOLS`) | Sync `ToolRegistry.execute_tool()` dispatched on daemon threads by `ToolExecutor` | [Built-In Tools & Presets](./builtin-tools-and-presets.md) |
| **Custom Tools & Registration** | `BaseTool`, `ToolResult`, `ToolContext`, `@tool`, `add_custom_tool()` | Fail-closed (`is_read_only=False`, `is_concurrency_safe=False`, `interrupt_behavior="block"`) | Supports both `async def` and sync `def` executors | [Custom Tools](./custom-tools.md) |
| **Permissions, Approvals & Parallelism** | `PermissionSystem`, `ToolExecutor`, `ParallelBatcher` | Fail-closed `PermissionMode.DEFAULT`; headless no-TTY auto-deny | `execute_batch_parallel(..., max_workers=4)` for distinct read-only batches | [Permissions & Parallelism](./permissions-and-parallelism.md) |

## Architecture

- **[Tools, Approvals & Parallelism Architecture](./architecture.md)** — End-to-end tool dispatch pipeline, embedded architecture diagram, 4-tier dispatch order, `ToolContext` subprocess propagation, `ParallelBatcher` partitioning rules, `ToolBudgetConfig` narrow-waist invariant, and structured error recovery.

## Subsystem Specifications

- **[Built-In Tools & Presets](./builtin-tools-and-presets.md)** — Complete catalog of all 7 `TOOL_PRESETS`, 14 `TOOL_CATEGORIES`, `ALWAYS_ON_TOOLS`, risk lists, `LOGICORE_BASH_*` env vars, and `ToolBudgetConfig` schema budgeting.
- **[Individual Built-In Tool Specs (46 Tools)](./builtin/README.md)** — Dedicated per-tool specification sheets (`docs/tools/builtin/<tool_name>.md`) documenting exact Pydantic arguments, safety flags, internal behavior, examples, and tool-specific troubleshooting.
- **[Custom Tools](./custom-tools.md)** — Subclassing `BaseTool`, `ToolResult` sidecar metadata/images, `ToolContext` & `child_process_env()`, `@tool` decorator, `register_tool_from_function()`, `add_custom_tool()`, and `verify_prompt_tools()`.
- **[Permissions & Parallelism](./permissions-and-parallelism.md)** — `PermissionSystem` (`DEFAULT`, `AUTO`, `PLAN`, `BYPASS`), `ToolExecutor` approval callbacks & `ApprovalDecision`, `classify_tool_risk()`, `ParallelBatcher` batching and character caps, and `ToolFailoverReason` / `RecoveryAction` auto-retry.

## Quick Start: Presets, Custom Tools & Approvals

```python
import asyncio
from logicore import Agent, tool
from logicore.agent.tool_executor import ApprovalDecision

@tool("Look up an order status by order ID.")
def get_order_status(order_id: str) -> dict:
    return {"success": True, "content": f"Order {order_id} is shipped."}

async def approve_tool(session_id: str, name: str, args: dict, risk_info: dict):
    if risk_info["risk"] == "critical":
        return ApprovalDecision.DENY
    return ApprovalDecision.ALLOW_ONCE

async def main():
    agent = (
        Agent(provider="ollama", model="qwen2.5:7b")
        .configure_tools(tool_preset="minimal", tools=[get_order_status])
        .configure_permissions(
            workspace_root="./workspace",
            allow_tools={"get_order_status", "read_file", "list_files"},
            on_tool_approval=approve_tool,
            approval_timeout=30.0,
        )
    )
    print(await agent.chat("Check order ORD-42 and list files in the workspace."))

asyncio.run(main())
```

## Configuration Summary

| Control Surface | How to Configure | Effect |
| :--- | :--- | :--- |
| **Presets & categories** | `agent.configure_tools(tool_preset="smart")` or `tools=["filesystem", "web"]` | Expands presets or `TOOL_CATEGORIES` into registered tool schemas. |
| **Pre-approved allow-list** | `agent.configure_permissions(allow_tools={...})` or `LOGICORE_ALLOW_TOOLS` | Skips approval prompts for named tools (propagated to child subprocesses via `ToolContext`). |
| **Approval callback & timeout** | `on_tool_approval=...`, `approval_timeout=30.0` or `LOGICORE_APPROVAL_TIMEOUT` | Customizes interactive/UI approval decisions with fail-closed timeout handling. |
| **Execution timeouts** | `LOGICORE_TOOL_TIMEOUT` (`30s`), `LOGICORE_TOOL_TIMEOUT_MAX` (`300s`), `LOGICORE_BASH_TIMEOUT` | Enforces dual-layer execution caps so hung tools never freeze an agent turn. |

## Related Documentation

- **[Model Context Protocol (MCP)](../mcp/README.md)** — Connecting external MCP servers and deferred `tool_search_regex` loading.
- **[Agents, Variants & Plugins](../agents/README.md)** — How `CoreAgent` and variants (`BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent`) wire tools and 5-layer recovery.
- **[Context Engine & Persistent Memory v2](../context-and-memory/README.md)** — How `OutputDedupeStrategy`, `FreshnessStrategy`, and `OutputClearStrategy` manage tool outputs in context.
