from typing import Dict, Any, Union, Optional
from logicore.providers.base import LLMProvider
from logicore.agent.base import Agent
from logicore.config.prompts import get_smart_agent_solo_prompt
import logging

logger = logging.getLogger(__name__)


class SmartAgent(Agent):
    """
    A versatile AI Agent optimized for complex reasoning tasks.

    Uses the same minimal 7-argument core constructor as :class:`Agent` and
    pre-loads the ``"smart"`` tool preset. Chain fluent ``configure_*()`` and
    ``.use()`` methods for optional telemetry, permissions, context, skills,
    storage, or persistent memory::

        agent = (
            SmartAgent(provider="ollama", model="qwen3:8b")
            .configure_permissions(workspace_root="./repo")
            .configure_telemetry(telemetry=True, debug=True)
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
        self.configure_tools(tool_preset="smart")

        if not system_prompt:
            self._update_system_message()

    def _update_system_message(self):
        """Set the solo reasoning system prompt for this agent, including skills."""
        model_name = getattr(self.provider, "model_name", "Unknown")
        tools_for_prompt = self.internal_tools if hasattr(self, "internal_tools") else []

        base_prompt = get_smart_agent_solo_prompt(
            model_name=model_name,
            tools=tools_for_prompt,
            workspace_root=self.workspace_root,
            custom_instructions=getattr(self, "_custom_instructions", ""),
        )

        self._custom_system_message = base_prompt
        self.default_system_message = base_prompt

        if self.skills:
            self._rebuild_system_prompt_with_tools()

    def configure_prompt(
        self,
        *,
        role: Optional[str] = None,
        custom_instructions: Optional[str] = None,
        system_prompt: Optional[str] = None,
    ) -> "SmartAgent":
        super().configure_prompt(
            role=role,
            custom_instructions=custom_instructions,
            system_prompt=system_prompt,
        )
        if system_prompt is None:
            self._update_system_message()
        return self

    def configure_permissions(
        self,
        *,
        approval_timeout: Optional[float] = 120.0,
        allow_tools: Optional[set] = None,
        workspace_root: Optional[str] = None,
    ) -> "SmartAgent":
        super().configure_permissions(
            approval_timeout=approval_timeout,
            allow_tools=allow_tools,
            workspace_root=workspace_root,
        )
        if workspace_root is not None:
            self._update_system_message()
        return self

    async def reason(self, problem: str, session_id: str = None) -> str:
        """Explicitly request step-by-step reasoning for a problem."""
        prompt = f"""Please think through this problem step by step using the 'think' tool:

{problem}

After reasoning, provide your conclusion and solution."""

        return await self.chat(prompt, session_id)

    def status(self) -> Dict[str, Any]:
        """Get current agent status."""
        return {
            "model": getattr(self.provider, "model_name", "Unknown"),
            "tools_loaded": len(self.internal_tools),
            "sessions_active": len(self.sessions),
        }
