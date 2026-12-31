# Building & Registering a Custom Provider

If you need to integrate a **non-OpenAI wire protocol** (for example: AWS Bedrock, Cohere, Mistral native SDK, a proprietary gRPC inference service, or an internal enterprise model router), you can implement a custom `LLMProvider` + `ProviderGateway` pair and register it with Logicore's factory so every agent (`BasicAgent`, `SmartAgent`, `CopilotAgent`, `MCPAgent`) and resilience utility (`ResilientGateway`, `ModelAvailabilityService`) works with it seamlessly.

> **Do you only need an OpenAI-compatible REST endpoint?** You do not need to write any code—use [`CustomProvider`](./custom-endpoints.md) (`create_provider("custom", ...)`).

---

## Step 1: Subclass `LLMProvider`

Implement `__init__`, `get_model_name()`, and declare `CAPABILITIES` (or override `get_capabilities()`):

```python
from typing import Any, Dict, Optional
from logicore.providers.base import LLMProvider, ProviderCapability
from logicore.providers.factory import register_provider


class MyProprietaryProvider(LLMProvider):
    """Example provider wrapping a custom non-OpenAI SDK."""

    CAPABILITIES = {
        ProviderCapability.CHAT,
        ProviderCapability.STREAMING,
        ProviderCapability.TOOLS,
    }

    def __init__(
        self,
        model_name: str,
        api_key: Optional[str] = None,
        endpoint: Optional[str] = None,
        model_config: Optional[Dict[str, Any]] = None,
        **kwargs,
    ):
        super().__init__(model_name=model_name, api_key=api_key, **kwargs)
        self.provider_name = "my_proprietary"
        self.endpoint = endpoint
        self.client = MyCustomSDKClient(api_key=api_key, endpoint=endpoint)
        # Initializes ModelProfile (context_length, token budgets)
        self.setup_model_profile(model_config=model_config)

    def get_model_name(self) -> str:
        return self.model_name

    def health_check(self) -> bool:
        return bool(self.client and self.api_key)
```

### Checklist for `LLMProvider` Subclasses
- Call `super().__init__(model_name=model_name, api_key=api_key, **kwargs)`.
- Set `self.provider_name` so `get_provider_id()` returns `f"{self.provider_name}:{self.model_name}"`.
- Call `self.setup_model_profile(model_config=model_config)` so Logicore's Context Engine knows the model's `context_length`.
- Override `supports()` or set `self.supports_vision` if vision depends on the specific model tag.

---

## Step 2: Implement a `ProviderGateway`

Subclass `logicore.gateway.base.ProviderGateway` and implement async `chat()` and `chat_stream()`, returning a `NormalizedMessage`:

```python
import asyncio
import queue
import threading
from typing import Any, Callable, Dict, List, Optional

from logicore.gateway.base import (
    ProviderGateway,
    NormalizedMessage,
    _dispatch_stream_text,
    _dispatch_event,
    _queue_stream,
    _to_endpoint_error,
)


class MyProprietaryGateway(ProviderGateway):
    """Translates Logicore messages/tools to MyCustomSDKClient."""

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[List[str]] = None,
    ) -> NormalizedMessage:
        try:
            resp = await asyncio.to_thread(
                self.provider.client.complete,
                model=self.model_name,
                messages=messages,
                tools=tools,
                max_tokens=max_tokens,
                temperature=temperature,
                stop=stop,
            )
            return NormalizedMessage(
                role="assistant",
                content=resp.text or "",
                tool_calls=resp.normalized_tool_calls or [],
                usage={
                    "prompt_tokens": resp.input_tokens,
                    "completion_tokens": resp.output_tokens,
                    "total_tokens": resp.input_tokens + resp.output_tokens,
                },
                finish_reason=resp.finish_reason or "stop",
            )
        except Exception as e:
            raise _to_endpoint_error(e, self.provider, self.model_name) from e

    async def chat_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        on_token: Optional[Callable[[str], Any]] = None,
        on_event: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[List[str]] = None,
    ) -> NormalizedMessage:
        q: queue.Queue = queue.Queue()

        def worker():
            try:
                for chunk in self.provider.client.stream(
                    model=self.model_name,
                    messages=messages,
                    tools=tools,
                    max_tokens=max_tokens,
                    temperature=temperature,
                ):
                    q.put(("chunk", chunk))
                q.put(("done", None))
            except Exception as e:
                q.put(("error", _to_endpoint_error(e, self.provider, self.model_name)))

        threading.Thread(target=worker, daemon=True).start()

        content = ""
        async for _msg_type, chunk in _queue_stream(q, on_event):
            if chunk.text:
                content += chunk.text
                await _dispatch_stream_text(on_token, chunk.text)
                await _dispatch_event(on_event, "token", {"delta": chunk.text})

        return NormalizedMessage(
            role="assistant",
            content=content,
            tool_calls=[],
            finish_reason="stop",
        )
```

> **Why use `_queue_stream(q, on_event)`?** It automatically gives your custom provider the same 15-second `heartbeat` events and 180-second `StreamIdleTimeout` protection as Logicore's built-in gateways.

---

## Step 3: Wire the Gateway & Register with the Factory

Override `chat()` and `chat_stream()` on your provider to delegate to `MyProprietaryGateway` (or register it in your app's gateway resolver), then register the provider name with `register_provider()`:

```python
from logicore.providers.factory import register_provider, create_provider
from logicore.agent import BasicAgent

# Register globally under "my_proprietary"
register_provider("my_proprietary", MyProprietaryProvider)

# Now works anywhere create_provider() is used
provider = create_provider(
    "my_proprietary",
    model="proprietary-v2",
    api_key="...",
    model_config={"context_length": 65536},
)

agent = BasicAgent(provider=provider, system_prompt="Be helpful and precise.")
```

---

## Step 4: Integrate with `ResilientGateway` & Failover

Any `ProviderGateway` subclass can be wrapped in `ResilientGateway` and registered in `ModelAvailabilityService` without extra code:

```python
from logicore.providers.availability import ModelAvailabilityService
from logicore.providers.policies import DEFAULT_RETRY_POLICY
from logicore.gateway.resilient import ResilientGateway

availability = ModelAvailabilityService()
availability.register_provider(provider.get_provider_id(), provider, priority=1)

resilient_gw = ResilientGateway(
    inner=MyProprietaryGateway(provider),
    availability=availability,
    retry_policy=DEFAULT_RETRY_POLICY,
)
```

### Error-Handling Contract for Resilience
- Always convert unexpected SDK exceptions via `_to_endpoint_error(e, self.provider, self.model_name)` so `ModelAvailabilityService._classify_failure()` can accurately classify `401/403` (`AUTH`), `404` (`MODEL_NOT_FOUND`), `429` (`RATE_LIMIT`), `400/413` (`INVALID_REQUEST`), and `5xx` (`SERVER_ERROR`).
- Never emit partial tokens before validating request parameters if you want `ResilientGateway`'s pre-first-token stream retry (`max_stream_retries=3`) to recover transient connection drops cleanly.
