import logging
import ollama
from typing import Optional, Dict, Any

logger = logging.getLogger(__name__)
from .base import LLMProvider, ProviderCapability
from logicore.providers.utils import extract_openai_capabilities


class OllamaProvider(LLMProvider):
    """Thin Ollama SDK wrapper — config + client only.
    
    All message formatting, SDK calls, and response normalization
    are handled by OllamaGateway in gateway.py.
    """
    provider_name = "ollama"
    _capabilities = {
        ProviderCapability.CHAT,
        ProviderCapability.STREAMING,
        ProviderCapability.TOOLS,
        ProviderCapability.JSON_MODE,
    }

    def __init__(self, model_name: str, api_key: Optional[str] = None, endpoint: Optional[str] = None,
                 model_config: Optional[Dict[str, Any]] = None, **kwargs):
        self.model_name = model_name
        self.endpoint = endpoint
        # Pop capability declarations so they never reach the httpx-backed
        # ollama.Client constructor as unknown arguments.
        caps, kwargs = extract_openai_capabilities(kwargs, model_config)
        self.supports_keep_alive = caps.get("supports_keep_alive", True)
        if endpoint:
            kwargs["host"] = endpoint
        # Bound requests/streams — previously no timeout, so a stalled local
        # Ollama server could hang the agent forever. (ollama.Client forwards
        # kwargs to httpx.)
        kwargs.setdefault("timeout", 180.0)
        self.client = ollama.Client(**kwargs)
        if isinstance(caps.get("supports_vision"), bool):
            self.supports_vision = caps["supports_vision"]
        else:
            self.supports_vision = self._discover_supports_vision()
        explicit_context = (
            model_config.get("context_length")
            if isinstance(model_config, dict)
            else None
        )
        if isinstance(explicit_context, int) and explicit_context > 0:
            self.context_window = explicit_context
            self.context_window_source = "config"
        else:
            self.context_window = self._discover_context_window()
            self.context_window_source = "ollama_ps" if self.context_window else "profile"
        self.setup_model_profile(model_config)

    def _discover_supports_vision(self) -> bool:
        """Detect vision capability from Ollama's model metadata (``/api/show``)."""
        try:
            info = self.client.show(self.model_name)
        except Exception:
            return False
        raw_caps = info.get("capabilities") if isinstance(info, dict) else getattr(info, "capabilities", None)
        if isinstance(raw_caps, (list, tuple, set)):
            return any(str(c).strip().lower() == "vision" for c in raw_caps)
        return False

    def _discover_context_window(self) -> Optional[int]:
        """Read the loaded model's context limit from Ollama when available."""
        try:
            response = self.client.ps()
        except Exception:
            return None

        models = response.get("models", []) if isinstance(response, dict) else getattr(response, "models", [])
        for model in models or []:
            name = model.get("model") if isinstance(model, dict) else getattr(model, "model", None)
            if name != self.model_name:
                continue
            context_length = (
                model.get("context_length")
                if isinstance(model, dict)
                else getattr(model, "context_length", None)
            )
            if isinstance(context_length, int) and context_length > 0:
                logger.info("[Ollama] Model: %s | Context: %d", name, context_length)
                return context_length
        return None

    def get_context_window(self) -> Optional[int]:
        """Return the effective Ollama context window used for requests."""
        return getattr(self, "context_window", None)

    def get_model_name(self) -> str:
        return self.model_name

    def pull_model(self) -> bool:
        """Pulls the model if it's not already present locally."""
        try:
            local_models = self.client.list()
            model_exists = any(
                m['name'] == self.model_name or m['name'].startswith(f"{self.model_name}:")
                for m in local_models.get('models', [])
            )
            if not model_exists:
                logger.info("[Ollama] Pulling model: %s...", self.model_name)
                self.client.pull(self.model_name)
                return True
            return False
        except Exception as e:
            logger.error("[Ollama] Error pulling model %s: %s", self.model_name, e)
            return False
