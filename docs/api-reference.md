# Base Classes & API Reference

This page is the unified, LangChain-style reference of every public **Abstract Base Class (`ABC`)**, **`Protocol`**, **high-level agent**, **factory**, and **data contract** in Logicore V3. For narrative guides, diagrams, and end-to-end extension blueprints, jump to the corresponding guide under [docs/components/](README.md).

---

## 1. Agents & Plugins (`logicore.agent`)

| Symbol | Module | Kind | Core Constructor / Contract |
|---|---|---|---|
| `Agent` | `logicore.agent.base` | Class | `(provider="ollama", model=None, api_key=None, endpoint=None, system_prompt=None, max_iterations=40, model_config=None)` |
| `Agent.from_components` | `logicore.agent.base` | `@classmethod` | Adds keyword-only `tool_executor`, `chat_orchestrator`, `input_enricher` |
| `BasicAgent` | `logicore.agent.variants.basic` | Wrapper | `(name="Assistant", description="...", provider="ollama", model=None, api_key=None, endpoint=None, tools=None, system_prompt=None, max_iterations=20, model_config=None)` |
| `SmartAgent` | `logicore.agent.variants.smart` | `Agent` subclass | Same 7 core args; pre-loads `"smart"` preset + solo reasoning prompt; adds `reason()`, `status()` |
| `CopilotAgent` | `logicore.agent.variants.copilot` | `Agent` subclass | Same 7 core args; pre-loads `"copilot"` preset; adds `explain_code()`, `review_file()`, `write_code()`, `fix_bug()`, `discuss()` |
| `MCPAgent` | `logicore.agent.variants.mcp` | `Agent` subclass | Same 7 core args + keyword-only `session_timeout=3600`, `mcp_config_path=None`, `mcp_config=None`, `deferred_tools=False`, `tool_threshold=15` |
| `AgentPlugin` | `logicore.agent.plugin` | `@runtime_checkable Protocol` | `attach_to(self, agent: Any) -> Any` and `detach_from(self, agent: Any) -> Any` (optional `close()`) |
| `AgentSession` | `logicore.agent.session` | Class | Per-session message history, metadata, timestamps, `clear_history()` |

Fluent methods shared across `Agent` and variants (all return `self`):
`configure_prompt`, `configure_tools`, `configure_permissions`, `configure_context`, `configure_vision`, `configure_reasoning`, `configure_skills`, `configure_planning`, `configure_telemetry`, `use`, `unuse`.

→ Full guide: [agents/README.md](agents/README.md)

---

## 2. Providers & Gateways (`logicore.providers`, `logicore.gateway`)

| Symbol | Module | Kind | Required Abstract Surface / Key Methods |
|---|---|---|---|
| `LLMProvider` | `logicore.providers.base` | `ABC` | `__init__(model_name, api_key=None, **kwargs)`, `get_model_name() -> str`; concrete `supports()`, `setup_model_profile()`, `chat()`, `chat_stream()`, `health_check()`, `get_metadata()` |
| `ProviderCapability` | `logicore.providers.base` | `Enum` | `CHAT`, `STREAMING`, `TOOLS`, `VISION`, `EMBEDDINGS`, `JSON_MODE` |
| `create_provider` | `logicore.providers.factory` | Function | `(provider_name, model=None, api_key=None, endpoint=None, model_config=None, base_url=None, **kwargs) -> LLMProvider` |
| `register_provider` | `logicore.providers.factory` | Function | `(name: str, provider_class: Type[LLMProvider]) -> None` |
| `OllamaProvider`, `OpenAIProvider`, `GeminiProvider`, `GroqProvider`, `AzureProvider`, `CustomProvider` | `logicore.providers.*` | `LLMProvider` subclasses | Built-in SDK & OpenAI-compatible wrappers |
| `ProviderGateway` | `logicore.gateway.base` | `ABC` | `chat(...) -> NormalizedMessage`, `chat_stream(...) -> NormalizedMessage` |
| `ResilientGateway` | `logicore.gateway.resilient` | Wrapper | `get_resilient_gateway(provider)` — retries transport failures, tracks health, supports failover |
| `NormalizedMessage` | `logicore.gateway.base` | Dataclass | Unified response (`content`, `reasoning`, `tool_calls`, `usage`, finish metadata) |

→ Full guide: [providers/README.md](providers/README.md)

