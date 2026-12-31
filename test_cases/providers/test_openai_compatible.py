"""OpenAI-compatible endpoint handling: declared capabilities, 400-retry, honest errors.

Uses fake SDK-shaped clients that mimic a bare compatible server
(llama.cpp/vLLM/LM Studio/NIM style): unknown request fields are rejected
with a 400 naming the field, exactly like the real servers.
"""

import asyncio
from types import SimpleNamespace as NS

import pytest

from logicore.gateway.base import ProviderEndpointError
from logicore.gateway.openai_gateway import OpenAIGateway
from logicore.providers.factory import create_provider
from logicore.providers.utils import normalize_openai_base_url


class Fake400(Exception):
    status_code = 400

    def __init__(self, body):
        super().__init__(f"400 Client Error: {body}")
        self.body = {"error": {"message": body}}


def _chunk(content=None, finish=None, usage=None, tool_calls=None):
    delta = NS(content=content, reasoning_content=None, tool_calls=tool_calls)
    return NS(choices=[NS(delta=delta, finish_reason=finish)], usage=usage)


class BareCompletions:
    """Rejects stream_options/tool_choice/max_tokens like a bare server."""

    def __init__(self):
        self.seen_kwargs = []

    def create(self, **kw):
        self.seen_kwargs.append(dict(kw))
        if "stream_options" in kw:
            raise Fake400("Unrecognized request argument supplied: stream_options")
        if "tool_choice" in kw:
            raise Fake400("tool_choice is not supported by this endpoint")
        if kw.get("stream"):
            def gen():
                yield _chunk(content="Hel")
                tc_delta = NS(index=0, id="call_1", function=NS(name="read_file", arguments='{"path": "a.py"}'))
                yield _chunk(tool_calls=[tc_delta], finish="tool_calls")
                usage = NS(prompt_tokens=9, completion_tokens=3, total_tokens=12,
                           prompt_tokens_details=None, completion_tokens_details=None)
                yield NS(choices=[], usage=usage)
            return gen()
        msg = NS(content="plain-reply", tool_calls=None)
        return NS(choices=[NS(message=msg, finish_reason="stop")],
                  usage=NS(prompt_tokens=5, completion_tokens=2, total_tokens=7,
                           prompt_tokens_details=None, completion_tokens_details=None))


def _gateway(completions, **provider_attrs):
    provider = NS(
        provider_name="custom",
        model_name="served-model-1",
        endpoint="http://localhost:8000/v1",
        client=NS(chat=NS(completions=completions)),
        _is_ollama=False,
        debug=False,
    )
    for k, v in provider_attrs.items():
        setattr(provider, k, v)
    return OpenAIGateway(provider)


