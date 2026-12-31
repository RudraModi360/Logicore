from typing import List, Dict, Any, Union, Optional
from logicore.agent.base import Agent
from logicore.agent.session import AgentSession
from logicore.providers.base import LLMProvider
from logicore.config.prompts import get_system_prompt


class CopilotAgent(Agent):
    """
    A specialized Agent optimized for coding tasks (Copilot-like experience).

    Uses the same minimal 7-argument core constructor as :class:`Agent`,
    sets ``role="copilot"``, and pre-loads the ``"copilot"`` tool preset.
    Chain fluent ``configure_*()`` and ``.use()`` methods for optional settings::

        agent = (
            CopilotAgent(provider="ollama", model="qwen3:8b")
            .configure_permissions(workspace_root="./repo")
            .configure_telemetry(debug=True)
            .use(storage)
        )
    """

    def __init__(
        self,
        provider: Union[LLMProvider, str] = "ollama",
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        endpoint: Optional[str] = None,
        system_prompt: Optional[str] = None,
        max_iterations: int = 40,
        model_config: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(
            provider=provider,
            model=model,
            api_key=api_key,
            endpoint=endpoint,
            system_prompt=system_prompt,
            max_iterations=max_iterations,
            model_config=model_config,
        )
        self.configure_prompt(role="copilot", system_prompt=system_prompt)
        self.configure_tools(tool_preset="copilot")

    async def chat(self, user_input: Union[str, List[Dict[str, Any]]], session_id: str = None, **kwargs) -> str:
        """Coding-optimized chat."""
        return await super().chat(user_input, session_id=session_id, **kwargs)

    async def explain_code(self, code: str, language: str = None) -> str:
        """Convenience method to explain a piece of code."""
        lang_tag = language or ""
        prompt = f"Please explain the following code concisely:\n\n```{lang_tag}\n{code}\n```"
        return await self.chat(prompt)

    async def review_file(self, filepath: str) -> str:
        """Convenience method to review a file for bugs and improvements."""
        prompt = f"Please review the file '{filepath}' for potential bugs, improvements, and security issues. Read the file first."
        return await self.chat(prompt)

    async def write_code(self, description: str, language: str = "python") -> str:
        """Convenience method to generate code based on a description."""
        prompt = f"Write {language} code that: {description}"
        return await self.chat(prompt)

    async def fix_bug(self, code: str, error: str = None) -> str:
        """Convenience method to fix a bug in code."""
        if error:
            prompt = f"Fix this bug. Error: {error}\n\nCode:\n```\n{code}\n```"
        else:
            prompt = f"Find and fix any bugs in this code:\n\n```\n{code}\n```"
        return await self.chat(prompt)

    async def discuss(self, user_input: str) -> str:
        """Conduct a general chat session separate from coding tasks."""
        session_id = "general"
        if session_id not in self.sessions:
            model_name = getattr(self.provider, "model_name", "Unknown")
            prompt = get_system_prompt(model_name, role="general", workspace_root=self.workspace_root)
            self.sessions[session_id] = AgentSession(session_id, prompt)

        return await self.chat(user_input, session_id=session_id)
