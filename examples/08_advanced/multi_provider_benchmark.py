"""Multi-Provider Live Comparison Benchmark (Azure, Gemini, Groq, Ollama).

Runs the same real-world tool-calling scenario across all four configured providers,
recording latency, tool calls executed, pass/fail accuracy, and error details.

Run:
    python examples/08_advanced/multi_provider_benchmark.py
    python examples/08_advanced/multi_provider_benchmark.py --providers azure gemini
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Dict, List

from examples._common import DEFAULT_MODELS, create_configured_agent, load_env_with_fallbacks


def calculate_sla_credit(downtime_minutes: int, monthly_fee_usd: float) -> str:
    """Calculate SLA service credit USD based on monthly downtime minutes and fee."""
    mins = max(0, int(downtime_minutes))
    fee = max(0.0, float(monthly_fee_usd))
    if mins <= 43:
        pct = 0.0
    elif mins <= 180:
        pct = 0.10
    else:
        pct = 0.25
    return json.dumps({"downtime_minutes": mins, "credit_pct": pct * 100, "credit_usd": round(fee * pct, 2)})


TASK_PROMPT = (
    "A customer on a $2,000/month plan experienced 95 minutes of downtime. "
    "Use calculate_sla_credit to compute their credit percentage and USD amount, "
    "and answer in one concise sentence."
)


async def run_one(provider: str) -> Dict[str, object]:
    env = load_env_with_fallbacks()
    if provider == "azure" and not (
        (env.get("AZURE_API_KEY") or env.get("AZURE_OPENAI_API_KEY"))
        and (env.get("AZURE_API_ENDPOINT") or env.get("AZURE_OPENAI_ENDPOINT"))
    ):
        return {"provider": provider, "model": DEFAULT_MODELS[provider], "status": "SKIPPED", "latency_s": 0.0, "tools": [], "detail": "Azure credentials not set"}
    if provider == "gemini" and not env.get("GEMINI_API_KEY"):
        return {"provider": provider, "model": DEFAULT_MODELS[provider], "status": "SKIPPED", "latency_s": 0.0, "tools": [], "detail": "GEMINI_API_KEY not set"}
    if provider == "groq" and not env.get("GROQ_API_KEY"):
        return {"provider": provider, "model": DEFAULT_MODELS[provider], "status": "SKIPPED", "latency_s": 0.0, "tools": [], "detail": "GROQ_API_KEY not set"}

    called_tools: List[str] = []
    agent = create_configured_agent(
        provider=provider,
        tools=[calculate_sla_credit],
        allow_tools={"calculate_sla_credit"},
    )
    agent.set_callbacks(
        on_tool_end=lambda _sid, name, _res: called_tools.append(str(name)),
        on_tool_approval=lambda *_a, **_kw: False,
    )

    t0 = time.perf_counter()
    try:
        reply = str(await agent.chat(TASK_PROMPT, session_id=f"bench-{provider}") or "")
        elapsed = time.perf_counter() - t0
        ok = ("calculate_sla_credit" in called_tools) and ("200" in reply) and ("10" in reply)
        return {
            "provider": provider,
            "model": agent.model_name,
            "status": "PASS" if ok else "FAIL",
            "latency_s": round(elapsed, 2),
            "tools": called_tools,
            "detail": reply.replace("\n", " ")[:120],
        }
    except Exception as exc:
        return {
            "provider": provider,
            "model": DEFAULT_MODELS[provider],
            "status": "ERROR",
            "latency_s": round(time.perf_counter() - t0, 2),
            "tools": called_tools,
            "detail": f"{type(exc).__name__}: {exc}",
        }
    finally:
        await agent.cleanup()


async def main_async(providers: List[str]) -> None:
    print(f"Benchmarking task across: {', '.join(providers)}\n")
    rows = []
    for p in providers:
        row = await run_one(p)
        rows.append(row)
        print(f"[{row['status']:7s}] {row['provider']:6s} ({row['model']})  {row['latency_s']:5.2f}s  tools={row['tools']}  | {row['detail']}")

    passed = sum(1 for r in rows if r["status"] == "PASS")
    print(f"\nSummary: {passed}/{len(rows)} passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Logicore Multi-Provider Live Benchmark")
    parser.add_argument(
        "--providers",
        nargs="+",
        choices=("azure", "gemini", "groq", "ollama"),
        default=["azure", "gemini", "groq", "ollama"],
    )
    args = parser.parse_args()
    asyncio.run(main_async(args.providers))


if __name__ == "__main__":
    main()