TOOLS = [{
    "type": "function",
    "function": {"name": "read_file", "description": "r",
                 "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}},
}]


def test_bare_server_stream_retries_without_rejected_fields():
    completions = BareCompletions()
    gw = _gateway(completions)  # no declared caps -> gateway must adapt

    async def go():
        toks = []
        resp = await gw.chat_stream(
            [{"role": "user", "content": "hi"}], tools=TOOLS, on_token=toks.append,
        )
        assert resp.content == "Hel"
        assert resp.finish_reason == "tool_calls"
        assert resp.tool_calls and resp.tool_calls[0]["function"]["name"] == "read_file"
        assert resp.usage and resp.usage["prompt_tokens"] == 9

    asyncio.run(go())
    # First attempt carried the rejected fields (declared-by-default path is
    # off for custom, so actually it must never have sent them) — either way
    # the successful call must be free of both fields.
    successful = completions.seen_kwargs[-1]
    assert "stream_options" not in successful
    assert "tool_choice" not in successful


def test_bare_server_rejects_then_retry_strips_field():
    """When fields ARE sent (declared), a 400 naming one triggers one retry without it."""
    class StrictOnce(BareCompletions):
        def create(self, **kw):
            if "stream_options" in kw and not getattr(self, "_stripped", False):
                self._stripped = True
                self.seen_kwargs.append(dict(kw))
                raise Fake400("Unrecognized request argument supplied: stream_options")
            return super().create(**kw)

    completions = StrictOnce()
    gw = _gateway(completions, supports_stream_options=True, supports_tool_choice=True)

    async def go():
        resp = await gw.chat_stream([{"role": "user", "content": "hi"}], tools=TOOLS)
        assert resp.content == "Hel"

    asyncio.run(go())
    assert "stream_options" in completions.seen_kwargs[0]       # first attempt sent it
    assert "stream_options" not in completions.seen_kwargs[-1]  # retry stripped it


def test_max_tokens_rejection_switches_to_max_completion_tokens():
    class MaxTokensHater:
        def __init__(self):
            self.seen = []

        def create(self, **kw):
            self.seen.append(dict(kw))
            if "max_tokens" in kw:
                raise Fake400("max_tokens is not supported with this model. Use max_completion_tokens instead.")
            msg = NS(content="ok", tool_calls=None)
            return NS(choices=[NS(message=msg, finish_reason="stop")],
                      usage=NS(prompt_tokens=1, completion_tokens=1, total_tokens=2,
                               prompt_tokens_details=None, completion_tokens_details=None))

    completions = MaxTokensHater()
    gw = _gateway(completions)

    async def go():
        resp = await gw.chat([{"role": "user", "content": "hi"}], tools=None, max_tokens=64)
        assert resp.content == "ok"

    asyncio.run(go())
    assert completions.seen[-1].get("max_completion_tokens") == 64
    assert "max_tokens" not in completions.seen[-1]


def test_endpoint_error_surfaces_status_and_body():
    class Broken:
        def create(self, **kw):
            raise Fake400("model 'nope' does not exist on this server")

    gw = _gateway(Broken())

    async def go():
        with pytest.raises(ProviderEndpointError) as ei:
            await gw.chat([{"role": "user", "content": "hi"}])
        msg = str(ei.value)
        assert "400" in msg
        assert "does not exist on this server" in msg
        assert "served-model-1" in msg
        assert ei.value.status_code == 400

    asyncio.run(go())


def test_declared_caps_never_sent_when_disabled():
    completions = BareCompletions()
    gw = _gateway(completions, supports_stream_options=False, supports_tool_choice=False)

    async def go():
        resp = await gw.chat_stream([{"role": "user", "content": "hi"}], tools=TOOLS, max_tokens=32)
        assert resp.content == "Hel"

    asyncio.run(go())
    assert all("stream_options" not in kw and "tool_choice" not in kw for kw in completions.seen_kwargs)


def test_normalize_openai_base_url():
    assert normalize_openai_base_url("https://integrate.api.nvidia.com/v1/chat/completions") == \
        "https://integrate.api.nvidia.com/v1"
    assert normalize_openai_base_url("http://localhost:1234/v1/") == "http://localhost:1234/v1"
    assert normalize_openai_base_url("http://localhost:8000/v1") == "http://localhost:8000/v1"
    assert normalize_openai_base_url(None) is None


def test_factory_openai_custom_endpoint_requires_model():
    with pytest.raises(ValueError, match="requires an explicit model id"):
        create_provider("openai", model=None, api_key="k", endpoint="http://localhost:8000/v1")


def test_factory_openai_compatible_alias_normalizes_and_defaults_caps_off():
    provider = create_provider(
        "openai-compatible",
        model="thinkingmachines/inkling-2-mini",
        api_key="nvapi-x",
        endpoint="https://integrate.api.nvidia.com/v1/chat/completions",
    )
    assert provider.get_model_name() == "thinkingmachines/inkling-2-mini"
    assert provider.endpoint == "https://integrate.api.nvidia.com/v1"
    assert str(provider.client.base_url).rstrip("/") == "https://integrate.api.nvidia.com/v1"
    assert provider.supports_stream_options is False
    assert provider.supports_tool_choice is False
    assert provider.supports_responses_api is False


def test_factory_nvidia_alias_default_endpoint():
    provider = create_provider("nvidia", model="some/model", api_key="nvapi-x")
    assert provider.endpoint == "https://integrate.api.nvidia.com/v1"


def test_factory_custom_ollama_detection_uses_resolved_endpoint():
    provider = create_provider(
        "custom", model="qwen3:0.6b", api_key="not-needed",
        endpoint="http://localhost:11434/v1",
    )
    assert provider._is_ollama is True
    assert provider.supports_stream_options is False


def test_factory_openai_official_keeps_default_model_and_caps():
    provider = create_provider("openai", api_key="sk-test")
    assert provider.get_model_name() == "gpt-4"
    assert provider.supports_stream_options is True
    assert provider.supports_tool_choice is True


def test_factory_base_url_alias_and_capability_kwargs():
    provider = create_provider(
        "custom", model="m1", api_key="k",
        base_url="http://localhost:8000/v1/chat/completions",
        supports_stream_options=True,
    )
    assert provider.endpoint == "http://localhost:8000/v1"
    assert provider.supports_stream_options is True


def test_real_http_bare_endpoint_streamed_tool_roundtrip():
    """End-to-end over HTTP: pasted full completions URL, bare server, streamed tool call."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {"paths": [], "bodies": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # silence
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            seen["paths"].append(self.path)
            seen["bodies"].append(body)
            if "stream_options" in body or "tool_choice" in body:
                payload = json.dumps({"error": {"message": "Unrecognized request argument supplied: stream_options"}}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            lines = []
            for payload_obj in (
                {"content": "checking "},
                {"tool_calls": [{"index": 0, "id": "call_9", "type": "function",
                                  "function": {"name": "read_file", "arguments": "{\"path\":"}}]},
                {"tool_calls": [{"index": 0, "function": {"arguments": " \"a.py\"}"}}]},
            ):
                lines.append("data: " + json.dumps({
                    "id": "chatcmpl-x", "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": payload_obj, "finish_reason": None}],
                }) + "\n\n")
            lines.append("data: " + json.dumps({
                "id": "chatcmpl-x", "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
            }) + "\n\n")
            lines.append("data: [DONE]\n\n")
            encoded = "".join(lines).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # User pastes the full completions URL (as in scripts/simple_chat.py).
        provider = create_provider(
            "custom",
            model="thinkingmachines/inkling-2-mini",
            api_key="nvapi-fake",
            endpoint=f"http://127.0.0.1:{port}/v1/chat/completions",
        )
        gw = OpenAIGateway(provider)

        async def go():
            toks = []
            resp = await gw.chat_stream(
                [{"role": "user", "content": "read a.py"}], tools=TOOLS, on_token=toks.append,
            )
            assert resp.content == "checking "
            assert resp.finish_reason == "tool_calls"
            assert resp.tool_calls[0]["function"]["name"] == "read_file"
            assert resp.tool_calls[0]["function"]["arguments"] == {"path": "a.py"}

        asyncio.run(go())
        assert seen["paths"] == ["/v1/chat/completions"], seen["paths"]  # no doubled suffix
        assert "stream_options" not in seen["bodies"][0]
        assert "tool_choice" not in seen["bodies"][0]
    finally:
        server.shutdown()


def test_azure_stream_options_version_gate():
    from logicore.gateway.azure_gateway import _azure_supports_stream_options

    old = NS(api_version="2023-05-15", supports_stream_options=None)
    new = NS(api_version="2024-10-21", supports_stream_options=None)
    declared_off = NS(api_version="2024-10-21", supports_stream_options=False)
    assert _azure_supports_stream_options(old) is False
    assert _azure_supports_stream_options(new) is True
    assert _azure_supports_stream_options(declared_off) is False