---

## 3. Storage Backends (`logicore.storage`)

| Symbol | Module | Kind | Required Abstract Surface / Key Methods |
|---|---|---|---|
| `StorageManager` | `logicore.storage.manager` | Orchestrator (`AgentPlugin`) | `from_backends(db=, media=, snapshot=, auto_initialize=True)`, `save_session()`, `load_session()`, `save_execution_log()`, `load_execution_log()`, `save_telemetry()`, `upsert_telemetry()`, `get_telemetry_summary()`, `save_attachment()`, `load_attachment()`, `close()` |
| `DatabaseBackend` | `logicore.storage.db.base` | `ABC` | **9 abstract methods**: `create_session`, `session_exists`, `save_messages`, `load_messages`, `update_session`, `list_sessions`, `delete_session`, `save_telemetry`, `load_telemetry`. Safe defaults for `initialize`, `close`, `load_metadata`, `save_execution_log`, `load_execution_log`, `upsert_telemetry`, `get_session`, `increment_revision`. |
| `SqliteBackend` | `logicore.storage.db.sqlite` | `DatabaseBackend` | `SqliteBackend(db_path: str \| Path)` |
| `MediaBackend` | `logicore.storage.media.base` | `ABC` | **4 abstract methods**: `put(session_id, file_id, data, mime) -> MediaInfo`, `get(path) -> Optional[bytes]`, `delete(path) -> bool`, `exists(path) -> bool` |
| `LocalMediaBackend` | `logicore.storage.media.local` | `MediaBackend` | `LocalMediaBackend(root: str \| Path)` |
| `MediaInfo` | `logicore.storage.media.base` | Dataclass | `file_id`, `path`, `mime`, `sha256`, `size` |
| `SnapshotBackend` | `logicore.storage.snapshot.base` | `ABC` | `initialize`, `save_snapshot`, `load_snapshot`, `delete_snapshot`, `snapshot_exists`, `get_snapshot_path` |
| `FilesystemSnapshotBackend` | `logicore.storage.snapshot.filesystem` | `SnapshotBackend` | `FilesystemSnapshotBackend(root, max_versions=10)` + `load_version()`, `list_versions()` |
| Registry helpers | `logicore.storage` | Functions | `create_storage()`, `register_database_backend()`, `create_database_backend()`, `register_media_backend()`, `create_media_backend()` |

→ Full guide: [storage/README.md](storage/README.md)

---

## 4. Context Engine & Persistent Memory v2 (`logicore.runtime.context`, `logicore.memory`)

| Symbol | Module | Kind | Key Methods / Fields |
|---|---|---|---|
| `ContextEngineAdapter` | `logicore.runtime.context.compat` | Adapter | Active default `mode="experiment"`; manages Text (`FileTracker`), Visual (`VisualMemory`), Temporal (`SessionStore`) planes |
| `ContextV2Policy` / `PolicyResolver` | `logicore.runtime.context.policy*` | Policy | Deterministic context budget resolution (`agent.configure_context()`, `agent.update_context_policy()`, `agent.context_diagnostics()`) |
| `ModelProfile` | `logicore.runtime.model_profile` | Profile | `ModelProfile.resolve(model_name, model_config)` — context window, tier, masking/compression ratios |
| `PersistentMemory` | `logicore.memory.plugin` | `AgentPlugin` | `attach_to(agent)`, `detach_from(agent)`, `flush(drain=True, timeout=None)`, `read_memory(memory_id=, query=)`, `save_memory(title, body, ...)`, `enqueue_delta()`, `health()`, `stats()`, `close()` |
| `PersistentMemoryConfig` | `logicore.memory.config` | Dataclass | `scope`, `worker_provider`, `worker_model`, `max_active_index_lines=100`, `retention_days=30`, `enable_rollup=True`, `enable_explicit_save_tool=False`, `idle_flush_seconds=90.0`, `checkpoint_salient_turns=6` |

→ Full guide: [context-and-memory/README.md](context-and-memory/README.md)

---

## 5. Tools & MCP (`logicore.tools`, `logicore.mcp`)

