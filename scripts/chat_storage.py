"""Interactive chat with persisted sessions — Agent + .use(storage).

Re-run with the printed --session ID to resume the conversation.

Usage:
    python scripts/chat_storage.py
    python scripts/chat_storage.py --session my-session --provider ollama --model gemma4:cloud
    python scripts/chat_storage.py --storage-root ./tmp_storage --snapshots
"""

import argparse
import asyncio
import os

from logicore import Agent
from logicore.storage import create_storage
from logicore.stream import make_console_stream_handler


async def main() -> None:
    p = argparse.ArgumentParser(description="Interactive chat with SQLite session persistence")
    p.add_argument("--provider", default=os.environ.get("PROVIDER", "ollama"))
    p.add_argument("--model", default=os.environ.get("MODEL", "gemma4:cloud"))
    p.add_argument("--api-key", default=os.environ.get("API_KEY"))
    p.add_argument("--endpoint", default=os.environ.get("ENDPOINT"))
    p.add_argument("--session", default=None, help="Existing session ID to resume")
    p.add_argument("--storage-root", default=None, help="Custom root dir (default: ~/.logicore)")
    p.add_argument("--snapshots", action="store_true", help="Enable background JSON snapshot sync")
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()

    storage_kwargs = {"enable_snapshot_sync": args.snapshots}
    if db_url := os.environ.get("LOGICORE_STORAGE_DB_URL"):
        storage_kwargs["url"] = db_url
    storage = create_storage(root=args.storage_root, **storage_kwargs)

    agent = (
        Agent(
            provider=args.provider,
            model=args.model,
            api_key=args.api_key,
            endpoint=args.endpoint,
        )
        .configure_telemetry(telemetry=True, debug=args.debug)
        .configure_tools()
        .use(storage)
    )

    session_id = agent.create_session(session_id=args.session)
    on_event = make_console_stream_handler()
    print(f"Session: {session_id}  |  Model: {agent.model_name}  |  Type 'quit' to exit.\n")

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
        if agent.usage.get("api_calls", 0):
            print(f"\nUsage: {agent.usage}")
        storage.shutdown()
        print(f"Saved. Resume with: python scripts/chat_storage.py --session {session_id}")


if __name__ == "__main__":
    asyncio.run(main())
