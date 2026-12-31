"""Shared DeepEval judge model factory and metric definitions for Logicore evals.

Judge model selection (via ``LOGICORE_EVAL_JUDGE`` env var):
- ``gemini`` (default if ``GEMINI_API_KEY`` is set): uses ``GeminiModel`` (``gemini-2.5-flash``)
- ``ollama`` (default fallback when no Gemini key): uses ``OllamaModel`` (``nemotron-3.5-bolt:e4b``)
- ``groq``: uses Logicore's own Groq ``ProviderGateway`` via ``DeepEvalBaseLLM``
- ``azure``: uses ``AzureOpenAIModel`` when Azure OpenAI env vars are configured
"""

from __future__ import annotations

import asyncio
import os
from functools import lru_cache
from typing import Any, List, Optional

from deepeval.metrics import (
    AnswerRelevancyMetric,
    ArgumentCorrectnessMetric,
    ConversationCompletenessMetric,
    ConversationalGEval,
    GEval,
    TaskCompletionMetric,
    ToolCorrectnessMetric,
    TurnRelevancyMetric,
)
from deepeval.models import AzureOpenAIModel, DeepEvalBaseLLM, GeminiModel, OllamaModel
from deepeval.test_case import MultiTurnParams, SingleTurnParams


class _LogicoreGroqJudge(DeepEvalBaseLLM):
    """Lightweight DeepEvalBaseLLM wrapper backed by Logicore's Groq provider."""

    def __init__(self, model: Optional[str] = None):
        self._model_name = model or os.environ.get("LOGICORE_EVAL_GROQ_JUDGE_MODEL", "openai/gpt-oss-20b")
        self._provider = None

    def load_model(self):
        if self._provider is None:
            from logicore.providers import create_provider

            self._provider = create_provider("groq", self._model_name)
        return self._provider

    def generate(self, prompt: str) -> str:
        from logicore.gateway import get_resilient_gateway

        gateway = get_resilient_gateway(self.load_model())

        async def _call() -> str:
            resp = await gateway.chat(
                [{"role": "user", "content": prompt}],
                max_tokens=1024,
                temperature=0.0,
            )
            return str(resp.content or "")

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_call())

        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, _call()).result()

    async def a_generate(self, prompt: str) -> str:
        from logicore.gateway import get_resilient_gateway

        gateway = get_resilient_gateway(self.load_model())
        resp = await gateway.chat(
            [{"role": "user", "content": prompt}],
            max_tokens=1024,
            temperature=0.0,
        )
        return str(resp.content or "")

    def get_model_name(self) -> str:
        return f"groq:{self._model_name}"


def _load_env_keys() -> dict[str, str]:
    from pathlib import Path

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


class _LogicoreAzureJudge(DeepEvalBaseLLM):
    """Lightweight DeepEvalBaseLLM wrapper backed by Logicore's Azure AI Foundry provider."""

    def __init__(self, model: Optional[str] = None):
        env = _load_env_keys()
        self._model_name = (
            model
            or env.get("LOGICORE_EVAL_AZURE_MODEL")
            or env.get("LOGICORE_AZURE_MODEL")
            or "DeepSeek-V4.1-Flash-1017"
        )
        self._api_key = env.get("AZURE_API_KEY") or env.get("AZURE_OPENAI_API_KEY")
        self._endpoint = (
            env.get("AZURE_API_ENDPOINT")
            or env.get("AZURE_OPENAI_ENDPOINT")
            or env.get("AZURE_ENDPOINT")
        )
        self._provider = None

    def load_model(self):
        if self._provider is None:
            from logicore.providers import create_provider

            self._provider = create_provider(
                "azure",
                self._model_name,
                api_key=self._api_key,
                endpoint=self._endpoint,
            )
        return self._provider

    def generate(self, prompt: str) -> str:
        from logicore.gateway import get_resilient_gateway

        gateway = get_resilient_gateway(self.load_model())

        async def _call() -> str:
            resp = await gateway.chat(
                [{"role": "user", "content": prompt}],
                max_tokens=1536,
                temperature=0.0,
            )
            return str(resp.content or "")

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(_call())

        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, _call()).result()

    async def a_generate(self, prompt: str) -> str:
        from logicore.gateway import get_resilient_gateway

        gateway = get_resilient_gateway(self.load_model())
        resp = await gateway.chat(
            [{"role": "user", "content": prompt}],
            max_tokens=1536,
            temperature=0.0,
        )
        return str(resp.content or "")

    def get_model_name(self) -> str:
        return f"azure:{self._model_name}"


