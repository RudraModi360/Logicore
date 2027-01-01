__version__ = "3.0.1"

from .agent.base import Agent
from .agent.plugin import AgentPlugin
from .agent.tool_executor import ToolExecutor
from .agent.chat_orchestrator import ChatOrchestrator
from .agent.input_enricher import InputEnricher
from .agent.variants.copilot import CopilotAgent
from .agent.variants.mcp import MCPAgent
from .agent.variants.smart import SmartAgent
from .agent.variants.basic import BasicAgent, create_agent, tool
from .providers.base import LLMProvider
from .providers.factory import create_provider, register_provider
from .mcp.client import MCPClientManager
from .telemetry.tracker import TelemetryTracker
from .gateway.gateway import ProviderGateway
from .skills import Skill, SkillMetadata, SkillLoader, SkillIndexEntry
from .stream.events import StreamEvent, StreamEventType
from .stream.emitter import StreamEmitter
from .stream.result import AgentRunResult
from .stream.sse import as_sse, events_to_sse, SSE_DONE

_LAZY_PROVIDER_EXPORTS = {
    "OpenAIProvider": ".providers.openai_provider",
    "OllamaProvider": ".providers.ollama_provider",
    "GroqProvider": ".providers.groq_provider",
    "GeminiProvider": ".providers.gemini_provider",
    "AzureProvider": ".providers.azure_provider",
    "CustomProvider": ".providers.custom_provider",
}


def __getattr__(name: str):
    module_path = _LAZY_PROVIDER_EXPORTS.get(name)
    if module_path is not None:
        import importlib
        mod = importlib.import_module(module_path, __name__)
        val = getattr(mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    # Core Agent
    "Agent",
    "AgentPlugin",
    "ToolExecutor",
    "ChatOrchestrator",
    "InputEnricher",
    "CopilotAgent",
    "MCPAgent",
    "SmartAgent",
    "BasicAgent",
    "create_agent",
    "tool",
    # Providers
    "OpenAIProvider",
    "OllamaProvider",
    "GroqProvider",
    "GeminiProvider",
    "AzureProvider",
    "CustomProvider",
    "LLMProvider",
    "create_provider",
    "register_provider",
    # Infrastructure
    "MCPClientManager",
    "TelemetryTracker",
    "ProviderGateway",
    # Skills
    "Skill",
    "SkillMetadata",
    "SkillLoader",
    "SkillIndexEntry",
    # Streaming
    "StreamEvent",
    "StreamEventType",
    "StreamEmitter",
    "AgentRunResult",
    "as_sse",
    "events_to_sse",
    "SSE_DONE",
]
