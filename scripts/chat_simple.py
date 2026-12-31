"""Minimal interactive chat — Agent + built-in streaming + telemetry.

Usage:
    python scripts/chat_simple.py
    python scripts/chat_simple.py --provider ollama --model gemma4:cloud
    python scripts/chat_simple.py --provider custom --model my-model \\
        --endpoint https://api.example.com/v1/chat/completions --api-key $API_KEY
    python scripts/chat_simple.py --no-tools --debug
"""

import argparse
import asyncio
import os

from logicore import Agent
from logicore.stream import make_console_stream_handler


async def main() -> None:
    p = argparse.ArgumentParser(description="Minimal streaming chat with Agent")
    p.add_argument("--provider", default=os.environ.get("PROVIDER", "ollama"))
    p.add_argument("--model", default=os.environ.get("MODEL", "gemma4:cloud"))
    p.add_argument("--api-key", default=os.environ.get("API_KEY"))
    p.add_argument("--endpoint", default=os.environ.get("ENDPOINT"))
    p.add_argument("--max-iterations", type=int, default=40)
    p.add_argument("--no-tools", action="store_true", help="Run without default tools")
    p.add_argument("--debug", action="store_true")
    p.add_argument("--save-transcripts", action="store_true")
    args = p.parse_args()

    agent = (
        Agent(
            provider=args.provider,
            model=args.model,
            api_key=args.api_key,
            endpoint=args.endpoint,
            max_iterations=args.max_iterations,
        )
        .configure_telemetry(telemetry=True, debug=args.debug)
        .configure_context(save_transcripts=args.save_transcripts)
    )
    if not args.no_tools:
        agent.configure_tools()

    on_event = make_console_stream_handler()
    print(f"Agent ready: {args.provider} / {agent.model_name} (tools={len(agent.internal_tools)})")
    print("Type 'quit' to exit.\n")

    try:
        while (msg := input("You: ").strip()) and msg.lower() not in ("quit", "exit"):
            run = await agent.stream_run(msg)
            try:
                async for ev in run.stream_events():
                    on_event(ev)
            except asyncio.CancelledError:
                pass
            await run
            print()
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        if agent.usage.get("api_calls", 0):
            print(f"\nUsage: {agent.usage}")


if __name__ == "__main__":
    asyncio.run(main())