| Symbol | Module | Kind | Key Methods / Fields |
|---|---|---|---|
| `BaseTool` | `logicore.tools.base` | `ABC` | `name`, `description`, `args_schema: Type[BaseModel]`, abstract `run(**kwargs) -> ToolResult`; safety hooks `is_read_only()`, `is_concurrency_safe()`, `is_destructive()`, `interrupt_behavior()`, `is_enabled()`; property `schema` |
| `ToolResult` | `logicore.tools.base` | `dict` subclass | `(success, content=None, error=None, *, meta=None, capped=False, images=None, **extra)`; properties `.ok`, `.text`, `.to_dict()` |
| `ToolContext` | `logicore.tools.base` | Dataclass | `session_id`, `workspace_root`, `cwd`, `os_info`, `extras`; helpers `get_tool_context()`, `child_process_env()` |
| `ToolRegistry` | `logicore.tools.registry` | Class | `(preset=None, enabled_tools=None, disabled_tools=None)`, `register_tool()`, `execute_tool()`, `schemas`, `tool_names` |
| `@tool(description)` | `logicore.agent.variants.basic` | Decorator | Annotate plain Python functions for automatic schema generation |
| `MCPClientManager` | `logicore.mcp.client` | Class | `(config_path="mcp.json", config=None)`, `await connect_to_servers()`, `await get_tools()`, `await execute_tool()`, `await cleanup()` |

→ Full guides: [tools/README.md](tools/README.md) (Tools, Approvals & Parallelism) · [mcp/README.md](mcp/README.md) (MCP)

---

## 6. Skills (`logicore.skills`)

| Symbol | Module | Kind | Key Methods / Fields |
|---|---|---|---|
| `Skill` | `logicore.skills.base` | Class | `metadata`, `instructions`, `capabilities`, `examples`, `templates`, `validation_rules`; `enable()`, `disable()`, `check_dependencies()`, `check_conflicts()`, `build_validation_checklist()` |
| `SkillMetadata` | `logicore.skills.base` | Dataclass | `name`, `description`, `version`, `author`, `tags`, `requires`, `trigger`, `cost_tier`, `min_framework_version`, `conflicts_with` |
| `Capability` / `CapabilityType` | `logicore.skills.base` | Dataclass / Enum | `SCRIPT`, `TOOL`, `MCP`, `WORKFLOW`, `TEMPLATE` |
| `SkillLoader` | `logicore.skills.loader` | Class | `load()`, `discover()`, `discover_workspace_skills()`, `load_skill_index()`, `load_skill_by_index()`, `load_skill_graph()`, `clear_cache()` |
| `install_from_url` / `discover_skill_roots` | `logicore.skills.installer` | Functions | Safe remote bundle ingestion and multi-root discovery |

→ Full guide: [skills/README.md](skills/README.md)

---

## 7. Streaming, Hooks, Telemetry & Documents (`logicore.stream`, `logicore.runtime.hooks`, `logicore.telemetry`, `logicore.document`)

| Symbol | Module | Kind | Key Methods / Fields |
|---|---|---|---|
| `StreamEvent` / `StreamEventType` | `logicore.stream.events` | Dataclass / Enum | 14 event types (`RUN_START` .. `DONE`, `HEARTBEAT`, `RAW`); `.to_dict()`, `.to_json()`, `.to_sse()` |
| `AgentRunResult` | `logicore.stream.result` | Awaitable handle | `async for ev in run.stream_events()`, `await run`, `run.cancel()` |
| `as_sse` / `events_to_sse` | `logicore.stream.sse` | Helpers | Convert `AgentRunResult` or event stream into SSE byte/text frames |
| `HookSystem` | `logicore.runtime.hooks.system` | Class | `add_hook(name, hook_point, hook_fn, priority=100, description="")`, `remove_hook()` |
| `HookPoint` / `HookAction` / `HookContext` / `HookResult` | `logicore.runtime.hooks.types` | Enums & Dataclasses | 8 lifecycle hook points, 6 control actions (`CONTINUE`, `MODIFY`, `SKIP`, `SYNTHESIZE`, `RETRY`, `ABORT`) |
| `TelemetryTracker` | `logicore.telemetry.tracker` | Class | Session & aggregate token, latency, and cost tracking (`agent.usage`, `agent.telemetry`) |
| `DocumentHandler` | `logicore.document.base` | `ABC` | Pluggable document parser interface (`pdf`, `docx`, `pptx`, `excel`, `csv`, `image`, `text`) |

→ Full guide: [runtime/README.md](runtime/README.md)
