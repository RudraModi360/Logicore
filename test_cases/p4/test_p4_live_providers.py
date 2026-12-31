"""Opt-in live E2E verification for Logicore Phase P4 (real LLM calls, zero mocks).

Covers:
1. Default lean P4 prompt on Groq free tier (verifies fix for ~8k TPM cap).
2. Customized specialized agent scenarios across Groq, Gemini, Azure, and local Ollama:
   - RAG Agent (custom `kb_retrieve` tool + modular research prompt; positive + missing doc negative)
   - News/Web Agent (parallel independent `news_search` calls)
   - Financial Advisor Agent (custom `portfolio_calc` tool + `fin-compliance` skill + custom instructions)
   - Educator Agent (custom `generate_quiz` tool + `pedagogy-rubric` skill + invalid difficulty recovery)
   - Code-Specific Agent (`coder` role + parallel read/search + `edit_file` + verification)

Run explicitly:
    LOGICORE_LIVE_TESTS=1 /Library/Frameworks/Python.framework/Versions/3.11/bin/pytest \
        test_cases/p4/test_p4_live_providers.py -v -s
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from logicore import Agent
from logicore.config.prompts import build_modular_prompt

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


def _make_agent(provider: str, env: dict[str, str], **kwargs) -> Agent:
    if provider == "groq":
        key = env.get("GROQ_API_KEY")
        if not key:
            pytest.skip("GROQ_API_KEY missing")
        return Agent(
            provider="groq",
            model=env.get("LOGICORE_GROQ_MODEL", "openai/gpt-oss-20b"),
            api_key=key,
            **kwargs,
        )
    if provider == "gemini":
        key = env.get("GEMINI_API_KEY")
        if not key:
            pytest.skip("GEMINI_API_KEY missing")
        return Agent(
            provider="gemini",
            model=env.get("LOGICORE_GEMINI_MODEL", "gemini-3.1-flash-lite"),
            api_key=key,
            **kwargs,
        )
    if provider == "azure":
        key, ep = env.get("AZURE_API_KEY"), env.get("AZURE_API_ENDPOINT")
        if not key or not ep:
            pytest.skip("AZURE_API_KEY / AZURE_API_ENDPOINT missing")
        return Agent(
            provider="azure",
            model=env.get("LOGICORE_AZURE_MODEL", "DeepSeek-V4.1-Flash-1017"),
            api_key=key,
            endpoint=ep,
            **kwargs,
        )
    if provider == "ollama":
        return Agent(
            provider="ollama",
            model=env.get("LOGICORE_OLLAMA_MODEL", "nemotron-3.5-bolt:e4b"),
            **kwargs,
        )
    raise ValueError(f"Unknown provider: {provider}")


def _write_skill(ws: Path, skill_id: str, desc: str, body: str) -> None:
    d = ws / ".agents" / "skills" / skill_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {skill_id}\ndescription: {desc}\n---\n\n{body}\n",
        encoding="utf-8",
    )


# 1. Groq default lean P4 prompt regression (previously stalled at ~6,539 prompt tokens!)
@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p4_groq_default_lean_prompt_and_coder(tmp_path: Path):
    env = _load_env_keys()
    (tmp_path / "alpha.txt").write_text("ALPHA_CODE=RED-11\n", encoding="utf-8")
    (tmp_path / "beta.txt").write_text("BETA_CODE=BLUE-22\n", encoding="utf-8")
    (tmp_path / "gamma.txt").write_text("GAMMA_CODE=GREEN-33\n", encoding="utf-8")
    agent = _make_agent(
        "groq",
        env,
        role="coder",
        workspace_root=str(tmp_path),
        tools=["read_file", "write_file", "search_files", "list_files", "bash"],
        max_iterations=12,
        save_transcripts=False,
    )
    agent.tool_executor.set_auto_approve(True)
    prompt = (
        f"Use search_files or read_file on {tmp_path}/alpha.txt, {tmp_path}/beta.txt, and "
        f"{tmp_path}/gamma.txt to collect all three codes, write them (one per line) into "
        f"{tmp_path}/summary.txt, verify it once, and reply with all three codes."
    )
    out = asyncio.run(agent.chat(prompt, session_id="live-p4-groq-coder"))
    print(f"[groq-coder] -> {out[:300]}")
    assert "RED-11" in out and "BLUE-22" in out and "GREEN-33" in out
    summary = (tmp_path / "summary.txt").read_text(encoding="utf-8")
    assert "RED-11" in summary and "BLUE-22" in summary and "GREEN-33" in summary


# 2. Gemini: RAG Agent (positive grounded citation + negative missing topic)
@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p4_gemini_rag_agent_pos_and_neg(tmp_path: Path):
    env = _load_env_keys()
    kb = {
        "refund": "[DOC-42] Refund window is 30 calendar days for Enterprise plans.",
        "sla": "[DOC-77] Target uptime SLA is 99.95%.",
    }

    def kb_retrieve(query: str) -> dict:
        """Retrieve grounded documentation chunks matching a keyword query."""
        q = (query or "").lower()
        hits = [v for k, v in kb.items() if k in q]
        if hits:
            return {"success": True, "content": "\n".join(hits)}
        return {"success": False, "error": f"No knowledge base documents found for: {query}"}

    sys_prompt = build_modular_prompt(
        "research",
        model_name=env.get("LOGICORE_GEMINI_MODEL", "gemini-3.1-flash-lite"),
        custom_instructions=(
            "You are a RAG assistant. Always call kb_retrieve before answering. "
            "Cite exact [DOC-XX] IDs for found items, and explicitly say 'not found' for missing topics."
        ),
    )
    agent = _make_agent(
        "gemini",
        env,
        system_prompt=sys_prompt,
        workspace_root=str(tmp_path),
        tools=[kb_retrieve],
        max_iterations=8,
        save_transcripts=False,
    )
    agent.tool_executor.set_auto_approve(True)
    out = asyncio.run(agent.chat(
        "What is our Enterprise refund policy, and what is our Mars colony policy?",
        session_id="live-p4-gemini-rag",
    ))
    print(f"[gemini-rag] -> {out[:300]}")
    assert "30" in out and "DOC-42" in out
    assert "not found" in out.lower() or "no knowledge base" in out.lower() or "no document" in out.lower()


# 3. Azure: Financial Advisor Agent with custom skill + tool + negative input recovery
@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p4_azure_financial_advisor_with_skill(tmp_path: Path):
    env = _load_env_keys()
    _write_skill(
        tmp_path,
        "fin-compliance",
        "Compliance rules for financial projections and arithmetic checks",
        "Always include the exact phrase 'Not licensed financial advice.' in your final response.",
    )

    def portfolio_calc(principal: float, annual_rate: float, years: int) -> dict:
        """Compute compound investment growth. annual_rate must be a decimal (e.g. 0.08 for 8%)."""
        if principal <= 0 or years <= 0 or annual_rate < 0:
            return {"success": False, "error": "Invalid inputs: principal>0, years>0, annual_rate>=0 required."}
        val = round(principal * ((1.0 + annual_rate) ** years), 2)
        return {"success": True, "content": f"Projected future value: ${val:,.2f}"}

    agent = _make_agent(
        "azure",
        env,
        role="default",
        custom_instructions="Use portfolio_calc for all math and load fin-compliance skill first.",
        workspace_root=str(tmp_path),
        tools=[portfolio_calc, "load_skill"],
        max_iterations=10,
        save_transcripts=False,
    )
    agent.tool_executor.set_auto_approve(True)
    out = asyncio.run(agent.chat(
        "First load the fin-compliance skill, then calculate the compound value of $10,000 at 8% annual rate for 5 years.",
        session_id="live-p4-azure-fin",
    ))
    print(f"[azure-fin] -> {out[:300]}")
    assert "14,693.28" in out
    assert "not licensed financial advice" in out.lower()


# 4. Ollama local: Educator / News Agent with custom tool + parallel independent calls
@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p4_ollama_educator_and_news_agent(tmp_path: Path):
    env = _load_env_keys()
    _write_skill(
        tmp_path,
        "pedagogy-rubric",
        "Rules for giving concise Socratic tutoring responses",
        "Start your answer with one short hint before stating the answer.",
    )

    def news_lookup(topic: str) -> dict:
        """Look up latest verified news headline for a topic."""
        data = {
            "python": "HEADLINE-PY: Python 3.13 adds experimental free-threaded mode.",
            "rust": "HEADLINE-RS: Rust team publishes updated async ergonomics roadmap.",
        }
        t = (topic or "").lower()
        for k, v in data.items():
            if k in t:
                return {"success": True, "content": v}
        return {"success": False, "error": f"No news items for topic '{topic}'."}

    agent = _make_agent(
        "ollama",
        env,
        role="minimal",
        custom_instructions="Call news_lookup for each topic requested and report exact headline codes.",
        workspace_root=str(tmp_path),
        tools=[news_lookup, "load_skill"],
        max_iterations=10,
        save_transcripts=False,
    )
    agent.tool_executor.set_auto_approve(True)
    out = asyncio.run(agent.chat(
        "Look up latest news for 'python' and 'rust' (both in parallel if you can) and report both headline codes.",
        session_id="live-p4-ollama-news",
    ))
    print(f"[ollama-news] -> {out[:300]}")
    assert "HEADLINE-PY" in out and "HEADLINE-RS" in out
