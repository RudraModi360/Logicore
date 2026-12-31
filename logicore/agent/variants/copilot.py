from typing import List, Dict, Any, Union, Optional
from logicore.agent.base import Agent
from logicore.agent.session import AgentSession
from logicore.providers.base import LLMProvider
from logicore.config.prompts import get_system_prompt, get_copilot_prompt


class CopilotAgent(Agent):
    """
    A specialized Agent optimized for coding tasks (Copilot-like experience).
    
    Features:
    - Pre-loaded with filesystem and execution tools
    - Coding-focused Claude-style system prompt
    - Convenience methods for code explanation and review
    
    Tool Loading Strategy:
    - Uses 'copilot' preset by default (~15 tools)
    - Includes: filesystem, execution, process management, git, web tools
    - Optimized for coding workflows
    """
    
    def __init__(
        self, 
        provider: Union[LLMProvider, str] = "ollama",
        model: str = None,
        api_key: str = None,
        endpoint: str = None,
        system_prompt: str = None,
        debug: bool = False,
        tools: list|bool = True,
        capabilities: Any = None,
        telemetry: bool = False,
        skills: list = None,
        workspace_root: str = None,
        tool_preset: str = "copilot",
        storage=None,
        model_config: Optional[Dict[str, Any]] = None,
        context_policy: Optional[Dict[str, Any]] = None,
        context_profile: Optional[str] = None,
        context_services: Optional[Dict[str, Any]] = None,
        context_mode: Optional[str] = None,
        vision: str = "auto",
        vision_model: Optional[Union[LLMProvider, str]] = None,
        reasoning_level: str = "medium",
        save_transcripts: bool = False,
        custom_instructions: str = "",
        skill_roots: Optional[List[str]] = None,
    ):
        # Use copilot-specific prompt if no custom message provided
        if not system_prompt:
            model_name = model or "Unknown Model"
            system_prompt = get_system_prompt(
                model_name,
                role="copilot",
                workspace_root=workspace_root,
                reasoning_level=reasoning_level,
                custom_instructions=custom_instructions,
            )

        # Respect explicit custom tool list over default "copilot" preset.
        effective_tools = None if tools is True else tools
        effective_preset = tool_preset if tools is True else None
        super().__init__(
            provider=provider,
            model=model,
            api_key=api_key,
            endpoint=endpoint,
            system_prompt=system_prompt,
            role="copilot",
            debug=debug,
            tools=effective_tools,
            telemetry=telemetry,
            skills=skills,
            workspace_root=workspace_root,
            tool_preset=effective_preset,
            storage=storage,
            model_config=model_config,
            context_policy=context_policy,
            context_profile=context_profile,
            context_services=context_services,
            context_mode=context_mode,
            vision=vision,
            vision_model=vision_model,
            reasoning_level=reasoning_level,
            save_transcripts=save_transcripts,
            custom_instructions=custom_instructions,
            skill_roots=skill_roots,
        )
        
    async def chat(self, user_input: Union[str, List[Dict[str, Any]]], session_id: str = None, **kwargs) -> str:
        """Coding-optimized chat."""
        return await super().chat(user_input, session_id=session_id, **kwargs)

    async def explain_code(self, code: str, language: str = None) -> str:
        """
        Convenience method to explain a piece of code.
        
        Args:
            code: The code to explain
            language: Optional language hint (e.g., 'python', 'javascript')
        """
        lang_tag = language or ""
        prompt = f"Please explain the following code concisely:\n\n```{lang_tag}\n{code}\n```"
        return await self.chat(prompt)

    async def review_file(self, filepath: str) -> str:
        """
        Convenience method to review a file for bugs and improvements.
        
        Args:
            filepath: Path to the file to review
        """
        prompt = f"Please review the file '{filepath}' for potential bugs, improvements, and security issues. Read the file first."
        return await self.chat(prompt)
    
    async def write_code(self, description: str, language: str = "python") -> str:
        """
        Convenience method to generate code based on a description.
        
        Args:
            description: What the code should do
            language: Target programming language
        """
        prompt = f"Write {language} code that: {description}"
        return await self.chat(prompt)
    
    async def fix_bug(self, code: str, error: str = None) -> str:
        """
        Convenience method to fix a bug in code.
        
        Args:
            code: The buggy code
            error: Optional error message or description of the issue
        """
        if error:
            prompt = f"Fix this bug. Error: {error}\n\nCode:\n```\n{code}\n```"
        else:
            prompt = f"Find and fix any bugs in this code:\n\n```\n{code}\n```"
        return await self.chat(prompt)

    async def discuss(self, user_input: str) -> str:
        """
        Conducts a general chat session (acting as a normal assistant).
        Uses a separate session ID 'general' to keep context separate from coding tasks.
        """
        session_id = "general"
        if session_id not in self.sessions:
            # Create session with General Agent prompt
            model_name = getattr(self.provider, "model_name", "Unknown")
            prompt = get_system_prompt(model_name, role="general", workspace_root=self.workspace_root)
            self.sessions[session_id] = AgentSession(session_id, prompt)
            
        return await self.chat(user_input, session_id=session_id)
