"""
BasicAgent - A Generic, Customizable Agent Wrapper

This is the simplest way to create an AI agent with logicore.
Users can configure their own:
- LLM provider and model
- Custom tools
- Agent name and description
- System prompt

Similar to popular frameworks like LangChain, CrewAI, etc.

Example Usage:
    from logicore import BasicAgent
    import ast

    # Define custom tools as functions
    def calculator(expression: str) -> str:
        '''Calculate a math expression safely.'''
        import operator
        ops = {
            operator.add: '+', operator.sub: '-', operator.mul: '*',
            operator.truediv: '/', operator.floordiv: '//', operator.mod: '%',
            operator.pow: '**'
        }
        # Safe evaluation using ast.literal_eval for numbers only
        try:
            tree = ast.parse(expression, mode='eval')
            return str(eval(compile(tree, '<calc>', 'eval'), {"__builtins__": {}}, {}))
        except Exception:
            return f"Error: Cannot evaluate '{expression}' safely"

    def get_weather(city: str) -> str:
        '''Get weather for a city.'''
        return f"Weather in {city}: 25C, Sunny"
    
    # Create agent
    agent = BasicAgent(
        name="MyAssistant",
        description="A helpful assistant that can calculate and check weather",
        provider="ollama",
        model="llama3.2:3b",
        tools=[calculator, get_weather]
    )
    
    # Use it
    response = await agent.chat("What is 15 * 4?")
"""

import asyncio
from typing import List, Dict, Any, Union, Callable, Optional
from datetime import datetime
from logicore.agent.base import Agent
from logicore.tools.base import BaseTool, ToolResult