@lru_cache(maxsize=1)
def get_judge_model() -> Any:
    """Resolve and cache the DeepEval judge model from environment configuration."""
    from dotenv import load_dotenv

    load_dotenv()
    env = _load_env_keys()
    choice = (env.get("LOGICORE_EVAL_JUDGE") or "").strip().lower()

    if not choice:
        if (env.get("AZURE_API_KEY") or env.get("AZURE_OPENAI_API_KEY")) and (
            env.get("AZURE_API_ENDPOINT") or env.get("AZURE_OPENAI_ENDPOINT") or env.get("AZURE_ENDPOINT")
        ):
            choice = "azure"
        elif env.get("GEMINI_API_KEY"):
            choice = "gemini"
        elif env.get("GROQ_API_KEY"):
            choice = "groq"
        else:
            choice = "ollama"

    if choice == "gemini":
        model_name = env.get("LOGICORE_EVAL_GEMINI_MODEL", "gemini-2.5-flash")
        return GeminiModel(model=model_name, api_key=env.get("GEMINI_API_KEY"), temperature=0.0)
    if choice == "groq":
        return _LogicoreGroqJudge()
    if choice == "azure":
        return _LogicoreAzureJudge()
    if choice == "ollama":
        model_name = env.get("LOGICORE_EVAL_OLLAMA_JUDGE_MODEL") or env.get(
            "LOGICORE_OLLAMA_MODEL", "nemotron-3.5-bolt:e4b"
        )
        base_url = env.get("OLLAMA_HOST", "http://localhost:11434")
        return OllamaModel(model=model_name, base_url=base_url, temperature=0.0)

    raise ValueError(f"Unsupported LOGICORE_EVAL_JUDGE={choice!r}; expected gemini, groq, azure, or ollama.")


def build_easy_metrics(threshold: float = 0.6) -> List[Any]:
    judge = get_judge_model()
    return [
        AnswerRelevancyMetric(threshold=threshold, model=judge, include_reason=True),
        GEval(
            name="TaskCorrectness",
            criteria=(
                "Determine whether the actual output is semantically accurate, concisely satisfies the user's "
                "request, and covers the key facts or required format in the expected output. Do NOT penalize "
                "harmless paraphrasing, wording differences, or JSON whitespace."
            ),
            evaluation_params=[
                SingleTurnParams.INPUT,
                SingleTurnParams.ACTUAL_OUTPUT,
                SingleTurnParams.EXPECTED_OUTPUT,
            ],
            threshold=threshold,
            model=judge,
        ),
    ]


def build_tool_metrics(threshold: float = 0.6, check_tool_args: bool = True) -> List[Any]:
    judge = get_judge_model()
    metrics: List[Any] = [
        ToolCorrectnessMetric(threshold=threshold, model=judge, should_consider_ordering=False),
        AnswerRelevancyMetric(threshold=threshold, model=judge, include_reason=True),
        GEval(
            name="ToolResultAccuracy",
            criteria=(
                "Determine whether the assistant accurately used the tool results to answer the user's prompt "
                "and matches the key facts, numbers, or actions described in the expected output. Do NOT penalize "
                "harmless paraphrasing or formatting differences when the facts and values are correct."
            ),
            evaluation_params=[
                SingleTurnParams.INPUT,
                SingleTurnParams.ACTUAL_OUTPUT,
                SingleTurnParams.EXPECTED_OUTPUT,
            ],
            threshold=threshold,
            model=judge,
        ),
    ]
    if check_tool_args:
        metrics.append(ArgumentCorrectnessMetric(threshold=threshold, model=judge, include_reason=True))
    return metrics


def build_skill_and_complex_metrics(threshold: float = 0.6, expect_tools: bool = False) -> List[Any]:
    judge = get_judge_model()
    metrics: List[Any] = [
        AnswerRelevancyMetric(threshold=threshold, model=judge, include_reason=True),
        GEval(
            name="ScenarioRubric",
            criteria=(
                "Evaluate whether the assistant fully completed the task according to the user request, "
                "followed any required skill/policy/safety rules, avoided hallucinating unverified facts, "
                "and satisfied the essential requirements in the expected output."
            ),
            evaluation_params=[
                SingleTurnParams.INPUT,
                SingleTurnParams.ACTUAL_OUTPUT,
                SingleTurnParams.EXPECTED_OUTPUT,
            ],
            threshold=threshold,
            model=judge,
        ),
    ]
    if expect_tools:
        metrics.append(ToolCorrectnessMetric(threshold=threshold, model=judge, should_consider_ordering=False))
    return metrics


def build_multi_turn_metrics(threshold: float = 0.6) -> List[Any]:
    judge = get_judge_model()
    return [
        ConversationCompletenessMetric(threshold=threshold, model=judge, include_reason=True),
        TurnRelevancyMetric(threshold=threshold, model=judge, include_reason=True),
        ConversationalGEval(
            name="MultiTurnQuality",
            criteria=(
                "Determine whether the assistant respected user preferences, maintained context across turns, "
                "and accurately satisfied the final user request."
            ),
            evaluation_params=[MultiTurnParams.ROLE, MultiTurnParams.CONTENT],
            threshold=threshold,
            model=judge,
        ),
    ]
