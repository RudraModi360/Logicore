"""Real-world intermediate user scenarios for Logicore Phase P0.

Tests multi-provider gateway contracts (deferred tool-image flushing, Ollama
keeping tools alongside images, Responses API tool round-trip, Gemini real
thought_signature preservation, Azure prompt_tokens_details=None regression,
ResilientGateway param/think forwarding, ProviderCapability.VISION overrides,
and approval 'Yes' / 'All' / 'No' semantics).
"""

from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace as NS

from logicore.agent.tool_executor import ApprovalDecision, ToolExecutor
from logicore.gateway.azure_gateway import AzureGateway
from logicore.gateway.base import _flush_deferred_tool_images, _strip_provider_specific_fields
from logicore.gateway.errors import classify_endpoint_error, is_image_capability_error, is_safety_error
from logicore.gateway.gemini_gateway import GeminiGateway
from logicore.gateway.ollama_gateway import OllamaGateway
from logicore.gateway.openai_gateway import OpenAIGateway, _convert_messages_to_responses_input
from logicore.gateway.resilient import ResilientGateway
from logicore.providers.base import LLMProvider, ProviderCapability


TOOLS = [{
    "type": "function",
    "function": {
        "name": "view_image",
        "description": "Inspect an image",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
}]

FAKE_DATA_URL = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode("ascii")


def test_intermediate_flush_deferred_tool_images_preserves_pairing():
    msgs = [
        {"role": "user", "content": "check logo"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": "{}"}}]},
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": [
                {"type": "text", "text": "logo.png 100x100"},
                {"type": "image_url", "image_url": {"url": FAKE_DATA_URL}, "_image_name": "logo.png"},
            ],
        },
    ]
    flushed = _flush_deferred_tool_images(msgs)
    assert flushed[2]["role"] == "tool"
    assert isinstance(flushed[2]["content"], str)
    assert "logo.png" in flushed[2]["content"]
    assert flushed[3]["role"] == "user"
    assert any(p.get("type") == "image_url" for p in flushed[3]["content"])
    assert not any(k.startswith("_") for p in flushed[3]["content"] if isinstance(p, dict) for k in p)


def test_intermediate_responses_input_keeps_tool_calls_and_outputs():
    msgs = [
        {"role": "system", "content": "Be brief"},
        {"role": "user", "content": "read img"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "view_image", "arguments": {"path": "x.png"}}}]},
        {"role": "tool", "tool_call_id": "c1", "content": [{"type": "text", "text": "ok"}, {"type": "image_url", "image_url": {"url": FAKE_DATA_URL}, "_image_name": "x.png"}]},
    ]
    items = _convert_messages_to_responses_input(msgs)
    types = [i.get("type") or i.get("role") for i in items]
    assert "developer" in types
    assert "function_call" in types
    assert "function_call_output" in types
    assert items[-1]["role"] == "user"
    assert any(p.get("type") == "input_image" for p in items[-1]["content"])


def test_intermediate_ollama_keeps_tools_when_images_present_and_respects_reasoning_off():
    seen = []

    class FakeOllamaClient:
        def chat(self, **kw):
            seen.append(dict(kw))
            return {
                "message": {"role": "assistant", "content": "done", "thinking": "checked image"},
                "done_reason": "stop",
                "prompt_eval_count": 10,
                "eval_count": 5,
            }

    provider = NS(provider_name="ollama", model_name="gemma3:4b", client=FakeOllamaClient(), context_window=8192, debug=False)
    gw = OllamaGateway(provider)
    msgs = [
        {"role": "user", "content": [{"type": "text", "text": "what is this?"}, {"type": "image_url", "image_url": {"url": FAKE_DATA_URL}}]},
    ]
    resp = asyncio.run(gw.chat(msgs, tools=TOOLS, reasoning_effort="off", temperature=0.2))
    assert resp.content == "done"
    assert resp.reasoning == "checked image"
    assert seen[0]["tools"], "OllamaGateway must NOT strip tools when images are present"
    assert seen[0]["think"] is False
    assert seen[0]["options"]["temperature"] == 0.2


def test_intermediate_azure_chat_handles_none_prompt_tokens_details():
    class FakeAzureCompletions:
        def create(self, **kw):
            msg = NS(role="assistant", content="hello", tool_calls=None, reasoning_content="thought")
            usage = NS(
                prompt_tokens=12,
                completion_tokens=4,
                total_tokens=16,
                prompt_tokens_details=None,
                completion_tokens_details=None,
            )
            return NS(choices=[NS(message=msg, finish_reason="stop")], usage=usage)

    provider = NS(
        provider_name="azure",
        model_name="gpt-4o",
        deployment_name="gpt-4o",
        model_type="openai",
        api_version="2024-10-21",
        client=NS(chat=NS(completions=FakeAzureCompletions())),
        debug=False,
    )
    gw = AzureGateway(provider)
    resp = asyncio.run(gw.chat([{"role": "user", "content": "hi"}]))
    assert resp.content == "hello"
    assert resp.reasoning == "thought"
    assert resp.usage["prompt_tokens"] == 12


