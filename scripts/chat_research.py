"""Research/custom-prompt chat — SmartAgent + explicit system prompt + SessionTracer.

Replaces the old data_gatherer.py (which defined SYSTEM_PROMPT without passing it).

Usage:
    python scripts/chat_research.py
    python scripts/chat_research.py --provider ollama --model gemma4:cloud --no-trace
"""

import argparse
import asyncio
import os
import sys

try:
    from session_trace import SessionTracer
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from session_trace import SessionTracer

from logicore import SmartAgent
from logicore.stream import make_console_stream_handler

SYSTEM_PROMPT = """
## ROLE
You are a professional company research analyst. Given a company name and minimal
metadata, find publicly available leadership/contact details (owner, director,
sales/official contact) using only `web_search` and `url_fetch`.

## SEARCH ORDER
1. Official website
2. LinkedIn company/people pages
3. Public business directories (IndiaMART, JustDial, TradeIndia, ExportersIndia)
4. News / tenders

## OUTPUT CONTRACT
- Work autonomously; do not ask clarifying questions.
- Return one markdown table:
  | Name | Designation | Company | Phone | Email | Source URL | Confidence |
- Never invent names, phones, or emails. Every row needs a fetched Source URL or "not found".
- End with a "Sources:" line listing every URL used.
""".strip()


async def main() -> None:
    p = argparse.ArgumentParser(description="Research SmartAgent with custom prompt and tracing")
    p.add_argument("--provider", default=os.environ.get("PROVIDER", "ollama"))
    p.add_argument("--model", default=os.environ.get("MODEL", "nemotron-3-ultra:cloud"))
    p.add_argument("--api-key", default=os.environ.get("API_KEY"))
    p.add_argument("--endpoint", default=os.environ.get("ENDPOINT"))
    p.add_argument("--max-iterations", type=int, default=60)
    p.add_argument("--no-trace", action="store_true")
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()

    agent = SmartAgent(
        provider=args.provider,
        model=args.model,
        api_key=args.api_key,
        endpoint=args.endpoint,
        system_prompt=SYSTEM_PROMPT,
        max_iterations=args.max_iterations,
    ).configure_telemetry(telemetry=True, debug=args.debug)
    agent.set_auto_approve_all(True)

    tracer = SessionTracer(agent, enabled=not args.no_trace)
    if tracer.enabled and tracer.path:
        print(f"Session trace: {tracer.path}")

    on_event = make_console_stream_handler()
    session_id = "research"
    print("Research agent ready. Type 'quit' to exit.\n")

    try:
        while (msg := input("You: ").strip()) and msg.lower() not in ("quit", "exit"):
            tracer.begin_turn(msg, session_id=session_id)
            run = await agent.stream_run(msg, session_id=session_id)
            try:
                async for ev in run.stream_events():
                    on_event(ev)
                    tracer.trace_event(ev)
            except asyncio.CancelledError:
                pass
            final = await run
            tracer.end_turn(final, session_id=session_id)
            print()
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        tracer.close()
        if agent.usage.get("api_calls", 0):
            print(f"\nUsage: {agent.usage}")


if __name__ == "__main__":
    asyncio.run(main())
