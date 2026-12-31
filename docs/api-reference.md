# Base Classes, Interfaces & API Reference

Logicore exposes clean, strongly typed **abstract base classes (`ABC`)**, **`Protocol` interfaces**, **data contracts**, and **orchestration primitives** across every layer of the runtime — similar to LangChain's base abstractions, but designed to keep state, loop safety, retries, and cross-OS execution predictable out of the box.

Every signature, default value, field type, and return type below is taken directly from the source files in `logicore/`.

---

## Quick Map: LangChain Concept → Logicore Base Class

| Task / Concept | Logicore Base Class / Contract | Module | Built-In Implementations |
|---|---|---|---|
| Base Agent / Runnable | [`Agent`](#11-agent), [`BasicAgent`](#12-basicagent--create_agent--tool) | `logicore.agent.base`, `logicore.agent.variants` | `BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent` |
| Custom Tool | [`BaseTool`](#21-basetool-abc), [`@tool`](#12-basicagent--create_agent--tool) | `logicore.tools.base` | 40+ built-in tools (`ReadFileTool`, `BashTool`, `UrlFetchTool`, `ViewImageTool`, …) |
| Tool Output Envelope | [`ToolResult`](#22-toolresultdict) | `logicore.tools.base` | Returned by every tool |
| Request-Scoped Tool State | [`ToolContext`](#23-toolcontext) | `logicore.tools.base` | Bound via `contextvars` during execution |
| LLM Provider Wrapper | [`LLMProvider`](#31-llmprovider-abc) | `logicore.providers.base` | `OllamaProvider`, `GroqProvider`, `GeminiProvider`, `AzureProvider`, `OpenAIProvider`, `CustomProvider` |
| Wire Adapter / Gateway | [`ProviderGateway`](#33-providergateway-abc) | `logicore.gateway.base` | `OllamaGateway`, `OpenAIGateway`, `GeminiGateway`, `AzureGateway`, `ResilientGateway` |
| Normalized LLM Message | [`NormalizedMessage`](#34-normalizedmessage) | `logicore.gateway.base` | Returned by every gateway `chat()` / `chat_stream()` |
| Streaming Events | [`StreamEvent`](#41-streameventtype--streamevent), [`StreamEmitter`](#42-streamemitter), [`AgentRunResult`](#43-agentrunresult) | `logicore.stream` | SSE helpers `as_sse()`, `events_to_sse()` |
| Lifecycle Callbacks / Middleware | [`HookSystem`](#52-hooksystem), [`HookContext`](#51-hook-types--enums), [`HookResult`](#51-hook-types--enums) | `logicore.runtime.hooks` | 8 lifecycle hook points |
| Document Loader | [`BaseDocumentHandler`](#93-basedocumenthandler-abc) | `logicore.document.base` | `PDFHandler`, `DocxHandler`, `PPTXHandler`, `ExcelHandler`, `CSVHandler`, `TextHandler`, `ImageHandler` |
| Capability Package / Skill | [`Skill`](#91-skill-skillmetadata--capability), [`SkillLoader`](#92-skillloader--installer-helpers) | `logicore.skills` | Multi-root `SKILL.md` + URL bundle installer |
| DB / Media / Snapshot Stores | [`DatabaseBackend`](#101-storage-abcs), [`MediaBackend`](#101-storage-abcs), [`SnapshotBackend`](#101-storage-abcs) | `logicore.storage` | SQLite/Postgres, Local/S3, Filesystem snapshots |
| Task Locking | [`TaskLock`](#102-tasklock-abc--taskstore) | `logicore.tasks.store` | File-per-task store |

---

## Class Relationship Overview

```mermaid
classDiagram
    class Agent {
        +chat(user_input, ...) str
        +stream_run(user_input, ...) AgentRunResult
        +astream(user_input, ...) AgentRunResult
        +stream(user_input, ...) AsyncGenerator~StreamEvent~
        +stream_sync(user_input, ...) str
    }
    Agent <|-- SmartAgent
    Agent <|-- CopilotAgent
    Agent <|-- MCPAgent
    BasicAgent o-- Agent : wraps

    class BaseTool {
        <<abstract>>
        +name: str
        +description: str
        +args_schema: Type~BaseModel~
        +run(**kwargs)* ToolResult
        +is_read_only(args) bool
        +is_concurrency_safe(args) bool
        +is_destructive(args) bool
        +interrupt_behavior() str
    }

    class LLMProvider {
        <<abstract>>
        +provider_name: str
        +get_model_name()* str
        +supports(capability) bool
        +chat(messages, ...) NormalizedMessage
    }

    class ProviderGateway {
        <<abstract>>
        +chat(messages, ...)* NormalizedMessage
        +chat_stream(messages, ...)* NormalizedMessage
    }
    ProviderGateway <|-- ResilientGateway
    LLMProvider --> ProviderGateway : delegates
```

---

## 1. Agent Layer

### 1.1 `Agent`

**Import:** `from logicore import Agent` (source: [base.py](../logicore/agent/base.py))

Full-control base agent runtime managing provider/gateway wiring, tool execution, hooks, approvals, 3-plane context memory, skills, MCP servers, and streaming.

#### Constructor `__init__`

| Parameter | Type | Default | Description |
|---|---|---|---|
| `provider` | `Union[LLMProvider, str]` | `"ollama"` | Provider name (`"ollama"`, `"groq"`, `"gemini"`, `"azure"`, `"openai"`, `"custom"`) or `LLMProvider` instance |
| `model` | `Optional[str]` | `None` | Model identifier (provider default when omitted) |
| `api_key` | `Optional[str]` | `None` | Explicit API key (otherwise read from env) |
| `endpoint` | `Optional[str]` | `None` | Custom base URL / Azure endpoint |
| `system_prompt` | `Optional[str]` | `None` | Full system prompt override (prefer `build_modular_prompt()`) |
| `role` | `str` | `"general"` | Prompt template role when `system_prompt` is omitted |
| `debug` | `bool` | `False` | Verbose runtime diagnostics |
| `tools` | `Optional[list]` | `None` | Tool names, callables, `BaseTool` instances, or tool schemas |
| `tool_preset` | `Optional[str]` | `None` | Preset name from `ToolRegistry` (`minimal`, `lightweight`, `webdev`, `chatbot`, `copilot`, `smart`, `full`) |
| `max_iterations` | `int` | `40` | Maximum tool/LLM iterations per turn |
| `telemetry` | `bool` | `False` | Enable telemetry tracking |
| `skills` | `Optional[list]` | `None` | Initial skills (`Skill` objects or skill names) |
| `workspace_root` | `Optional[str]` | `None` | Root directory for file containment, path normalization, and skill discovery |
| `reasoning_level` | `str` | `"medium"` | Reasoning control (e.g. `"off"`, `"none"`, `"low"`, `"medium"`, `"high"`) |
| `plan_mode` | `bool` | `False` | Start in plan mode |
| `load_plan_tools` | `bool` | `False` | Load plan-mode tools explicitly |
| `agent_id` | `Optional[str]` | `None` | Optional agent identifier |
| `approval_timeout` | `float` | `120.0` | Seconds to wait for interactive tool approval |
| `allow_tools` | `Optional[set]` | `None` | Tool names pre-authorized to bypass approval prompts |
| `model_config` | `Optional[Dict[str, Any]]` | `None` | Explicit profile override (e.g. `{"context_length": 64000, "model_tier": "standard"}`) |
| `context_policy` | `Optional[Dict[str, Any]]` | `None` | Partial context policy override dict |
| `context_profile` | `Optional[str]` | `None` | Named context profile (e.g. `"compact"`) |
| `context_services` | `Optional[Dict[str, Any]]` | `None` | Optional external context service hooks |
| `context_mode` | `Optional[str]` | `None` | Context engine mode (defaults to `"experiment"`) |
| `vision` | `str` | `"auto"` | Vision handling mode (`"auto"`, `"high"`, `"low"`, `"off"`) |
| `vision_model` | `Optional[Union[LLMProvider, str]]` | `None` | Hybrid vision model/provider routed for image turns & `view_image` |
| `save_transcripts` | `bool` | `False` | Persist raw wire transcripts to disk |
| `storage` | `Any` | `None` | Optional `StorageManager` instance |
| `custom_instructions` | `str` | `""` | Extra instructions injected cleanly into the modular prompt |
| `skill_roots` | `Optional[List[str]]` | `None` | Additional filesystem roots searched for `SKILL.md` bundles |
| `tool_executor` | `Optional[ToolExecutor]` | `None` | Custom executor injection |
| `chat_orchestrator` | `Optional[ChatOrchestrator]` | `None` | Custom orchestrator injection |
| `input_enricher` | `Optional[InputEnricher]` | `None` | Custom input enricher injection |

#### Key Methods & Return Types

| Method | Signature | Returns |
|---|---|---|
| `chat` | `async def chat(user_input: Union[str, List[Dict[str, Any]]], session_id: str = None, callbacks: Dict[str, Callable] = None, new_session: bool = False, session_tags: Dict[str, str] = None, **kwargs)` | `str` — final assistant response text |
| `stream_run` | `async def stream_run(user_input: Union[str, List[Dict[str, Any]]], session_id: str = None, callbacks: Dict[str, Callable] = None, new_session: bool = False, session_tags: Dict[str, str] = None, **kwargs)` | `AgentRunResult` |
| `astream` | `async def astream(user_input: Union[str, List[Dict[str, Any]]], session_id: str = None, callbacks: Dict[str, Callable] = None, new_session: bool = False, session_tags: Dict[str, str] = None, **kwargs)` | `AgentRunResult` (preferred alias for `stream_run`) |
| `stream` | `async def stream(user_input: Union[str, List[Dict[str, Any]]], session_id: str = None, **kwargs)` | `AsyncGenerator[StreamEvent, None]` |
| `stream_sync` | `def stream_sync(user_input: Union[str, List[Dict[str, Any]]], session_id: str = "default", on_event: Callable = None, on_token: Callable = None, **kwargs)` | `str` |
| `cancel_run` | `def cancel_run(run: AgentRunResult)` | `None` |
| `add_custom_tool` | `def add_custom_tool(schema: Dict[str, Any], executor: Callable, *, is_read_only: Optional[bool] = None, is_destructive: Optional[bool] = None, requires_approval: Optional[bool] = None)` | `None` |
| `register_tool_from_function` | `def register_tool_from_function(func: Callable)` | `None` |
| `load_skill` / `unload_skill` | `load_skill(skill: Skill)` / `unload_skill(skill_name: str)` | `None` / `bool` |
| `list_available_skills` | `def list_available_skills()` | `List[Dict[str, Any]]` |
| `set_allow_tools` | `def set_allow_tools(tools: set)` | `None` |
| `set_auto_approve_all` | `def set_auto_approve_all(enabled: bool = True)` | `None` |
| `set_approval_timeout` | `def set_approval_timeout(timeout: Optional[float])` | `None` |
| `get_vision_gateway` | `def get_vision_gateway()` | `Optional[ProviderGateway]` |
| `update_context_policy` | `def update_context_policy(partial: Optional[Dict[str, Any]])` | resolved policy object |
| `context_diagnostics` | `def context_diagnostics()` | `Dict[str, Any]` |
| `add_mcp_server` / `clear_mcp_servers` | `async def add_mcp_server(config_path: str = "mcp.json", config: Dict[str, Any] = None)` | `None` |
| `create_session` / `get_session` / `list_sessions` / `delete_session` | Session lifecycle helpers | `str` / `AgentSession` / `List[Dict[str, Any]]` / `bool` |
| `get_execution_summary_dict` / `_json` | Post-run telemetry & step summary | `Optional[Dict[str, Any]]` / `Optional[str]` |
| `cleanup` | `async def cleanup()` | `None` |

**Properties:** `system_prompt: str`, `telemetry: dict`, `usage: dict`, `reasoning_level: str` (read/write), `planner`, `is_in_plan_mode: bool`.

---

### 1.2 `BasicAgent`, `create_agent()` & `@tool`

**Import:** `from logicore import BasicAgent, create_agent, tool` (source: [basic.py](../logicore/agent/variants/basic.py))

Lightweight wrapper around `Agent` (access via `bot.agent`). Defaults to `max_iterations=20`, builds a lean custom prompt from `name` + `description`, and passes all P1–P4 kwargs through to `Agent`.

- **`BasicAgent.__init__(name: str = "Assistant", description: str = "A helpful AI assistant", provider: str = "ollama", model: str = None, api_key: str = None, endpoint: str = None, tools: List[Union[Callable, BaseTool]] = None, system_prompt: str = None, debug: bool = False, telemetry: bool = False, max_iterations: int = 20, skills: list = None, workspace_root: str = None, tool_preset: str = None, storage = None, model_config = None, context_policy = None, context_profile = None, context_services = None, context_mode = None, vision: str = "auto", vision_model = None, reasoning_level: str = "medium", save_transcripts: bool = False, custom_instructions: str = "", skill_roots: Optional[List[str]] = None, **kwargs)`**
- **Extra convenience methods:** `chat_sync(message: str, session_id: str = None) -> str`, `add_tool(tool: Union[Callable, BaseTool])`, `add_tools(tools: List[Union[Callable, BaseTool]])`, `clear_history(session_id: str = "default")`, `get_all_tools() -> List[Dict[str, Any]]`.
- **Extra properties:** `agent: Agent`, `tools: List[str]`, `model_profile`, `model_config`, `runtime_config`, `loaded_skills: list`.
- **`create_agent(name="Assistant", description="A helpful AI assistant", tools=None, provider="ollama", model=None, api_key=None, **kwargs) -> BasicAgent`** — factory shortcut.
- **`@tool(description: str = None)`** — decorator attaching a tool description to a plain Python function.

---

### 1.3 Specialized Variants (`SmartAgent`, `CopilotAgent`, `MCPAgent`)

All three inherit directly from `Agent` and share the unified P1–P4 kwargs (`model_config`, `context_policy`, `context_profile`, `context_services`, `context_mode`, `vision`, `vision_model`, `reasoning_level`, `save_transcripts`, `custom_instructions`, `skill_roots`).

| Variant | Import & Defaults | Variant-Specific Constructor Args | Extra Methods & Return Types |
|---|---|---|---|
| `SmartAgent` | `from logicore import SmartAgent` (`tool_preset="smart"`, `max_iterations=40`) | Same core kwargs as `Agent` | `async reason(problem: str, session_id: str = None) -> str`, `status() -> Dict[str, Any]` |
| `CopilotAgent` | `from logicore import CopilotAgent` (`tool_preset="copilot"`, `tools: list \| bool = True`) | `capabilities: Any = None` | `async explain_code(code: str, language: str = None) -> str`, `async review_file(filepath: str) -> str`, `async write_code(description: str, language: str = "python") -> str`, `async fix_bug(code: str, error: str = None) -> str`, `async discuss(user_input: str) -> str` |
| `MCPAgent` | `from logicore import MCPAgent` (`max_iterations=40`, `session_timeout=3600`) | `session_timeout: int = 3600`, `mcp_config_path: str = None`, `mcp_config: Dict[str, Any] = None`, `deferred_tools: bool = False`, `tool_threshold: int = 15` | `async init_mcp_servers()`, `register_tool_deferred(schema: Dict[str, Any], preload: bool = False)`, `preload_tools(tool_names: List[str])`, `get_registry_stats() -> Dict[str, Any]`, `set_session_callbacks(on_session_created=None, on_session_destroyed=None)`, `destroy_session(session_id: str) -> bool`, `cleanup_stale_sessions() -> int`, `async list_mcp_tools_schema() -> List[Dict[str, Any]]`, `async export_mcp_config(filepath: str = "mcp_tools.json")`, `get_session_history(session_id: str) -> Optional[List[Dict[str, Any]]]`, `clear_session_history(session_id: str, keep_system: bool = True) -> bool` |

---

## 2. Tool Layer

### 2.1 `BaseTool` (ABC)

**Import:** `from logicore.tools.base import BaseTool, ToolResult, ToolContext, get_tool_context` (source: [base.py](../logicore/tools/base.py))

Analogous to LangChain's `BaseTool`, with **fail-closed safety metadata** driving approvals and parallel batching.

#### Required Class Attributes & Abstract Method

| Member | Type | Requirement |
|---|---|---|
| `name` | `str` | Unique tool name exposed to the LLM |
| `description` | `str` | Concise natural-language specification |
| `args_schema` | `Type[BaseModel]` | Pydantic v2 model defining accepted arguments & JSON Schema |
| `run(self, **kwargs) -> ToolResult` | `@abstractmethod` | Executes tool logic and returns a `ToolResult` |

#### Optional Safety & Metadata Overrides

| Method | Signature | Default (Fail-Closed) | Effect |
|---|---|---|---|
| `is_read_only` | `(self, args: Optional[Dict[str, Any]] = None) -> bool` | `False` | `True` signals zero side effects (may inspect `args`, e.g., `BashTool`) |
| `is_concurrency_safe` | `(self, args: Optional[Dict[str, Any]] = None) -> bool` | `False` | `True` allows `parallel_batcher` to run contiguous distinct calls concurrently |
| `is_destructive` | `(self, args: Optional[Dict[str, Any]] = None) -> bool` | `False` | `True` flags irreversible ops (e.g., `DeleteFileTool`) for higher risk / approval |
| `interrupt_behavior` | `(self) -> str` | `"block"` | `"cancel"` or `"block"` on user cancellation |
| `is_enabled` | `(self) -> bool` | `True` | Feature-gate a tool dynamically |
| `schema` *(property)* | `-> Dict[str, Any]` | Auto-generated OpenAI function schema using `args_schema.model_json_schema()` | Sent directly to providers |

#### Subclass Example (Using `ToolContext` + Parallel-Safe Flags)

```python
from pydantic import BaseModel, Field
from logicore.tools.base import BaseTool, ToolResult, get_tool_context

class TicketLookupArgs(BaseModel):
    ticket_id: str = Field(..., description="Support ticket identifier (e.g. SUP-104).")

class TicketLookupTool(BaseTool):
    name = "ticket_lookup"
    description = "Fetch read-only status for a support ticket."
    args_schema = TicketLookupArgs

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(self, ticket_id: str) -> ToolResult:
        ctx = get_tool_context()  # ToolContext | None (workspace_root, session_id, session_store, cap, ...)
        ws = ctx.workspace_root if ctx else None
        if not ticket_id.startswith("SUP-"):
            return ToolResult(
                success=False,
                error=f"Invalid ticket_id '{ticket_id}'. Expected format SUP-<number>.",
                error_category="validation",
                retryable=False,
            )
        return ToolResult(
            success=True,
            content=f"{ticket_id}: open (workspace={ws})",
            meta={"ticket_id": ticket_id, "status": "open"},
        )
```

---

### 2.2 `ToolResult(dict)`

**Import:** `from logicore.tools.base import ToolResult`

Dict subclass carrying both standard keys (`success`, `content`, `error`) and structured sidecars that flow straight into `ExperimentContextAdapter` without polluting `content` with JSON envelopes.

```python
ToolResult(
    success: bool,
    content: Any = None,
    error: str = None,
    *,
    meta: Optional[Dict[str, Any]] = None,
    capped: bool = False,
    images: Optional[List[Dict[str, Any]]] = None,
    **extra,  # e.g., error_category, retryable, should_rotate_credential
)
```

| Field / Property | Type | Description |
|---|---|---|
| `result["success"]` / `result.ok` | `bool` | Execution status |
| `result["content"]` | `Any` | Primary textual/structured output (omitted if `None`) |
| `result["error"]` | `Optional[str]` | Actionable error message for model self-repair (omitted if `None`) |
| `result.text` | `str` | Returns `str(content)`, else `str(error)`, else `""` |
| `result.meta` / `result["meta"]` | `Dict[str, Any]` | Sidecar metadata (e.g. `path`, `version`, `range`, `edit_span`, `artifacts`) |
| `result.capped` / `result["capped"]` | `bool` | `True` when output was truncated/spilled |
| `result.images` / `result["images"]` | `List[Dict[str, Any]]` | Image descriptors attached for multimodal vision routing |
| `to_dict()` | `-> Dict[str, Any]` | Plain `dict` copy |

---

### 2.3 `ToolContext`

**Import:** `from logicore.tools.base import ToolContext, set_tool_context, get_tool_context, reset_tool_context`

`@dataclass` bound per call via Python `contextvars` (safely copied onto parallel daemon threads).

| Field | Type | Default | Description |
|---|---|---|---|
| `session_id` | `str` | `"default"` | Active session ID |
| `workspace_root` | `Optional[str]` | `None` | Active workspace containment root |
| `cwd` | `Optional[str]` | `None` | Effective working directory |
| `os_info` | `Optional[Dict[str, Any]]` | `None` | Detected OS/shell metadata |
| `session_store` | `Any` | `None` | `SessionStore` (spill dir, attachments, transcript) |
| `file_tracker` | `Any` | `None` | `FileTracker` (versions, read ranges, eviction epochs) |
| `visual_memory` | `Any` | `None` | `VisualMemory` frame tracker |
| `cap` | `Optional[int]` | `None` | Per-call output character budget |
| `llm_factory` | `Any` | `None` | Thread-safe callable factory used by `write_file_chunked` |
| `extras` | `Dict[str, Any]` | `{}` | Extension bag (e.g., `cfg`, `working_state`, `turn_start_seq`) |

---

### 2.4 `ToolRegistry`

**Import:** `from logicore.tools.registry import ToolRegistry` (source: [registry.py](../logicore/tools/registry.py))

- `__init__(preset: Optional[str] = None, enabled_tools: Optional[List[str]] = None, disabled_tools: Optional[List[str]] = None)`
- `register_tool(tool: BaseTool) -> None`
- `get_tool(name: str) -> BaseTool`
- `execute_tool(tool_name: str, tool_args: Dict[str, Any]) -> ToolResult`
- `has_tool(name: str) -> bool`
- Properties: `schemas: List[Dict[str, Any]]`, `tool_names: List[str]`
- Built-in presets: `minimal`, `lightweight`, `webdev`, `chatbot`, `copilot`, `smart`, `full`.

---

## 3. Provider & Gateway Layer

### 3.1 `LLMProvider` (ABC) & `ProviderCapability`

**Import:** `from logicore.providers.base import LLMProvider, ProviderCapability` (source: [base.py](../logicore/providers/base.py))

`ProviderCapability(Enum)` values: `CHAT = "chat"`, `STREAMING = "streaming"`, `TOOLS = "tools"`, `VISION = "vision"`, `EMBEDDINGS = "embeddings"`, `JSON_MODE = "json_mode"`.

| Member | Signature / Type | Requirement |
|---|---|---|
| `provider_name` | `str = "unknown"` | Subclass identifier |
| `_capabilities` | `set[ProviderCapability]` | Default `{CHAT, STREAMING}`; override to declare `TOOLS`, `VISION`, etc. |
| `__init__` | `(self, model_name: str, api_key: Optional[str] = None, **kwargs)` | `@abstractmethod` |
| `get_model_name` | `(self) -> str` | `@abstractmethod` |
| `setup_model_profile` | `(self, model_config: Optional[Dict[str, Any]] = None) -> Any` | Attaches `ModelProfile` |
| `get_model_profile` | `(self) -> Optional[Any]` | Returns attached profile |
| `get_provider_id` | `(self) -> str` | Unique instance ID |
| `supports` | `(self, capability: ProviderCapability) -> bool` | Checks `_capabilities` |
| `get_capabilities` | `(self) -> set` | Returns declared capability set |
| `chat` | `async def chat(messages, tools=None, max_tokens=None, temperature=None, reasoning_effort=None, stop=None) -> Any` | Delegates to gateway |
| `chat_stream` | `async def chat_stream(messages, tools=None, on_token=None, on_event=None, max_tokens=None, temperature=None, reasoning_effort=None, stop=None) -> Any` | Delegates to gateway |
| `health_check` | `async def health_check() -> bool` | Lightweight check |
| `get_metadata` | `def get_metadata() -> Dict[str, Any]` | Monitoring metadata |

---

### 3.2 `register_provider()` & `create_provider()`

**Import:** `from logicore import create_provider, register_provider` (source: [factory.py](../logicore/providers/factory.py))

- `register_provider(name: str, provider_class: Type[LLMProvider]) -> None`
- `create_provider(provider_name: str, model: Optional[str] = None, api_key: Optional[str] = None, endpoint: Optional[str] = None, model_config: Optional[Dict] = None, base_url: Optional[str] = None, **kwargs) -> LLMProvider`

Built-in concrete providers in `logicore.providers`: `OllamaProvider`, `GroqProvider`, `GeminiProvider`, `AzureProvider`, `OpenAIProvider`, `CustomProvider`.

```python
from logicore import Agent, register_provider
from logicore.providers.base import LLMProvider, ProviderCapability

class MyLocalProvider(LLMProvider):
    provider_name = "my_local"
    _capabilities = {ProviderCapability.CHAT, ProviderCapability.STREAMING, ProviderCapability.TOOLS}

    def __init__(self, model_name: str, api_key: str = None, **kwargs):
        self.model_name = model_name
        self.api_key = api_key
        self.setup_model_profile(kwargs.get("model_config"))

    def get_model_name(self) -> str:
        return self.model_name

register_provider("my_local", MyLocalProvider)
# Use anywhere via Agent(provider="my_local", model="my-model-v1")
```

---

### 3.3 `ProviderGateway` (ABC) & `ResilientGateway`

**Import:** `from logicore.gateway.base import ProviderGateway, NormalizedMessage` and `from logicore.gateway.resilient import ResilientGateway`

| Class / Method | Signature | Returns |
|---|---|---|
| `ProviderGateway.__init__` | `(self, provider)` | — |
| `ProviderGateway.chat` *(abstract)* | `async def chat(messages: List[Dict[str, Any]], tools: Optional[List[Dict[str, Any]]] = None, max_tokens: Optional[int] = None, temperature: Optional[float] = None, reasoning_effort: Optional[str] = None, stop: Optional[List[str]] = None)` | `NormalizedMessage` |
| `ProviderGateway.chat_stream` *(abstract)* | `async def chat_stream(messages, tools=None, on_token: Optional[Callable[[str], None]] = None, on_event: Optional[Callable[[Dict[str, Any]], None]] = None, max_tokens=None, temperature=None, reasoning_effort=None, stop=None)` | `NormalizedMessage` |
| `ResilientGateway.__init__` | `(self, provider, availability: Optional[ModelAvailabilityService] = None, retry_policy: Optional[RetryPolicy] = None, enable_failover: bool = True, enable_stream_retry: bool = True, max_stream_retries: int = 3)` | Retries **only** transient transport errors; fails fast on HTTP `413`, context-length, and `IncompleteOutput` |

Error-classification helpers (`logicore.gateway.errors`):
- `extract_error_info(exc: BaseException) -> Tuple[Optional[int], str]`
- `is_truncated_reason(finish_reason: Optional[str]) -> bool`
- `is_safety_error(exc: BaseException) -> bool`
- `is_image_capability_error(exc: BaseException) -> bool`
- `classify_endpoint_error(exc: BaseException) -> str`

---

### 3.4 `NormalizedMessage`

Uniform return type across every provider gateway (source: [base.py](../logicore/gateway/base.py)).

```python
NormalizedMessage(
    role: str,
    content: str = "",
    tool_calls: List[Dict[str, Any]] = None,
    name: str = None,
    tool_call_id: str = None,
    extra: Dict[str, Any] = None,
    usage: Optional[Dict[str, Any]] = None,
    finish_reason: Optional[str] = None,
    reasoning: Optional[str] = None,
    reasoning_tokens: Optional[int] = None,
    thought_signature: Optional[bytes] = None,
    server_capped: bool = False,
)
```

- Property `is_truncated -> bool` (`True` if `server_capped` or truncated `finish_reason`).
- Method `to_dict() -> Dict[str, Any]`.

---

## 4. Streaming & SSE Layer

**Import:** `from logicore import StreamEventType, StreamEvent, StreamEmitter, AgentRunResult, as_sse, events_to_sse`

### 4.1 `StreamEventType` & `StreamEvent`

`StreamEventType(str, Enum)`: `RUN_START`, `RUN_STEP`, `MESSAGE_START`, `TOKEN`, `REASONING`, `TOOL_CALL_START`, `TOOL_CALL_CHUNK`, `TOOL_CALL_END`, `TOOL_OUTPUT`, `ERROR`, `USAGE`, `DONE`, `HEARTBEAT`, `RAW`.

`StreamEvent` fields: `type: StreamEventType`, `data: Dict[str, Any] = {}`, `session_id: Optional[str] = None`, `run_id: Optional[str] = None`, `seq: int = 0`, `timestamp: float`.
Methods: `create(type, data=None, *, session_id=None, run_id=None) -> StreamEvent`, `from_dict(d) -> StreamEvent`, `to_dict() -> Dict[str, Any]`, `to_json() -> str`, `to_sse() -> str`.

### 4.2 `StreamEmitter`

- `__init__(session_id: Optional[str] = None, run_id: Optional[str] = None)`
- `emit(event: Any) -> None` (sync-safe)
- `async emit_async(event: Any) -> None`
- `make(type: StreamEventType | str, data: Optional[Dict[str, Any]] = None) -> StreamEvent`
- `close() -> None`

### 4.3 `AgentRunResult` & SSE Helpers

- `AgentRunResult(emitter: StreamEmitter, task: asyncio.Task, agent: Any = None)`
  - Properties: `session_id: Optional[str]`, `run_id: Optional[str]`, `cancelled: bool`
  - Methods: `async stream_events() -> AsyncIterable[StreamEvent]`, `cancel() -> None`
- `async as_sse(source: AsyncIterable[StreamEvent], *, with_done: bool = True) -> AsyncIterable[str]`
- `events_to_sse(events: Iterable[StreamEvent], *, with_done: bool = True) -> Iterable[str]`

---

## 5. Execution Hooks & Permissions Layer

### 5.1 Hook Types & Enums

**Import:** `from logicore.runtime.hooks.types import HookPoint, HookAction, HookContext, HookResult, HookRegistration, HookError`

- **`HookPoint(Enum)`**: `BEFORE_MODEL`, `AFTER_MODEL`, `BEFORE_TOOL_SELECTION`, `AFTER_TOOL_SELECTION`, `BEFORE_TOOL_EXECUTION`, `AFTER_TOOL_EXECUTION`, `BEFORE_CONTEXT_COMPRESSION`, `AFTER_TURN`.
- **`HookAction(Enum)`**: `CONTINUE`, `MODIFY`, `SKIP`, `SYNTHESIZE`, `RETRY`, `ABORT`.
- **`HookContext`**: `hook_point: HookPoint`, `messages: List[Dict[str, Any]]`, `tools: List[Dict[str, Any]]`, `model_response: Optional[NormalizedMessage]`, `tool_calls: List[Dict[str, Any]]`, `tool_name: Optional[str]`, `tool_args: Optional[Dict[str, Any]]`, `tool_result: Optional[Any]`, `session_id: Optional[str]`, `turn_number: int`, `metadata: Dict[str, Any]`, `timestamp: datetime`.
- **`HookResult`**: `action: HookAction = CONTINUE`, `modified_messages`, `modified_tools`, `synthesized_response`, `modified_tool_calls`, `modified_tool_args`, `tool_result`, `skip_reason: Optional[str]`, `metadata: Dict[str, Any]`.
- **`HookError(hook_name: str, hook_point: HookPoint, original_error: Exception)`**.

### 5.2 `HookSystem`

**Import:** `from logicore.runtime.hooks.system import HookSystem`

- `__init__(fail_fast: bool = False)`
- `@hooks.register(hook_point: HookPoint, priority: int = 100, name: Optional[str] = None, description: str = "")`
- `add_hook(name, hook_point, hook_fn, priority=100, enabled=True, description="") -> None`
- `remove_hook(name, hook_point=None) -> bool`, `enable_hook(name, enabled=True) -> bool`
- `get_hooks(hook_point) -> List[HookRegistration]`, `get_all_hooks() -> Dict[HookPoint, List[HookRegistration]]`
- `async execute(hook_point, context) -> HookResult` (plus `execute_before_model`, `execute_after_model`, `execute_before_tool`, `execute_after_tool`)
- `get_stats() -> Dict[str, Dict[str, Any]]`, `reset_stats() -> None`

```python
from logicore.runtime.hooks.types import HookAction, HookContext, HookPoint, HookResult

@agent.chat_orchestrator.hooks.register(HookPoint.BEFORE_TOOL_EXECUTION, priority=10)
async def block_rm_rf(ctx: HookContext) -> HookResult:
    cmd = (ctx.tool_args or {}).get("command", "")
    if ctx.tool_name == "bash" and "rm -rf /" in cmd:
        return HookResult(action=HookAction.SKIP, skip_reason="Blocked destructive root delete.")
    return HookResult(action=HookAction.CONTINUE)
```

### 5.3 Permissions (`PermissionDecision`, `PermissionResult`)

**Import:** `from logicore.agent.permissions import PermissionDecision, PermissionResult`

- `PermissionDecision(Enum)`: `ALLOW = "allow"`, `ASK = "ask"`, `DENY = "deny"`.
- `PermissionResult`: `decision: PermissionDecision`, `reason: Optional[str] = None`, `updated_input: Optional[Dict[str, Any]] = None`.

---

## 6. Context, Three-Plane Memory & Config Layer

### 6.1 `ContextEngineAdapter`

**Import:** `from logicore.runtime.context.compat import ContextEngineAdapter`

Bridge between `ChatOrchestrator` and `ExperimentContextAdapter`:
`__init__(agent, legacy_engine=None, policy=None, mode: str = "experiment")`, `async prepare_messages(messages, session_id="default")`, `distill_tool_result(tool_name, result, reused, session_id="default")`, `force_compact(session_id="default") -> bool`, `sync_policy(policy: Any) -> None`, `memory_snapshot(session_id="default") -> Dict[str, Any]`, `get_session_context(session_id="default") -> Dict[str, Any]`, `record_usage(session_id, view_messages, actual_prompt_tokens) -> None`, `note_vision_event(session_id, action, **details) -> None`, `agent_vision_enabled() -> bool`.

### 6.2 `ContextManager`

**Import:** `from logicore.runtime.context.experiment.context.manager import ContextManager`

`__init__(cfg: Config, counter: TokenCounter, llm: Any, files: FileTracker, state: WorkingState, store: SessionStore, tool_schemas: List[Dict[str, Any]])`

Key methods: `add(msg)`, `add_tool_result(name, args, res: ToolResult, call_id=None)`, `build_view(ephemeral=None) -> List[Dict[str, Any]]`, `view_tokens(ephemeral=None) -> int`, `limits() -> Limits`, `mark_stale(key, version, edit_span=None) -> int`, `refresh_files()`, `repair(note="")`, `clear_old_outputs(target, keep_units, min_len=None, report=None) -> int`, `compact(keep_tokens, use_llm=True, report=None, force_cut_active=False) -> bool`, `emergency(lim, report=None)`, `maintain()`, `reset()`, `reset_all()`, `memory_snapshot() -> Dict[str, Any]`.

### 6.3 Memory Planes: `FileTracker`, `VisualMemory`, `WorkingState`, `SessionStore`

- **`FileTracker`** (`logicore.runtime.context.experiment.state.file_tracker`): `eviction_epoch(path_or_key) -> int`, `bump_eviction(path_or_key) -> int`, `get(path) -> Optional[FileRecord]`, `note_read(path, start, end, total, version) -> bool`, `note_write(path, version, lines, created, edit, read_range=None)`, `note_cleared(path_or_key)`, `refresh() -> List[Tuple[str, str]]`, `render(limit=12) -> str`, `to_dict()` / `from_dict(data)`.
- **`VisualMemory`** (`logicore.runtime.context.experiment.state.visual_memory`): `record_frame(source, step=0, path="", sha="", phash="", width=0, height=0, ...) -> Dict[str, Any]`, `record_action_effect(...) -> Tuple[int, bool]`, `repeated_failures(min_count=2) -> List[Dict[str, Any]]`, `lookup_frame_by_path_or_sha(path="", sha="") -> Optional[Dict[str, Any]]`, `keyframe_shas(budget, candidate_shas) -> Set[str]`, `render(max_frames=6, max_failed=4) -> str`.
- **`WorkingState`** (`logicore.runtime.context.experiment.state.working_state`): `set_goal_for_turn(raw_text) -> str`, `active_goal_text(limit=320) -> str`, `set_plan_milestones(plan_text) -> List[Dict[str, str]]`, `update_milestone(mark_id, status, evidence="") -> Optional[Dict[str, str]]`, `pending_milestones() -> List[Dict[str, str]]`, `record_step(step, tool, target, outcome, delta="")`, `recent_step_health(window=None) -> Dict[str, Any]`, `add_episodic(...)`, `add_url(...)`.
- **`SessionStore`** (`logicore.runtime.context.experiment.storage.session_store`): `spill_dir() -> str`, `attachments_dir() -> str`, `save_attachment(data: bytes, ext: str) -> str`, `attachment_data_url(desc) -> Optional[str]`, `append_transcript(record) -> int`, `read_transcript(start=1, limit=10) -> List[Dict[str, Any]]`, `search_transcript(query, role="all", max_hits=12, before_seq=None, skip_self_tools=True) -> List[Dict[str, Any]]`, `append_episodic(entries)`, `search_episodic(query, max_hits=10)`, `search_spills(query, max_hits=8)`, `save_snapshot(data)` / `load_snapshot()`.

### 6.4 `RuntimeConfig` & Sub-Configs

**Import:** `from logicore.runtime.config import RuntimeConfig, LoopDetectionConfig, ContextConfig, ToolConfig, RetryConfig`

- `RuntimeConfig`: `max_turns: int = 40`, `max_history_messages: int = 100`, `http_timeout_seconds: float = 20.0`, `debug: bool = False`, nested `loop_detection: LoopDetectionConfig`, `context: ContextConfig`, `tool: ToolConfig`, `retry: RetryConfig`, `telemetry: TelemetryConfig`, `reasoning: ReasoningConfig`, `planner: PlannerConfig`, `model_context_windows: Dict[str, int]`, `model_profile: Optional[Any]`.
- Methods: `RuntimeConfig.from_settings() -> RuntimeConfig`, `apply_model_profile(profile)`, `get_model_context_window(model_name, provider=None) -> int`, `get_compression_threshold_for_model(model_name, provider=None) -> int`, `to_dict() -> Dict[str, Any]`.


---

## 7. Loop Guard, Parallelism & Recovery Layer (P3)

| Class / Function | Module | Key Signature / Defaults |
|---|---|---|
| `SemanticLoopGuard` | `logicore.agent.semantic_loop_guard` | `__init__(*, warn_at=3, stop_at=5, read_default_lines=450, block_expiry_turns=8, workspace_root=None, file_tracker=None, working_state=None, session_store=None, history=None, tool_lookup=None)`; methods `prescreen_call(...) -> PrescreenResult`, `finalize_call_outcome(item, result, *, turn_id, step_number=0) -> FinalizeOutcome`, `terminal_trigger() -> Tuple[str, str, List[str]]`, `reset_for_turn()`, `reset_for_pivot()` |
| `TurnRecoveryController` | `logicore.agent.turn_recovery` | Dataclass: `max_steps=25`, `soft_steps=25`, `goal_checkpoint_interval=8`, `goal_stall_steps=8`, `max_loop_pivots=2`, `reasoning_retry_max=2`, `reasoning_retry_multiplier=4`, `default_num_predict=8192`, `num_ctx=128000`; methods `maybe_pre_step_ephemeral(state, *, available_tools=None) -> Optional[str]`, `check_same_response_parrot(content) -> bool`, `handle_incomplete_exception(exc, prompt_est) -> tuple[str, Optional[str]]`, `note_progress_after_batch(...) -> bool` |
| `PARALLEL_SAFE_READ_ONLY_TOOLS` | `logicore.agent.parallel_batcher` | `frozenset` of 18 read-only tools (`read_file`, `search_text`, `search_files`, `list_files`, `view_image`, `web_search`, `url_fetch`, `fetch_url`, `image_search`, `read_document`, `media_search`, `list_processes`, `get_process_info`, `get_process_output`, `tail_process_output`, `datetime`, `search_history`, `read_history`) |
| `is_parallel_safe` | `logicore.agent.parallel_batcher` | `(name: str, args: Any, *, tool_lookup=None, needs_approval: bool = False) -> bool` |
| `partition_call_batches` | `logicore.agent.parallel_batcher` | `(calls, *, tool_lookup=None, approval_checker=None) -> List[Tuple[bool, List[Dict[str, Any]]]]` |
| `execute_batch_parallel` | `logicore.agent.parallel_batcher` | `(items, run_one: Callable[[Any], Awaitable[Dict[str, Any]]], *, max_workers: int = 4, is_runnable=None) -> Dict[int, Dict[str, Any]]` |
| `compute_tool_caps` | `logicore.agent.parallel_batcher` | `(num_calls: int, *, prompt_limit=128000, max_tool_chars=24000, max_unit_ratio=0.18) -> Tuple[int, int]` |
| `is_read_only_bash` | `logicore.agent.shell_classifier` | `(command: str) -> bool` — POSIX + PowerShell + `cmd` read-only check |
| `canonical_path` | `logicore.agent.shell_classifier` | `(raw: Any, base_dir: Optional[str] = None) -> str` |
| `normalize_tool_calls` | `logicore.agent.tool_call_parser` | `(calls: Any) -> List[Dict[str, Any]]` |

---

## 8. Prompts & Modular Composition

**Import:** `from logicore.config.prompts import PROMPT_TEMPLATES, build_modular_prompt, build_runtime_env_block`

- `PROMPT_TEMPLATES` keys: `['minimal', 'default', 'general', 'engineer', 'copilot', 'research', 'coder', 'mcp']`.
- `build_runtime_env_block(workspace_root: Optional[str] = None, *, include_time: bool = False) -> str`
- `build_modular_prompt(template: str = "default", *, model_name: str = "Unknown Model", tools: Optional[list] = None, custom_instructions: str = "", workspace_root: Optional[str] = None, reasoning_level: str = "medium", plan_mode: bool = False, include_tools_list: bool = False, include_behavior_rules: Optional[bool] = None) -> str`

---

## 9. Skills & Document Handlers Layer

### 9.1 `Skill`, `SkillMetadata` & `Capability`

**Import:** `from logicore import Skill, SkillMetadata` and `from logicore.skills.base import Capability, CapabilityType`

- `CapabilityType(str, Enum)`: `SCRIPT`, `TOOL`, `MCP`, `WORKFLOW`, `TEMPLATE`.
- `Capability`: `name: str`, `cap_type: CapabilityType`, `description: str = ""`, `schema: Optional[Dict[str, Any]] = None`, `executor: Optional[Callable] = None`, `path: Optional[str] = None`, `language: str = "python"`, `complexity: str = "simple"`, `alternatives: List[str] = []`. Property: `is_registered: bool`.
- `SkillMetadata`: `name: str`, `description: str`, `version: str = "1.0.0"`, `author: str = ""`, `tags: List[str]`, `requires: List[str]`, `trigger: str = ""`, `cost_tier: str = "low"`, `min_framework_version: str = ""`, `conflicts_with: List[str]`, `extra: Dict[str, Any]`. Classmethod: `from_dict(data) -> SkillMetadata`; property `version_tuple -> tuple`; method `is_compatible_with(other_version: str) -> bool`.
- `Skill(metadata: SkillMetadata, instructions: str, system_prompt_addon: str = None, skill_dir: Path = None, examples: List[str] = None, templates: List[str] = None, validation_rules: List[str] = None, capabilities: List[Capability] = None)`.

### 9.2 `SkillLoader` & Installer Helpers

- `SkillLoader` (`logicore.skills.loader`): static methods `load(skill_dir, use_cache=True) -> Optional[Skill]`, `discover(skills_dir) -> List[Skill]`, `discover_workspace_skills(workspace_root) -> List[Skill]`, `load_skill_index(skills_dir, use_cache=True) -> List[SkillIndexEntry]`, `build_skill_index(skills_dir, output_path=None) -> str`, `resolve_dependencies(skills) -> tuple`, `clear_cache()`.
- `installer.py` (`logicore.skills.installer`):
  - `SkillBundle`: `source_url`, `skill_id`, `name`, `description`, `instructions`, `files: List[FetchedFile]`, `skipped: List[str]`, properties `artifact_count: int`, `total_bytes: int`.
  - `install_from_url(target_root: str | Path, url: str, *, overwrite: bool = False, session: Optional[requests.Session] = None) -> Dict[str, Any]`
  - `discover_skill_roots(workspace_root=None, extra_roots=None, *, include_defaults=True, include_user_home=True) -> List[str]`
  - `format_skills_prompt_lines(skills: Iterable[Dict[str, str]]) -> str` (JSON-quoted untrusted metadata framing)

### 9.3 `BaseDocumentHandler` (ABC)

**Import:** `from logicore.document.base import BaseDocumentHandler` and `from logicore.document.registry import DocumentHandlerRegistry`

| Member | Signature | Requirement |
|---|---|---|
| `__init__` | `(self, file_path: str)` | Stores target path |
| `load` | `(self) -> None` | `@abstractmethod` |
| `get_text` | `(self) -> str` | `@abstractmethod` |
| `get_metadata` | `(self) -> Dict[str, Any]` | `@abstractmethod` |
| `to_markdown` | `(self) -> str` | Optional override |
| `convert_to` | `(self, output_path: str) -> None` | Optional override |

`DocumentHandlerRegistry.get_handler(file_path: str) -> BaseDocumentHandler` maps `.pdf`, `.docx`, `.doc`, `.pptx`, `.ppt`, `.xlsx`, `.xls`, `.csv`, `.txt`, `.md`, `.py`, `.json`, `.xml`, `.html`, `.css`, `.js`, `.png`, `.jpg`, `.jpeg`, `.webp`.

---

## 10. Storage, Tasks, MCP & Notification Backends

### 10.1 Storage ABCs

| ABC | Module | Required Abstract Methods | Built-In Backends |
|---|---|---|---|
| `DatabaseBackend` | `logicore.storage.db.base` | `initialize()`, `close()`, `create_session(session_id, provider="", model="", description="")`, `session_exists(session_id) -> bool`, `save_messages(session_id, messages)`, `load_messages(session_id) -> Optional[List[Dict[str, Any]]]`, `update_session(...)`, `increment_revision(session_id) -> int`, `list_sessions(limit=50) -> List[Dict[str, Any]]`, `delete_session(session_id) -> bool`, `save_telemetry(...)`, `load_telemetry(session_id) -> Optional[Dict[str, Any]]`, `get_schema_version() -> int`, `set_schema_version(version)`, `add_pending_sync(session_id)`, `remove_pending_sync(session_id)`, `get_pending_syncs() -> List[str]` (+ optional `reload_schema()`) | `sqlite.py`, `postgres.py` |
| `MediaBackend` | `logicore.storage.media.base` | `initialize()`, `put(session_id, file_id, data: bytes, mime="application/octet-stream") -> MediaInfo`, `get(path: str) -> Optional[bytes]`, `delete(path: str) -> bool`, `exists(path: str) -> bool`, `get_path(session_id, file_id) -> Path` | `local.py`, `s3.py` |
| `SnapshotBackend` | `logicore.storage.snapshot.base` | `initialize()`, `save_snapshot(session_id, manifest: Dict[str, Any])`, `load_snapshot(session_id) -> Optional[Dict[str, Any]]`, `delete_snapshot(session_id) -> bool`, `snapshot_exists(session_id) -> bool`, `get_snapshot_path(session_id) -> Path` | `filesystem.py` |

### 10.2 `TaskLock` (ABC) & `TaskStore`

**Import:** `from logicore.tasks.store import TaskLock, TaskStore`

- `TaskLock(ABC)`: `acquire(timeout: float = 30.0) -> bool`, `release() -> None`.
- `TaskStore(base_dir: str, task_list_id: str = "default", use_file_locks: bool = False)`: `create(task) -> Task`, `get(task_id) -> Optional[Task]`, `update(task) -> Task`, `delete(task_id) -> bool`, `list_all()`, `list_by_status(status)`, `list_available()`, `list_blocked()`, `get_dependency_chain(task_id) -> List[str]`, `reset()`.

### 10.3 `MCPClientManager`

**Import:** `from logicore import MCPClientManager` (source: [client.py](../logicore/mcp/client.py))

- `__init__(config_path: str = "mcp.json", config: Dict[str, Any] = None)`
- `async load_config() -> Dict[str, Any]`
- `async connect_to_servers() -> None`
- `async get_tools() -> List[Dict[str, Any]]`
- `async execute_tool(tool_name: str, arguments: Dict[str, Any]) -> Any`
- `async cleanup() -> None`
