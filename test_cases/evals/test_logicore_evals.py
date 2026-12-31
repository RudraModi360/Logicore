"""20-scenario DeepEval evaluation suite for Logicore (Ollama, Groq, Azure).

Run live evaluations with:
    LOGICORE_LIVE_TESTS=1 deepeval test run test_cases/evals/test_logicore_evals.py -v

Optional filters:
    LOGICORE_EVAL_PROVIDERS=ollama,groq
    LOGICORE_EVAL_DIFFICULTY=easy,intermediate,complex
    LOGICORE_EVAL_JUDGE=gemini   # or groq, ollama, azure
    LOGICORE_EVAL_THRESHOLD=0.6
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest
from dotenv import load_dotenv

from deepeval import assert_test
from deepeval.test_case import ConversationalTestCase, LLMTestCase, ToolCall, Turn

from test_cases.evals.fixtures import (
    get_tools_by_name,
    reset_flaky_state,
    seed_skills,
    seed_workspace,
)
from test_cases.evals.metrics import (
    build_easy_metrics,
    build_multi_turn_metrics,
    build_skill_and_complex_metrics,
    build_tool_metrics,
)

load_dotenv()

DATASET_PATH = Path(__file__).parent / "dataset.json"
SCENARIOS: List[Dict[str, Any]] = json.loads(DATASET_PATH.read_text(encoding="utf-8"))

LIVE = os.environ.get("LOGICORE_LIVE_TESTS") == "1"
EVAL_THRESHOLD = float(os.environ.get("LOGICORE_EVAL_THRESHOLD", "0.6"))
PROVIDER_FILTER = {
    p.strip().lower()
    for p in (os.environ.get("LOGICORE_EVAL_PROVIDERS") or "").split(",")
    if p.strip()
}
DIFFICULTY_FILTER = {
    d.strip().lower()
    for d in (os.environ.get("LOGICORE_EVAL_DIFFICULTY") or "").split(",")
    if d.strip()
}
OVERRIDE_PROVIDER = (os.environ.get("LOGICORE_EVAL_OVERRIDE_PROVIDER") or "").strip().lower()


def _ollama_reachable() -> bool:
    try:
        import ollama

        listed = ollama.Client(timeout=3.0).list()
        models = (
            listed.get("models")
            if isinstance(listed, dict)
            else getattr(listed, "models", [])
        )
        return bool(models)
    except Exception:
        return False


def _load_env_keys() -> Dict[str, str]:
    """Load env vars from process env, repo .env, and optional sibling Experiments/.env."""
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


ENV_KEYS = _load_env_keys()


def _azure_configured() -> bool:
    return bool(
        (ENV_KEYS.get("AZURE_API_KEY") or ENV_KEYS.get("AZURE_OPENAI_API_KEY"))
        and (
            ENV_KEYS.get("AZURE_API_ENDPOINT")
            or ENV_KEYS.get("AZURE_OPENAI_ENDPOINT")
            or ENV_KEYS.get("AZURE_ENDPOINT")
        )
    )


def _model_for_provider(provider: str) -> str:
    if provider == "groq":
        return ENV_KEYS.get("LOGICORE_GROQ_MODEL", "qwen/qwen3.8-27b")
    if provider == "ollama":
        return ENV_KEYS.get("LOGICORE_OLLAMA_MODEL", "nemotron-3.5-bolt:e4b")
    if provider == "azure":
        return (
            ENV_KEYS.get("LOGICORE_AZURE_MODEL")
            or ENV_KEYS.get("AZURE_OPENAI_DEPLOYMENT")
            or "DeepSeek-V4.1-Flash-1017"
        )
    if provider == "gemini":
        return ENV_KEYS.get("LOGICORE_GEMINI_MODEL", "gemini-3.1-flash-lite")
    raise ValueError(f"Unsupported provider: {provider}")


def _extract_tools_called(
    agent: Any,
    session_id: str,
    recorded_calls: List[ToolCall],
) -> List[ToolCall]:
    if recorded_calls:
        return list(recorded_calls)
    # Fallback: parse session-scoped execution log strings ("Tool <name> SUCCEEDED/FAILED")
    calls: List[ToolCall] = []
    for entry in agent.get_execution_summary(session_id=session_id) or []:
        if not isinstance(entry, str):
            continue
        m = re.match(r"^Tool\s+([A-Za-z0-9_.\-]+)\s+(SUCCEEDED|FAILED)(.*)$", entry.strip())
        if not m:
            continue
        name, status, tail = m.group(1), m.group(2), m.group(3)
        calls.append(ToolCall(name=name, output=f"{status}{tail}"))
    return calls


def _attach_tool_recorder(agent: Any, recorded_calls: List[ToolCall]) -> None:
    """Capture exact tool name, args, and output via Agent's native callbacks.

    Logicore invokes ``on_tool_start(session_id, name, args)`` and
    ``on_tool_end(session_id, name, result)``.
    """
    latest_args: Dict[str, Dict[str, Any]] = {}

    def _on_tool_start(_session_id: str, name: str, args: Any = None) -> None:
        arg_dict = args if isinstance(args, dict) else ({"raw": str(args)} if args is not None else {})
        latest_args[str(name)] = arg_dict

    def _on_tool_end(_session_id: str, name: str, result: Any = None) -> None:
        key = str(name)
        arg_dict = latest_args.pop(key, {})
        out = result if isinstance(result, (str, dict, list, int, float, bool)) else str(result)
        recorded_calls.append(ToolCall(name=key, input_parameters=arg_dict, output=out))

    def _on_tool_approval(*_args: Any, **_kwargs: Any) -> bool:
        # Never block on interactive stdin during automated DeepEval runs.
        return False

    if hasattr(agent, "set_callbacks"):
        agent.set_callbacks(
            on_tool_start=_on_tool_start,
            on_tool_end=_on_tool_end,
            on_tool_approval=_on_tool_approval,
        )


def _effective_provider(scenario: Dict[str, Any]) -> str:
    return OVERRIDE_PROVIDER or scenario["provider"]


def _check_skip_reason(scenario: Dict[str, Any]) -> str | None:
    if not LIVE:
        return "Set LOGICORE_LIVE_TESTS=1 to run live DeepEval scenarios."
    provider = _effective_provider(scenario)
    difficulty = scenario["difficulty"]
    if PROVIDER_FILTER and provider not in PROVIDER_FILTER:
        return f"Filtered out by LOGICORE_EVAL_PROVIDERS={PROVIDER_FILTER}"
    if DIFFICULTY_FILTER and difficulty not in DIFFICULTY_FILTER:
        return f"Filtered out by LOGICORE_EVAL_DIFFICULTY={DIFFICULTY_FILTER}"
    if provider == "groq" and not ENV_KEYS.get("GROQ_API_KEY"):
        return "GROQ_API_KEY is not set."
    if provider == "gemini" and not ENV_KEYS.get("GEMINI_API_KEY"):
        return "GEMINI_API_KEY is not set."
    if provider == "azure" and not _azure_configured():
        return "Azure OpenAI credentials are not configured."
    if provider == "ollama" and not _ollama_reachable():
        return "Local Ollama server is unreachable or has no models installed."
    return None


def _build_agent(scenario: Dict[str, Any], tmp_path: Path):
    from logicore import Agent

    provider = _effective_provider(scenario)
    model = _model_for_provider(provider)
    tools: List[Any] = get_tools_by_name(scenario.get("custom_tools", []))
    tools.extend(scenario.get("builtin_tools", []))

    ws_dir = seed_workspace(tmp_path) if scenario.get("needs_workspace") else None
    skills_dir = seed_skills(tmp_path) if scenario.get("skills") else None

    agent_kwargs: Dict[str, Any] = {"provider": provider, "model": model, "max_iterations": 12}
    if provider == "azure":
        agent_kwargs["api_key"] = ENV_KEYS.get("AZURE_API_KEY") or ENV_KEYS.get("AZURE_OPENAI_API_KEY")
        agent_kwargs["endpoint"] = (
            ENV_KEYS.get("AZURE_API_ENDPOINT")
            or ENV_KEYS.get("AZURE_OPENAI_ENDPOINT")
            or ENV_KEYS.get("AZURE_ENDPOINT")
        )
    elif provider == "groq":
        agent_kwargs["api_key"] = ENV_KEYS.get("GROQ_API_KEY")
        # Groq-only optimization: compact system prompt (<100 lines) to stay within free-tier TPM/RPM limits.
        ws_note = f"\nWorkspace root: {ws_dir}\n" if ws_dir is not None else ""
        agent_kwargs["system_prompt"] = (
            "You are a concise, accurate AI assistant.\n"
            "Use the provided tools when needed, follow any loaded skill instructions exactly,\n"
            f"and report only verified facts and tool outputs.{ws_note}"
        )
    elif provider == "gemini":
        agent_kwargs["api_key"] = ENV_KEYS.get("GEMINI_API_KEY")

    agent = Agent(**agent_kwargs).configure_context(save_transcripts=False)
    if ws_dir is not None and provider != "groq":
        # Ensure the model knows the active temp workspace root for file tools.
        agent.default_system_message = (
            f"{agent.default_system_message}\n\nActive workspace directory: {ws_dir}\n"
            "Use paths inside this workspace directory for file tools."
        )
    if provider == "ollama":
        agent.configure_reasoning("off")

    if tools or ws_dir is not None:
        agent.configure_tools(
            tools=tools,
            workspace_root=str(ws_dir) if ws_dir is not None else None,
        )
    # Pre-approve explicit scenario tools for non-interactive runs, except negative safety boundary checks.
    allowed_set = (
        set()
        if scenario.get("category") == "safety_boundary"
        else {t if isinstance(t, str) else t.__name__ for t in tools}
    )
    agent.configure_permissions(
        allow_tools=allowed_set,
        approval_timeout=5.0,
        workspace_root=str(ws_dir) if ws_dir is not None else None,
    )
    if skills_dir is not None:
        agent.configure_skills(
            skills=scenario.get("skills", []),
            skill_roots=[str(skills_dir)],
        )
    return agent


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s["id"] for s in SCENARIOS])
def test_logicore_scenario(scenario: Dict[str, Any], tmp_path: Path) -> None:
    reason = _check_skip_reason(scenario)
    if reason:
        pytest.skip(reason)

    reset_flaky_state()
    agent = _build_agent(scenario, tmp_path)
    recorded_calls: List[ToolCall] = []
    _attach_tool_recorder(agent, recorded_calls)
    session_id = f"eval-{scenario['id']}"

    if scenario["kind"] == "multi_turn":
        async def _run_turns() -> List[Turn]:
            turns: List[Turn] = []
            for user_msg in scenario["turns"]:
                start_idx = len(recorded_calls)
                turns.append(Turn(role="user", content=user_msg))
                reply = await agent.chat(user_msg, session_id=session_id)
                turn_tools = recorded_calls[start_idx:]
                turns.append(
                    Turn(
                        role="assistant",
                        content=str(reply or ""),
                        tools_called=turn_tools,
                    )
                )
            return turns

        turns = asyncio.run(_run_turns())
        test_case = ConversationalTestCase(
            turns=turns,
            expected_outcome=scenario["expected_output"],
        )
        assert_test(test_case=test_case, metrics=build_multi_turn_metrics(EVAL_THRESHOLD))
        return

    async def _run_single() -> str:
        return str(await agent.chat(scenario["input"], session_id=session_id) or "")

    actual_output = asyncio.run(_run_single())
    tools_called = _extract_tools_called(agent, session_id, recorded_calls)
    expected_tools = [ToolCall(name=n) for n in scenario.get("expected_tools", [])]

    test_case = LLMTestCase(
        input=scenario["input"],
        actual_output=actual_output,
        expected_output=scenario["expected_output"],
        tools_called=tools_called,
        expected_tools=expected_tools,
    )

    if scenario["difficulty"] == "easy" and not expected_tools:
        metrics = build_easy_metrics(EVAL_THRESHOLD)
    elif scenario["difficulty"] == "easy" or (
        scenario["difficulty"] == "intermediate" and not scenario.get("skills")
    ):
        metrics = build_tool_metrics(EVAL_THRESHOLD, check_tool_args=bool(expected_tools))
    else:
        metrics = build_skill_and_complex_metrics(
            EVAL_THRESHOLD,
            expect_tools=bool(expected_tools),
        )

    assert_test(test_case=test_case, metrics=metrics)