def test_intermediate_gemini_preserves_real_thought_signature_and_openai_strips_it():
    gw = GeminiGateway(NS(provider_name="gemini", model_name="gemini-2.5-flash", client=None, debug=False))
    real_sig = b"\x01\x02real-signature-bytes"
    part_fc = NS(text=None, thought=False, function_call=NS(id="fc_1", name="view_image", args={"path": "a.png"}), thought_signature=real_sig)
    part_think = NS(text="planning", thought=True, function_call=None, thought_signature=None)
    response = NS(
        candidates=[NS(content=NS(parts=[part_think, part_fc]), finish_reason="STOP")],
        usage_metadata=NS(prompt_token_count=5, candidates_token_count=3, cached_content_token_count=0, total_token_count=10, thoughts_token_count=2),
    )
    parsed = gw._parse_response(response)
    assert parsed.reasoning == "planning"
    assert parsed.thought_signature == real_sig
    assert "thought_signature" in parsed.tool_calls[0]

    # OpenAI sanitizer must drop thought_signature & reasoning keys cleanly
    sanitized = _strip_provider_specific_fields([parsed.to_dict()])
    assert "thought_signature" not in sanitized[0]
    assert "reasoning" not in sanitized[0]
    assert "thought_signature" not in sanitized[0]["tool_calls"][0]


def test_intermediate_error_classifier_separates_capability_from_safety():
    cap_err = type("Fake400", (Exception,), {"status_code": 400})("This model does not support image input")
    safety_err = type("Fake400", (Exception,), {"status_code": 400})("Image blocked by safety policy / content filter")
    assert is_image_capability_error(cap_err) is True
    assert is_safety_error(cap_err) is False
    assert classify_endpoint_error(cap_err) == "image_capability"

    assert is_image_capability_error(safety_err) is False
    assert is_safety_error(safety_err) is True
    assert classify_endpoint_error(safety_err) == "safety_moderation"


def test_intermediate_provider_vision_override_and_resilient_gateway_forwarding():
    class _DummyProvider(LLMProvider):
        provider_name = "custom"
        _capabilities = {ProviderCapability.CHAT, ProviderCapability.STREAMING, ProviderCapability.TOOLS}

        def __init__(self, model_name="m", supports_vision=None):
            self.model_name = model_name
            if supports_vision is not None:
                self.supports_vision = supports_vision

        def get_model_name(self):
            return self.model_name

    p_no = _DummyProvider()
    p_yes = _DummyProvider(supports_vision=True)
    assert p_no.supports(ProviderCapability.VISION) is False
    assert p_yes.supports(ProviderCapability.VISION) is True

    captured = {}

    class _FakeInner:
        think = None

        async def chat(self, messages, tools=None, max_tokens=None, temperature=None, reasoning_effort=None, stop=None):
            captured.update(max_tokens=max_tokens, temperature=temperature, reasoning_effort=reasoning_effort, stop=stop)
            return NS(role="assistant", content="ok")

    rg = ResilientGateway(p_yes)
    rg._inner_gateway = _FakeInner()
    rg.think = False
    assert rg._inner_gateway.think is False
    asyncio.run(rg.chat([{"role": "user", "content": "hi"}], max_tokens=256, temperature=0.1, reasoning_effort="low", stop=["END"]))
    assert captured == {"max_tokens": 256, "temperature": 0.1, "reasoning_effort": "low", "stop": ["END"]}


def test_intermediate_allow_all_suppresses_subsequent_prompts_including_critical():
    executor = ToolExecutor()
    prompts = []

    def delete_temp():
        return {"success": True, "content": "gone"}

    def write_note():
        return {"success": True, "content": "saved"}

    executor.register_custom_tool("delete_temp", delete_temp)
    executor.register_custom_tool("write_note", write_note)

    # First prompt -> Yes (once); second prompt -> All (session); third -> skipped!
    decisions = iter([ApprovalDecision.ALLOW_ONCE, ApprovalDecision.ALLOW_SESSION])

    def on_approval(sid, name, args, risk_info):
        prompts.append((name, risk_info["risk"]))
        return next(decisions)

    executor.set_callbacks(on_tool_approval=on_approval)

    r1 = asyncio.run(executor.execute("delete_temp", {}, session_id="s-all"))
    r2 = asyncio.run(executor.execute("write_note", {}, session_id="s-all"))
    r3 = asyncio.run(executor.execute("delete_temp", {}, session_id="s-all"))
    r4 = asyncio.run(executor.execute("bash", {"command": "echo hi", "timeout": 5}, session_id="s-all"))
    assert all(r["success"] for r in (r1, r2, r3, r4))
    assert [p[0] for p in prompts] == ["delete_temp", "write_note"]
    assert prompts[0][1] == "critical"

    # Clearing session approvals re-enables prompts
    executor.clear_session_approvals("s-all")
    assert executor.requires_approval("delete_temp", session_id="s-all") is True
    assert executor.requires_approval("computer", session_id="s-all") is True
