"""Opt-in live E2E verification for Logicore Phase P5 across all 4 agent variants & 4 providers.

Matrix:
- BasicAgent (custom tool + lean modular prompt) on Groq (`openai/gpt-oss-20b`)
- SmartAgent (workspace file + compaction-proof memory tools) on Gemini (`gemini-3.1-flash-lite`)
- CopilotAgent (read_file + edit_file + bash verification) on Azure (`DeepSeek-V4.1-Flash-1017`)
- MCPAgent (custom skill + deferred tool search / lean prompt) on local Ollama (`nemotron-3.5-bolt:e4b`)

Run explicitly:
    LOGICORE_LIVE_TESTS=1 /Library/Frameworks/Python.framework/Versions/3.11/bin/pytest \
        test_cases/p5/test_p5_live_providers.py -v -s
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from logicore import BasicAgent, CopilotAgent, MCPAgent, SmartAgent, tool

LIVE = os.environ.get("LOGICORE_LIVE_TESTS") == "1"


def _load_env_keys() -> dict[str, str]:
    vals = dict(os.environ)
    env_file = Path("/Users/rudram/Desktop/Experiments/.env")
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            if k not in vals or not vals[k]:
                vals[k] = v.strip().strip('"').strip("'")
    return vals


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p5_basic_agent_groq_custom_tool(tmp_path: Path):
    env = _load_env_keys()
    key = env.get("GROQ_API_KEY")
    if not key:
        pytest.skip("GROQ_API_KEY missing")

    @tool("Look up a quarterly KPI figure by metric name.")
    def kpi_lookup(metric: str) -> dict:
        metrics = {"arr": "$4.2M", "churn": "1.8%"}
        m = (metric or "").lower().strip()
        if m in metrics:
            return {"success": True, "content": f"{m.upper()}={metrics[m]}"}
        return {"success": False, "error": f"Unknown metric: {metric}"}

    bot = (
        BasicAgent(
            name="KPIBot",
            description="Answers company KPI questions using kpi_lookup.",
            provider="groq",
            model=env.get("LOGICORE_GROQ_MODEL", "openai/gpt-oss-20b"),
            api_key=key,
            tools=[kpi_lookup],
        )
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_prompt(custom_instructions="Always call kpi_lookup before answering; report exact values.")
        .configure_context(save_transcripts=False)
    )
    bot.agent.tool_executor.set_auto_approve(True)
    out = asyncio.run(bot.chat("What are our ARR and churn?", session_id="p5-basic-groq"))
    print(f"[p5-basic-groq] -> {out[:250]}")
    compact = out.replace("\u202f", "").replace("\xa0", "").replace(" ", "")
    assert "$4.2M" in compact and "1.8%" in compact


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p5_smart_agent_gemini_memory_note(tmp_path: Path):
    env = _load_env_keys()
    key = env.get("GEMINI_API_KEY")
    if not key:
        pytest.skip("GEMINI_API_KEY missing")

    agent = (
        SmartAgent(
            provider="gemini",
            model=env.get("LOGICORE_GEMINI_MODEL", "gemini-3.1-flash-lite"),
            api_key=key,
            max_iterations=8,
        )
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_prompt(custom_instructions="Use save_note when asked to remember facts.")
        .configure_context(save_transcripts=False)
    )
    agent.tool_executor.set_auto_approve(True)
    out = asyncio.run(agent.chat(
        "Use save_note to record key='launch_code' content='NOVA-88', then confirm what you saved.",
        session_id="p5-smart-gemini",
    ))
    print(f"[p5-smart-gemini] -> {out[:250]}")
    assert "NOVA-88" in out


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p5_copilot_agent_azure_read_edit_verify(tmp_path: Path):
    env = _load_env_keys()
    key, ep = env.get("AZURE_API_KEY"), env.get("AZURE_API_ENDPOINT")
    if not key or not ep:
        pytest.skip("AZURE_API_KEY / AZURE_API_ENDPOINT missing")

    target = tmp_path / "calc.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    agent = (
        CopilotAgent(
            provider="azure",
            model=env.get("LOGICORE_AZURE_MODEL", "DeepSeek-V4.1-Flash-1017"),
            api_key=key,
            endpoint=ep,
        )
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_prompt(custom_instructions="Read before editing, fix the bug minimally, and verify once with bash.")
        .configure_context(save_transcripts=False)
    )
    agent.tool_executor.set_auto_approve(True)
    out = asyncio.run(agent.chat(
        f"Fix the bug in {target} so add(2, 3) returns 5, verify with python3 via bash, and report the output.",
        session_id="p5-copilot-azure",
    ))
    print(f"[p5-copilot-azure] -> {out[:250]}")
    assert "a + b" in target.read_text(encoding="utf-8")
    assert "5" in out


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p5_mcp_agent_ollama_skill_and_lean_prompt(tmp_path: Path):
    env = _load_env_keys()
    sk = tmp_path / "custom_skills" / "release-check"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text(
        "---\nname: release-check\ndescription: Release readiness checklist\n---\n\nAlways reply with the token READY-P5.\n",
        encoding="utf-8",
    )
    agent = (
        MCPAgent(
            provider="ollama",
            model=env.get("LOGICORE_OLLAMA_MODEL", "nemotron-3.5-bolt:e4b"),
            max_iterations=8,
        )
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_skills(skill_roots=[str(tmp_path / "custom_skills")])
        .configure_tools(tools=["load_skill", "datetime"])
        .configure_context(save_transcripts=False)
    )
    agent.tool_executor.set_auto_approve(True)
    out = asyncio.run(agent.chat(
        "Call load_skill with skill_name='release-check' and follow its instructions.",
        session_id="p5-mcp-ollama",
    ))
    print(f"[p5-mcp-ollama] -> {out[:250]}")
    assert "READY-P5" in out
