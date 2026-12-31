"""Shared multi-provider helper for Logicore examples.

Supports all four verified providers with one consistent CLI interface:
  - azure  : DeepSeek-V4.1-Flash-1017 (AZURE_API_KEY + AZURE_API_ENDPOINT)
  - gemini : gemini-3.5-flash-lite    (GEMINI_API_KEY)
  - groq   : qwen/qwen3.8-27b         (GROQ_API_KEY)
  - ollama : nemotron-3.5-bolt:e4b    (local Ollama server)
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_MODELS: Dict[str, str] = {
    "azure": "DeepSeek-V4.1-Flash-1017",
    "gemini": "gemini-3.5-flash-lite",
    "groq": "qwen/qwen3.8-27b",
    "ollama": "nemotron-3.5-bolt:e4b",
}

# Recommended task-complexity tier per provider to avoid rate limits & reasoning overruns.
PROVIDER_COMPLEXITY_TIERS: Dict[str, str] = {
    "azure": "complex",      # High-reasoning autonomous multi-step workflows
    "gemini": "complex",     # Fast, high-quota tool chaining & RAG
    "groq": "easy-medium",   # Keep lean prompts & 1-3 tools to stay under 8k TPM
    "ollama": "easy-medium", # Local inference; avoid heavy multi-file autonomous loops
}


def load_env_with_fallbacks() -> Dict[str, str]:
    """Load env vars from process env, repo .env, and optional sibling Experiments/.env."""
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:
        pass

    vals = dict(os.environ)
    sibling = Path(__file__).resolve().parent.parent.parent / "Experiments" / ".env"
    if sibling.is_file():
        for line in sibling.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            if not vals.get(k):
                vals[k] = v.strip().strip('"').strip("'")
    return vals


def add_provider_args(parser: argparse.ArgumentParser, default_provider: str = "gemini") -> None:
    """Attach standard --provider, --model, and --prompt flags to any example CLI."""
    parser.add_argument(
        "--provider",
        choices=sorted(DEFAULT_MODELS.keys()),
        default=default_provider,
        help="LLM provider to run against (default: %(default)s)",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Optional model override (defaults to verified model per provider)",
    )
    parser.add_argument(
        "--prompt",
        default=None,
        help="Run a single non-interactive prompt and exit",
    )


def create_configured_agent(
    provider: str,
    model: Optional[str] = None,
    *,
    system_prompt: Optional[str] = None,
    tools: Optional[list] = None,
    skills: Optional[list] = None,
    skill_roots: Optional[list[str]] = None,
    workspace_root: Optional[str] = None,
    allow_tools: Optional[set[str]] = None,
    max_iterations: int = 15,
    save_transcripts: bool = False,
):
    """Build a minimal, cleanly configured Logicore Agent for any of the 4 providers."""
    from logicore import Agent
    from logicore.gateway.policies import RetryPolicy

    env = load_env_with_fallbacks()
    prov = provider.lower().strip()
    chosen_model = model or env.get(f"LOGICORE_{prov.upper()}_MODEL") or DEFAULT_MODELS.get(prov)

    kwargs: Dict[str, Any] = {
        "provider": prov,
        "model": chosen_model,
        "max_iterations": max_iterations,
    }
    if prov == "azure":
        kwargs["api_key"] = env.get("AZURE_API_KEY") or env.get("AZURE_OPENAI_API_KEY")
        kwargs["endpoint"] = (
            env.get("AZURE_API_ENDPOINT")
            or env.get("AZURE_OPENAI_ENDPOINT")
            or env.get("AZURE_ENDPOINT")
        )
    elif prov == "gemini":
        kwargs["api_key"] = env.get("GEMINI_API_KEY")
    elif prov == "groq":
        kwargs["api_key"] = env.get("GROQ_API_KEY")
        if system_prompt is None:
            ws_note = f"\nActive workspace directory: {workspace_root}\n" if workspace_root else ""
            kwargs["system_prompt"] = (
                "You are a concise, accurate production engineering assistant.\n"
                "Use tools only when needed, cite verified outputs, and never invent data."
                f"{ws_note}"
            )

    if system_prompt is not None:
        kwargs["system_prompt"] = system_prompt

    agent = Agent(**kwargs).configure_context(save_transcripts=save_transcripts)
    if prov == "ollama":
        agent.configure_reasoning("off")

    if workspace_root and prov != "groq":
        agent.default_system_message = (
            f"{agent.default_system_message}\n\n"
            f"Active workspace directory: {workspace_root}\n"
            "Use paths inside this workspace directory for file tools."
        )

    if tools or workspace_root:
        agent.configure_tools(tools=tools or [], workspace_root=workspace_root)
    if allow_tools is not None or workspace_root:
        agent.configure_permissions(
            allow_tools=allow_tools,
            approval_timeout=15.0,
            workspace_root=workspace_root,
        )
    if skills or skill_roots:
        agent.configure_skills(skills=skills, skill_roots=skill_roots)

    # Explicit resilient retry policy for transient gateway errors (429/502/503/504).
    if hasattr(agent.gateway, "retry_policy"):
        agent.gateway.retry_policy = RetryPolicy(max_attempts=3, base_delay=1.0, max_delay=20.0)

    return agent
