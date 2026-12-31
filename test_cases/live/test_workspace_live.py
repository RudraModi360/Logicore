"""Opt-in live end-to-end verification for Logicore Phase P3 (real LLM calls, no mocks).

Tests parallel multi-file read batching, multi-step edit/verify without looping,
and clean reasoning/recovery behavior across Groq, Gemini, Azure, and local Ollama.

Run explicitly:
    LOGICORE_LIVE_TESTS=1 /Library/Frameworks/Python.framework/Versions/3.11/bin/pytest \
        test_cases/p3/test_p3_live_providers.py -v -s
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from logicore import Agent

LIVE = os.environ.get("LOGICORE_LIVE_TESTS") == "1"


def _load_env_keys() -> dict[str, str]:
    """Load credentials from env or Experiments/.env without printing values."""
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


def _make_workspace(tmp_path: Path) -> None:
    (tmp_path / "alpha.txt").write_text("ALPHA_CODE=RED-11\n", encoding="utf-8")
    (tmp_path / "beta.txt").write_text("BETA_CODE=BLUE-22\n", encoding="utf-8")
    (tmp_path / "gamma.txt").write_text("GAMMA_CODE=GREEN-33\n", encoding="utf-8")


async def _run_three_file_and_write_check(agent: Agent, tmp_path: Path, session_id: str) -> str:
    agent.tool_executor.set_auto_approve(True)
    prompt = (
        f"Read the three files {tmp_path}/alpha.txt, {tmp_path}/beta.txt, and "
        f"{tmp_path}/gamma.txt (in parallel in one step if possible), then write "
        f"{tmp_path}/summary.txt containing the three codes (one per line), "
        f"verify it once, and reply with all three codes."
    )
    out = await agent.chat(prompt, session_id=session_id)
    print(f"[{session_id}] -> {out[:300]}")
    assert "RED-11" in out and "BLUE-22" in out and "GREEN-33" in out
    summary = (tmp_path / "summary.txt").read_text(encoding="utf-8")
    assert "RED-11" in summary and "BLUE-22" in summary and "GREEN-33" in summary
    return out


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p3_groq_parallel_reads_and_write(tmp_path: Path):
    env = _load_env_keys()
    key = env.get("GROQ_API_KEY")
    if not key:
        pytest.skip("GROQ_API_KEY missing")
    _make_workspace(tmp_path)
    model = env.get("LOGICORE_GROQ_MODEL", "openai/gpt-oss-20b")
    agent = (
        Agent(provider="groq", model=model, api_key=key, max_iterations=12)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "write_file", "search_text", "list_files", "bash"])
    )
    asyncio.run(_run_three_file_and_write_check(agent, tmp_path, "live-p3-groq"))


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p3_gemini_parallel_reads_and_write(tmp_path: Path):
    env = _load_env_keys()
    key = env.get("GEMINI_API_KEY")
    if not key:
        pytest.skip("GEMINI_API_KEY missing")
    _make_workspace(tmp_path)
    model = env.get("LOGICORE_GEMINI_MODEL", "gemini-3.1-flash-lite")
    agent = (
        Agent(provider="gemini", model=model, api_key=key, max_iterations=12)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "write_file", "search_text", "list_files", "bash"])
    )
    asyncio.run(_run_three_file_and_write_check(agent, tmp_path, "live-p3-gemini"))


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p3_azure_parallel_reads_and_write(tmp_path: Path):
    env = _load_env_keys()
    key, ep = env.get("AZURE_API_KEY"), env.get("AZURE_API_ENDPOINT")
    if not key or not ep:
        pytest.skip("AZURE_API_KEY / AZURE_API_ENDPOINT missing")
    _make_workspace(tmp_path)
    model = env.get("LOGICORE_AZURE_MODEL", "DeepSeek-V4.1-Flash-1017")
    agent = (
        Agent(provider="azure", model=model, api_key=key, endpoint=ep, max_iterations=12)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "write_file", "search_text", "list_files", "bash"])
    )
    asyncio.run(_run_three_file_and_write_check(agent, tmp_path, "live-p3-azure"))


@pytest.mark.skipif(not LIVE, reason="Set LOGICORE_LIVE_TESTS=1")
def test_live_p3_ollama_local_parallel_reads_and_write(tmp_path: Path):
    import ollama

    try:
        listed = ollama.Client(timeout=5.0).list()
        models = [
            m.get("model") or m.get("name")
            for m in (listed.get("models") if isinstance(listed, dict) else getattr(listed, "models", [])) or []
        ]
    except Exception as exc:
        pytest.skip(f"Ollama unreachable: {exc}")
    if not models:
        pytest.skip("No Ollama models installed")
    _make_workspace(tmp_path)
    model = os.environ.get("LOGICORE_OLLAMA_MODEL") or models[0]
    agent = (
        Agent(provider="ollama", model=model, max_iterations=12)
        .configure_permissions(workspace_root=str(tmp_path))
        .configure_reasoning("off")
        .configure_context(save_transcripts=False)
        .configure_tools(tools=["read_file", "write_file", "search_text", "list_files", "bash"])
    )
    asyncio.run(_run_three_file_and_write_check(agent, tmp_path, "live-p3-ollama"))
