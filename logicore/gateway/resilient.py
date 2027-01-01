"""
Resilient gateway wrapper with automatic retry, failover, and health tracking.
"""

from typing import List, Dict, Any, Optional, Callable, TYPE_CHECKING
import asyncio
import logging

from .base import ProviderGateway, NormalizedMessage, _dispatch_token, _dispatch_event

if TYPE_CHECKING:
    from .availability import ModelAvailabilityService
    from .policies import RetryPolicy

logger = logging.getLogger(__name__)


def get_gateway_for_provider(provider) -> ProviderGateway:
    """Get the appropriate gateway for a provider instance."""
    from .openai_gateway import OpenAIGateway
    from .gemini_gateway import GeminiGateway
    from .azure_gateway import AzureGateway
    from .ollama_gateway import OllamaGateway

    provider_name = getattr(provider, "provider_name", "unknown").lower()

    from logicore.providers.factory import (
        _COMPATIBLE_DEFAULT_ENDPOINTS,
        _OPENAI_COMPATIBLE_ALIASES,
    )

    GATEWAY_MAP = {
        "openai": OpenAIGateway,
        "groq": OpenAIGateway,
        "custom": OpenAIGateway,
        "gemini": GeminiGateway,
        "azure": AzureGateway,
        "ollama": OllamaGateway,
    }
    for _alias in _OPENAI_COMPATIBLE_ALIASES:
        GATEWAY_MAP[_alias] = OpenAIGateway
    for _alias in _COMPATIBLE_DEFAULT_ENDPOINTS:
        GATEWAY_MAP[_alias] = OpenAIGateway

    gateway_class = GATEWAY_MAP.get(provider_name)
    if gateway_class is None:
        # Unknown names fall back to the OpenAI-compatible gateway, but say
        # so loudly instead of silently guessing a wire format.
        logger.warning(
            "[gateway] unknown provider_name=%r; falling back to OpenAI-compatible "
            "gateway. Register an explicit mapping if this provider is not "
            "OpenAI-compatible.",
            provider_name,
        )
        gateway_class = OpenAIGateway
    return gateway_class(provider)


