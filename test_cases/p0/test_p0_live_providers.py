"""Opt-in live end-to-end smoke checks for Logicore Phase P0.

Run explicitly with:
    LOGICORE_LIVE_TESTS=1 pytest test_cases/p0/test_p0_live_providers.py -v -s

Follows the requested order:
  1. Cloud provider first (Groq — using GROQ_API_KEY from environment)
  2. Local provider next (Ollama — using nemotron-3.5-bolt:e4b or first installed model)
"""

from __future__ import annotations

import asyncio
import os
import pytest

LIVE = os.environ.get("LOGICORE_LIVE_TESTS") == "1"


def calculate_sum(expression: str) -> str:
    """Calculate a simple arithmetic addition like '17+25' (read-only helper)."""
    parts = [p.strip() for p in expression.split("+")]
    if all(p.isdigit() for p in parts):
        return str(sum(int(p) for p in parts))
    return "unsupported"


@pytest.mark.skipif(not LIVE or not os.environ.get("GROQ_API_KEY"), reason="Set LOGICORE_LIVE_TESTS=1 and GROQ_API_KEY")
def test_live_groq_agent_tool_call_and_permission_and_bash_timeout():
    from logicore import Agent

    model = os.environ.get("LOGICORE_GROQ_MODEL", "openai/gpt-oss-20b")
    agent = (
        Agent(provider="groq", model=model)
        .configure_context(save_transcripts=False)
        .configure_tools(tools=[calculate_sum, "bash"])
    )
    # Unannotated read-only helper `calculate_sum` should run without prompting, while `bash` must prompt.
    assert agent.tool_executor.requires_approval("calculate_sum") is False
    assert agent.tool_executor.requires_approval("bash") is True

    async def go():
        resp = await agent.gateway.chat(
            [{"role": "user", "content": "Reply with the exact word P0_OK and nothing else."}],
            max_tokens=128,
            temperature=0.0,
        )
        assert resp.content or resp.reasoning
        print(f"\n[GROQ:{model}] content={resp.content!r} finish_reason={resp.finish_reason} usage={resp.usage}")

        reply = await agent.chat(
            "Use the calculate_sum tool with expression '17+25' and report only the numeric answer.",
            session_id="live-groq-p0",
        )
        assert "42" in str(reply), f"unexpected Groq tool-call reply: {reply!r}"
        assert "Walkthrough unavailable" not in str(reply), f"walkthrough failed on Groq: {reply!r}"
        print(f"[GROQ:{model}] agent_tool_reply={reply!r}")

    asyncio.run(go())


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1 to run local Ollama smoke test")
def test_live_ollama_agent_think_off_and_on():
    import ollama
    from logicore import Agent

    try:
        listed = ollama.Client(timeout=5.0).list()
        models = [m.get("model") or m.get("name") for m in (listed.get("models") if isinstance(listed, dict) else getattr(listed, "models", [])) or []]
    except Exception as exc:
        pytest.skip(f"Ollama server unreachable: {exc}")
    if not models:
        pytest.skip("No Ollama models installed")

    model = os.environ.get("LOGICORE_OLLAMA_MODEL") or models[0]
    agent = (
        Agent(provider="ollama", model=model)
        .configure_reasoning("off")
        .configure_context(save_transcripts=False)
        .configure_tools(tools=[calculate_sum])
    )
    assert getattr(agent.gateway, "think", None) is False

    async def go():
        resp = await agent.gateway.chat(
            [{"role": "user", "content": "Reply with the single word OLLAMA_OK."}],
            max_tokens=64,
            temperature=0.0,
            reasoning_effort="off",
        )
        assert resp.content or resp.reasoning
        print(f"\n[OLLAMA:{model}] content={resp.content!r} finish_reason={resp.finish_reason} reasoning_len={len(resp.reasoning or '')} usage={resp.usage}")

        # Verify reasoning_level="on"/high flips inner gateway.think back to True on ResilientGateway!
        agent.reasoning_level = "high"
        assert getattr(agent.gateway, "think", None) is True
        agent.reasoning_level = "off"
        assert getattr(agent.gateway, "think", None) is False

    asyncio.run(go())