class BasicAgent:
    """
    A generic, customizable agent wrapper for the Logicore framework.
    
    This is the simplest way to create an AI agent. Just provide:
    - name: Your agent's name
    - description: What your agent does
    - provider: LLM provider (ollama, groq, gemini)
    - model: Model name
    - tools: List of functions or BaseTool instances
    
    The agent will automatically:
    - Convert functions to tools with proper schemas
    - Handle tool execution
    - Manage conversation context
    - Stream responses (if callback provided)
    
    Example:
        agent = BasicAgent(
            name="Calculator",
            description="A math helper",
            tools=[my_calc_function],
            provider="ollama",
            model="llama3.2:3b"
        )
        
        response = await agent.chat("What is 10 + 5?")
    """
    
    def __init__(
        self,
        name: str = "Assistant",
        description: str = "A helpful AI assistant",
        provider: str = "ollama",
        model: str = None,
        api_key: str = None,
        endpoint: str = None,
        tools: List[Union[Callable, BaseTool]] = None,
        system_prompt: str = None,
        debug: bool = False,
        telemetry: bool = False,
        max_iterations: int = 20,
        skills: list = None,
        workspace_root: str = None,
        tool_preset: str = None,
        storage=None,
        memory=None,
        model_config: Optional[Dict[str, Any]] = None,
        context_policy: Optional[Dict[str, Any]] = None,
        context_profile: Optional[str] = None,
        context_services: Optional[Dict[str, Any]] = None,
        context_mode: Optional[str] = None,
        vision: str = "auto",
        vision_model: Optional[Any] = None,
        reasoning_level: str = "medium",
        save_transcripts: bool = False,
        custom_instructions: str = "",
        skill_roots: Optional[List[str]] = None,
        **kwargs
    ):
        """
        Create a new BasicAgent.
        
        Args:
            name: Name of the agent (e.g., "ResearchBot", "CodeHelper")
            description: What this agent does (used in system prompt)
            provider: LLM provider - "ollama", "groq", or "gemini"
            model: Model name (provider-specific)
            api_key: API key for cloud providers (groq, gemini)
            endpoint: Custom endpoint URL for providers with custom endpoints
            tools: List of tools - can be functions or BaseTool instances
            system_prompt: Custom system prompt (optional, auto-generated if not provided)
            debug: Enable debug logging
            max_iterations: Maximum tool call iterations per chat
            tool_preset: Tool preset to use ("lightweight", "minimal", "webdev", "smart", "copilot", "full")
                         If provided, loads preset tools IN ADDITION to custom tools.
        """
        self.name = name
        self.description = description
        self.provider_name = provider
        self.model_name = model
        self.debug = debug
        self.custom_tools = tools or []
        self.custom_system_prompt = system_prompt
        self._custom_instructions = custom_instructions or ""
        self._workspace_root = workspace_root

        # Create the underlying agent.
        # When no tools are provided, default to "chatbot" preset
        # (web_search + datetime + plan + task + skills) — ideal for
        # general-purpose QA / chatbot use cases.
        # When custom tools are provided, pass [] to Agent so Agent doesn't
        # double-register callables that _register_tools() registers below.
        if tools:
            agent_tools = []
            agent_preset = None
        else:
            agent_tools = []
            agent_preset = tool_preset or "chatbot"

        self._agent = Agent(
            provider=provider,
            model=model,
            api_key=api_key,
            endpoint=endpoint,
            system_prompt=system_prompt or "",
            debug=debug,
            telemetry=telemetry,
            max_iterations=max_iterations,
            tools=agent_tools,
            skills=skills,
            workspace_root=workspace_root,
            tool_preset=agent_preset,
            storage=storage,
            memory=memory,
            model_config=model_config,
            context_policy=context_policy,
            context_profile=context_profile,
            context_services=context_services,
            context_mode=context_mode,
            vision=vision,
            vision_model=vision_model,
            reasoning_level=reasoning_level,
            save_transcripts=save_transcripts,
            custom_instructions=self._custom_instructions,
            skill_roots=skill_roots,
        )
        
        # Register custom tools first (needed for tool descriptions in system prompt)
        self._register_tools()
        
        # Build system prompt (now that tools are registered)
        if system_prompt:
            self._system_prompt = system_prompt
        else:
            self._system_prompt = self._build_system_prompt()
        
        # Update agent with final system prompt
        self._agent.default_system_message = self._system_prompt
        # Persistent memory: this overwrite must not drop the frozen index
        # section attached during Agent.__init__ (memory= kwarg).
        _mem_index = getattr(self._agent, "_persistent_memory_index", None)
        if _mem_index and _mem_index not in self._agent.default_system_message:
            self._agent.default_system_message = (
                self._agent.default_system_message.rstrip() + "\n\n" + _mem_index
            )
        
        # Enable tool support if we have tools
        if self.custom_tools or self._agent.supports_tools:
            self._agent.supports_tools = True
    
    def _build_system_prompt(self) -> str:
        """Build a lean, OS-agnostic system prompt from agent name, description, and tools."""
        from logicore.config.prompts import (
            _get_task_tracking_section,
            build_runtime_env_block,
        )
        tool_descriptions = self._get_tool_descriptions()
        task_section = _get_task_tracking_section()
        parts = [
            f"You are {self.name}, a custom AI assistant built with the Logicore Framework.",
            f"## Role\n{self.description}\nUse your available tools directly instead of guessing, verify results before concluding, and stay concise.",
            tool_descriptions,
            task_section,
        ]
        if self._custom_instructions and self._custom_instructions.strip():
            parts.append(f"## Custom Instructions\n{self._custom_instructions.strip()}")
        parts.append(build_runtime_env_block(workspace_root=self._workspace_root))
        return "\n\n".join(p for p in parts if p)
    
    def _get_tool_descriptions(self) -> str:
        """Get formatted descriptions of all tools with full parameter schema."""
        if not self.custom_tools:
            return "You have no tools available. Respond using your knowledge only."
        
        from logicore.config.prompts import _format_tools
        
        # Use schemas from already-registered tools (internal_tools)
        tool_schemas = [t for t in self._agent.internal_tools]
        
        # Also include any BaseTool instances not yet registered
        for tool in self.custom_tools:
            if isinstance(tool, BaseTool):
                # Check if not already registered
                registered_names = {t.get("function", {}).get("name") for t in tool_schemas}
                if tool.name not in registered_names:
                    tool_schemas.append(tool.schema)
        
        return _format_tools(tool_schemas)
    
    def _register_tools(self):
        """Register all custom tools with the agent (deduplicated)."""
        registered_names = {
            t.get("function", {}).get("name")
            for t in self._agent.internal_tools
            if isinstance(t, dict)
        }
        for tool in self.custom_tools:
            if isinstance(tool, BaseTool):
                if tool.name in registered_names:
                    continue
                self._agent.internal_tools.append(tool.schema)
                self._agent.tool_executor.register_custom_tool(
                    tool.name,
                    tool.run,
                    description=tool.description,
                    schema=tool.schema,
                    is_read_only=tool.is_read_only(),
                    is_destructive=tool.is_destructive(),
                )
                registered_names.add(tool.name)
            elif callable(tool):
                fn_name = getattr(tool, "__name__", None)
                if fn_name and fn_name in registered_names:
                    continue
                self._agent.register_tool_from_function(tool)
                if fn_name:
                    registered_names.add(fn_name)
            elif isinstance(tool, str):
                if tool in registered_names:
                    continue
                self._agent._register_tool_by_name(tool)
                registered_names.add(tool)
    
    # --- Public API ---
    
    async def chat(self, message: Union[str, List[Dict[str, Any]]], session_id: str = None, **kwargs) -> str:
        """
        Send a message and get a response.
        
        Args:
            message: The user's message (str or list with multimodal content)
            session_id: Session ID for conversation context (reuses the "default" session if None)
            
        Returns:
            The agent's response
        """
        return await self._agent.chat(message, session_id=session_id, **kwargs)
    
    async def stream_run(self, message: Union[str, List[Dict[str, Any]]], session_id: str = None, **kwargs) -> "AgentRunResult":
        """
        Start a streaming run and return an ``AgentRunResult``.

        See :meth:`logicore.agent.base.Agent.stream_run` for the event model.
        """
        return await self._agent.stream_run(message, session_id=session_id, **kwargs)

    async def astream(self, message: Union[str, List[Dict[str, Any]]], session_id: str = None, **kwargs) -> "AgentRunResult":
        """Preferred alias for :meth:`stream_run` returning an ``AgentRunResult``."""
        return await self._agent.astream(message, session_id=session_id, **kwargs)

    async def stream(self, message: Union[str, List[Dict[str, Any]]], session_id: str = None, **kwargs):
        """Async generator yielding :class:`StreamEvent` objects for a run."""
        async for ev in self._agent.stream(message, session_id=session_id, **kwargs):
            yield ev

    def cancel_run(self, run) -> None:
        """Cancel an in-flight streaming run."""
        self._agent.cancel_run(run)

    def stream_sync(self, message: Union[str, List[Dict[str, Any]]], session_id: str = None, on_event: Callable = None, on_token: Callable = None, **kwargs) -> str:
        """
        Synchronous streaming — no server or async framework required.

        See :meth:`logicore.agent.base.Agent.stream_sync`. Each event is passed
        to ``on_event`` as it arrives.  ``on_token`` is a convenience shortcut
        that receives only text token deltas.
        """
        return self._agent.stream_sync(message, session_id=session_id, on_event=on_event, on_token=on_token, **kwargs)

    def chat_sync(self, message: str, session_id: str = None) -> str:
        """
        Synchronous version of chat.
        
        Args:
            message: The user's message
            session_id: Session ID for conversation context (reuses the "default" session if None)
            
        Returns:
            The agent's response
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.chat(message, session_id=session_id))
        raise RuntimeError(
            "chat_sync() cannot be called from within a running event loop. "
            "Use `await agent.chat(...)` instead."
        )
    
    def set_callbacks(
        self,
        on_tool_start: Callable[[str, str, dict], None] = None,
        on_tool_end: Callable[[str, str, Any], None] = None,
        on_final_message: Callable[[str, str], None] = None
    ):
        """
        Set callbacks for tool and final-message events.
        
        Args:
            on_tool_start: Called when a tool starts (session_id, name, args)
            on_tool_end: Called when a tool ends (session_id, name, result)
            on_final_message: Called when response is complete (session_id, content)
        """
        self._agent.set_callbacks(
            on_tool_start=on_tool_start,
            on_tool_end=on_tool_end,
            on_final_message=on_final_message
        )
    
    def add_tool(self, tool: Union[Callable, BaseTool]):
        """
        Add a new tool to the agent.

        Args:
            tool: A function or BaseTool instance
        """
        self.custom_tools.append(tool)
        if isinstance(tool, BaseTool):
            self._agent.internal_tools.append(tool.schema)
            self._agent.tool_executor.register_custom_tool(tool.name, tool.run)
        else:
            # Use base Agent's register_tool_from_function (no duplication)
            self._agent.register_tool_from_function(tool)
    
    def add_tools(self, tools: List[Union[Callable, BaseTool]]):
        """Add multiple tools at once."""
        for tool in tools:
            self.add_tool(tool)
    
    async def get_all_tools(self) -> List[Dict[str, Any]]:
        """
        Get all available tools (internal + MCP).
        
        Returns:
            List of tool schemas with function definition and parameters
        """
        return await self._agent.get_all_tools()
    
    def clear_history(self, session_id: str = "default"):
        """Clear conversation history for a session."""
        self._agent.clear_session(session_id)
    
    def get_session(self, session_id: str = "default"):
        """Get conversation session."""
        return self._agent.get_session(session_id)
    
    @property
    def agent(self) -> Agent:
        """Underlying :class:`Agent` instance."""
        return self._agent

    @property
    def tools(self) -> List[str]:
        """Get list of registered tool names."""
        return [t.get("function", {}).get("name") for t in self._agent.internal_tools]
    
    @property
    def system_prompt(self) -> str:
        """Get the current system prompt."""
        return self._system_prompt
    
    @property
    def telemetry(self) -> Dict[str, Any]:
        """
        Get telemetry summary for the agent's sessions.
        
        Returns:
            Dictionary with token usage, performance metrics, and context info.
        """
        return self._agent.telemetry

    @property
    def model_profile(self):
        """Resolved ModelProfile (context window, tier, masking/compression ratios)."""
        return self._agent.model_profile

    @property
    def model_config(self):
        """Raw model_config dict passed at construction (may be None)."""
        return self._agent.model_config

    @property
    def runtime_config(self):
        """RuntimeConfig with the resolved model profile applied."""
        return self._agent.runtime_config

    async def cleanup(self):
        """Cleanup resources."""
        await self._agent.cleanup()

    def use(self, plugin):
        """Attach a plugin (e.g. PersistentMemory) to the underlying agent; fluent."""
        self._agent.use(plugin)
        if getattr(plugin, "_is_persistent_memory", False):
            self._memory = plugin
        return self

    def unuse(self, plugin):
        """Detach a plugin from the underlying agent; fluent."""
        self._agent.unuse(plugin)
        if getattr(self, "_memory", None) is plugin:
            self._memory = None
        return self

    @property
    def memory(self):
        """The attached PersistentMemory plugin, if any."""
        return getattr(self, "_memory", None) or getattr(self._agent, "_memory", None)
    
    def load_skill(self, skill):
        """Load a single skill into the agent."""
        self._agent.load_skill(skill)

    def load_skills(self, skills: list):
        """Load multiple skills by name or Skill objects."""
        self._agent.load_skills(skills)

    @property
    def loaded_skills(self) -> list:
        """Get list of loaded skill names."""
        return [s.name for s in self._agent.skills]

    def __repr__(self):
        return f"BasicAgent(name='{self.name}', provider='{self.provider_name}', tools={self.tools})"


# --- Convenience Functions ---

def create_agent(
    name: str = "Assistant",
    description: str = "A helpful AI assistant",
    tools: List[Callable] = None,
    provider: str = "ollama",
    model: str = None,
    api_key: str = None,
    **kwargs
) -> BasicAgent:
    """
    Quick way to create a BasicAgent.
    
    Example:
        agent = create_agent(
            name="MathBot",
            description="Helps with math",
            tools=[add, subtract, multiply],
            provider="ollama",
            model="llama3.2:3b"
        )
    """
    return BasicAgent(
        name=name,
        description=description,
        tools=tools,
        provider=provider,
        model=model,
        api_key=api_key,
        **kwargs
    )


def tool(description: str = None):
    """
    Decorator to mark a function as a tool with a description.

    Example:
        @tool("Calculate a math expression")
        def calculator(expression: str) -> str:
            import ast
            return str(ast.literal_eval(expression))
    """
    def decorator(func: Callable) -> Callable:
        if description:
            func.__doc__ = description
        func._is_tool = True
        return func
    return decorator
