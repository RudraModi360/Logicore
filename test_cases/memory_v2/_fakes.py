"""Shared offline fakes for Persistent Memory v2 tests (no network, no Ollama)."""

from __future__ import annotations

import json

from logicore.gateway.base import NormalizedMessage
from logicore.providers.base import LLMProvider, ProviderCapability


class DummyProvider(LLMProvider):
    """Minimal valid provider for Agent construction."""

    def __init__(self, model_name: str = "dummy"):
        super().__init__(api_key="test", model_name=model_name)
        self.model_name = model_name

    @property
    def provider_name(self) -> str:
        return "dummy"

    def get_model_name(self) -> str:
        return self.model_name

    def supports(self, capability: ProviderCapability) -> bool:
        return capability == ProviderCapability.TOOLS

    async def chat(self, messages, tools=None, **kwargs):
        return NormalizedMessage(role="assistant", content="ok", tool_calls=[], usage={})

    async def chat_stream(self, messages, tools=None, **kwargs):
        yield await self.chat(messages, tools=tools, **kwargs)


class ScriptedWorkerProvider:
    """Fake *worker* LLM: returns canned extraction ops / digest text, counts calls."""

    def __init__(self, ops=None, digest="Monthly digest summary.", fail: bool = False):
        self.ops = ops if ops is not None else [{
            "action": "create",
            "slug": "nemotron_config",
            "domain": "knowledge",
            "kind": "fact",
            "stability": "evolving",
            "importance": 0.8,
            "index_summary": "Ollama Nemotron Config: local worker on port 11434",
            "tags": ["ollama", "nemotron"],
            "body": (
                "The background memory worker uses Ollama Nemotron locally on "
                "port 11434 with a 90 second idle debounce before flushing deltas."
            ),
        }]
        self.digest = digest
        self.fail = fail
        self.calls = 0
        self.prompts = []

    async def chat(self, messages, **kwargs):
        self.calls += 1
        joined = "\n".join(str(m.get("content", "")) for m in messages)
        self.prompts.append(joined)
        if self.fail:
            raise RuntimeError("ollama is offline (simulated)")
        if "archivist" in joined or "Summarize these" in joined:
            text = self.digest
        else:
            text = json.dumps(self.ops)

        class _R:
            pass

        r = _R()
        r.content = text
        return r