class ResilientGateway(ProviderGateway):
    """
    Gateway wrapper that adds resilient features:
    - Automatic retry with exponential backoff
    - Provider health tracking via ModelAvailabilityService
    - Automatic failover to fallback providers
    - Mid-stream retry for streaming failures (configurable)
    """

    def __init__(
        self,
        provider,
        availability: Optional["ModelAvailabilityService"] = None,
        retry_policy: Optional["RetryPolicy"] = None,
        enable_failover: bool = True,
        enable_stream_retry: bool = True,
        max_stream_retries: int = 3,
    ):
        super().__init__(provider)
        self.availability = availability
        self.enable_failover = enable_failover
        self.enable_stream_retry = enable_stream_retry
        self.max_stream_retries = max_stream_retries

        from .policies import DEFAULT_RETRY_POLICY
        self.retry_policy = retry_policy or DEFAULT_RETRY_POLICY

        self._inner_gateway = get_gateway_for_provider(provider)

        self._current_provider = provider
        self._current_provider_id = getattr(provider, 'get_provider_id', lambda: 'default')()

    def _get_provider_id(self, provider) -> str:
        if hasattr(provider, 'get_provider_id'):
            return provider.get_provider_id()
        return f"{getattr(provider, 'provider_name', 'unknown')}:{getattr(provider, 'model_name', 'unknown')}"

    def _switch_provider(self, provider) -> None:
        self._current_provider = provider
        self._current_provider_id = self._get_provider_id(provider)
        self._inner_gateway = get_gateway_for_provider(provider)
        self.model_name = provider.get_model_name() if hasattr(provider, 'get_model_name') else provider.model_name
        logger.info(f"Switched to provider: {self._current_provider_id}")

    async def _try_failover(self) -> bool:
        if not self.availability or not self.enable_failover:
            return False

        chain = self.availability.get_fallback_chain()

        current_found = False
        for provider_id in chain:
            if provider_id == self._current_provider_id:
                current_found = True
                continue
            if current_found:
                new_provider = self.availability.get_provider(provider_id)
                if new_provider:
                    self._switch_provider(new_provider)
                    return True

        return False

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[List[str]] = None,
    ) -> NormalizedMessage:
        from .policies import RetryIterator
        from .availability import FailureCategory

        import re as _re
        last_error = None
        providers_tried = set()
        current_provider = self._current_provider
        provider_id = self._current_provider_id
        inner_gateway = self._inner_gateway

        while True:
            providers_tried.add(provider_id)

            async for attempt in RetryIterator(
                self.retry_policy,
                self.availability,
                provider_id,
            ):
                try:
                    result = await inner_gateway.chat(
                        messages,
                        tools=tools,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        reasoning_effort=reasoning_effort,
                        stop=stop,
                    )

                    if self.availability:
                        self.availability.report_success(provider_id)

                    return result

                except Exception as e:
                    last_error = e

                    category = None
                    if self.availability:
                        category = self.availability.report_failure(provider_id, e)

                    try:
                        await attempt.handle_failure(e, category)
                    except Exception:
                        break

            next_provider = self._select_next_provider(provider_id, providers_tried)
            if next_provider is not None:
                next_id = self._get_provider_id(next_provider)
                logger.info(f"Failing over from {provider_id} to {next_id}")
                current_provider = next_provider
                provider_id = next_id
                inner_gateway = get_gateway_for_provider(current_provider)
                continue

            break

        if last_error:
            raise last_error
        raise RuntimeError("Chat failed without capturing an error")

    async def chat_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        on_token: Optional[Callable[[str], None]] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[List[str]] = None,
    ) -> NormalizedMessage:
        from .policies import RetryIterator

        import re as _re
        last_error = None
        providers_tried = set()
        stream_retries = 0
        current_provider = self._current_provider
        provider_id = self._current_provider_id
        inner_gateway = self._inner_gateway
        _non_transport_code_re = _re.compile(r"\b(?:400|401|403|404|413|422|429)\b")

        while True:
            providers_tried.add(provider_id)

            async for attempt in RetryIterator(
                self.retry_policy,
                self.availability,
                provider_id,
            ):
                try:
                    accumulated_content = ""

                    async def capturing_on_token(token: str):
                        nonlocal accumulated_content
                        accumulated_content += token
                        if on_token:
                            await _dispatch_token(on_token, token)

                    async def capturing_on_event(event: Dict[str, Any]):
                        if on_event:
                            await _dispatch_event(on_event, event["type"], event.get("data", {}))

                    result = await inner_gateway.chat_stream(
                        messages,
                        tools=tools,
                        on_token=capturing_on_token,
                        on_event=capturing_on_event,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        reasoning_effort=reasoning_effort,
                        stop=stop,
                    )

                    if self.availability:
                        self.availability.report_success(provider_id)

                    return result

                except Exception as e:
                    last_error = e

                    # Never retry or fail over after partial tokens were already
                    # emitted to the consumer (would duplicate streamed output).
                    if accumulated_content:
                        if self.availability:
                            self.availability.report_failure(provider_id, e)
                        raise

                    if (
                        self.enable_stream_retry
                        and stream_retries < self.max_stream_retries
                    ):
                        error_str = str(e).lower()
                        non_transport = (
                            type(e).__name__ == "IncompleteOutput"
                            or bool(getattr(e, "server_capped", False))
                            or bool(_non_transport_code_re.search(error_str))
                            or any(
                                phrase in error_str
                                for phrase in (
                                    'payload too large', 'request entity too large', 'request too large',
                                    'context length', 'context_length', 'max_output_tokens', 'output limit',
                                )
                            )
                        )
                        is_stream_error = (not non_transport) and any(x in error_str for x in [
                            'stream', 'chunk', 'incomplete', 'partial',
                            'connection reset', 'connection closed'
                        ])

                        if is_stream_error:
                            stream_retries += 1
                            logger.warning(
                                f"Mid-stream retry {stream_retries}/{self.max_stream_retries} "
                                f"for provider {provider_id}"
                            )
                            await asyncio.sleep(0.5 * (2 ** (stream_retries - 1)))
                            continue

                    category = None
                    if self.availability:
                        category = self.availability.report_failure(provider_id, e)

                    try:
                        await attempt.handle_failure(e, category)
                    except Exception:
                        break

            # Only fail over if no partial tokens were emitted to the caller.
            if not accumulated_content:
                next_provider = self._select_next_provider(provider_id, providers_tried)
                if next_provider is not None:
                    current_provider = next_provider
                    provider_id = self._get_provider_id(current_provider)
                    inner_gateway = get_gateway_for_provider(current_provider)
                    stream_retries = 0
                    continue

            break

        if last_error:
            raise last_error
        raise RuntimeError("Chat stream failed without capturing an error")

    def _select_next_provider(self, current_id: str, tried: set):
        if not self.availability or not self.enable_failover:
            return None
        chain = self.availability.get_fallback_chain()
        current_found = False
        for pid in chain:
            if pid == current_id:
                current_found = True
                continue
            if current_found and pid not in tried:
                provider = self.availability.get_provider(pid)
                if provider:
                    return provider
        return None


    def __setattr__(self, name: str, value: Any) -> None:
        if name == "think":
            inner = self.__dict__.get("_inner_gateway")
            if inner is not None:
                setattr(inner, name, value)
                return
        object.__setattr__(self, name, value)

    def __getattr__(self, name: str):
        # Forward dynamic gateway attributes (e.g. Ollama `think` or Gemini cache methods)
        inner = self.__dict__.get("_inner_gateway")
        if inner is not None:
            return getattr(inner, name)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")


def get_resilient_gateway(
    provider,
    availability: Optional["ModelAvailabilityService"] = None,
    retry_policy: Optional["RetryPolicy"] = None,
    **kwargs
) -> ResilientGateway:
    """Factory function for creating a ResilientGateway."""
    return ResilientGateway(
        provider=provider,
        availability=availability,
        retry_policy=retry_policy,
        **kwargs
    )
