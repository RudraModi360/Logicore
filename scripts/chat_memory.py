"""Interactive chat with Persistent Memory v2 — Agent + .use(PersistentMemory).

Optionally pass --with-storage to also persist full session transcripts.

Usage:
    python scripts/chat_memory.py
    python scripts/chat_memory.py --scope hybrid --provider ollama --model gemma4:cloud
    python scripts/chat_memory.py --with-storage --session dev-1
"""

import argparse
import asyncio
import os

from logicore import Agent
from logicore.memory import PersistentMemory, PersistentMemoryConfig
from logicore.storage import create_storage
from logicore.stream import make_console_stream_handler


async def main() -> None:
    p = argparse.ArgumentParser(description="Interactive chat with Persistent Memory v2")
    p.add_argument("--provider", default=os.environ.get("PROVIDER", "ollama"))
    p.add_argument("--model", default=os.environ.get("MODEL", "gemma4:cloud"))
    p.add_argument("--api-key", default=os.environ.get("API_KEY"))
    p.add_argument("--endpoint", default=os.environ.get("ENDPOINT"))
    p.add_argument("--scope", default="hybrid", choices=("workspace", "global", "hybrid"))
    p.add_argument("--worker-model", default=None, help="Optional smaller model for memory extraction")
    p.add_argument("--with-storage", action="store_true", help="Also attach SQLite session storage")
    p.add_argument("--session", default=None, help="Session ID (defaults to 'default')")
    p.add_argument("--worker-endpoint", default=None, help="Optional endpoint for memory extraction worker")
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()

    memory = PersistentMemory(
        PersistentMemoryConfig(
            scope=args.scope,
            worker_endpoint=args.worker_endpoint or args.endpoint,
            worker_api_key=args.api_key,
            worker_provider=args.provider,
            worker_model=args.worker_model or args.model,
            enable_explicit_save_tool=True,
            debug=args.debug,
        )
    )

    storage = create_storage() if args.with_storage else None
    agent = (
        Agent(
            provider=args.provider,
            model=args.model,
            api_key=args.api_key,
            endpoint=args.endpoint,
        )
        .configure_telemetry(telemetry=True, debug=args.debug)
        .configure_tools()
        .use(memory)
    )
    if storage is not None:
        agent.use(storage)

    session_id = agent.create_session(session_id=args.session) if args.session else "default"
    on_event = make_console_stream_handler()
    print(f"Memory v2 ready (scope={args.scope}, storage={storage is not None}, session={session_id})")
    print("Type 'quit' to exit.\n")

    try:
        while (msg := input("You: ").strip()) and msg.lower() not in ("quit", "exit"):
            run = await agent.stream_run(msg, session_id=session_id)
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
        agent.unuse(memory)
        if storage is not None:
            storage.shutdown()
        if agent.usage.get("api_calls", 0):
            print(f"\nUsage: {agent.usage}")
        print("Memory flushed and saved.")


if __name__ == "__main__":
    asyncio.run(main())
