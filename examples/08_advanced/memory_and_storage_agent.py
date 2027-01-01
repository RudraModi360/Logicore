"""Persistent Memory v2 + Modular Local Storage Showcase.

Demonstrates Logicore's modern opt-in plugin & storage architecture:
  - ``StorageManager.from_backends(db=SqliteBackend(...), media=LocalMediaBackend(...))``
  - ``agent.use(PersistentMemory(root=...))`` for cross-session durable memory
  - Clean two-session verification (write preference in Session 1, recall in Session 2)
  - Proper async ``cleanup()`` releasing SQLite handles and background worker

Run:
    python examples/08_advanced/memory_and_storage_agent.py --provider gemini
    python examples/08_advanced/memory_and_storage_agent.py --provider azure
    python examples/08_advanced/memory_and_storage_agent.py --provider ollama
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path
from typing import Optional

from examples._common import add_provider_args, create_configured_agent


async def run(provider: str, model: Optional[str], data_dir: Optional[Path]) -> None:
    from logicore.memory import PersistentMemory
    from logicore.storage import LocalMediaBackend, SqliteBackend, StorageManager

    temp_ctx = tempfile.TemporaryDirectory(prefix="logicore_mem_demo_") if data_dir is None else None
    root = Path(temp_ctx.name) if temp_ctx is not None else data_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)

    storage = StorageManager.from_backends(
        db=SqliteBackend(root / "sessions.sqlite3"),
        media=LocalMediaBackend(root / "media"),
    )
    memory = PersistentMemory(
        scope="custom",
        custom_dir=str(root / "memory"),
        worker_provider="ollama",
        worker_model="nemotron-3.5-bolt:e4b",
    )

    agent = create_configured_agent(provider=provider, model=model)
    agent.attach_storage(storage)
    agent.use(memory)

    print(f"[memory-storage] provider={provider} model={agent.model_name} data_dir={root}")
    try:
        print("\n--- Session 1: Teaching a durable user preference ---")
        r1 = await agent.chat(
            "Please remember for future sessions: my deployment target is Kubernetes on GKE and I prefer concise YAML examples.",
            session_id="demo-session-1",
        )
        print(f"Session 1 reply: {r1}")

        print("\n--- Session 2: Recalling across a brand-new session ---")
        r2 = await agent.chat(
            "What is my deployment target and output format preference?",
            session_id="demo-session-2",
        )
        print(f"Session 2 reply: {r2}")
    finally:
        await agent.cleanup()
        if temp_ctx is not None:
            temp_ctx.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="Logicore Persistent Memory v2 & Modular Storage Showcase")
    add_provider_args(parser, default_provider="gemini")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Persistent directory for SQLite DB, media, and memory (defaults to a temp dir)",
    )
    args = parser.parse_args()
    asyncio.run(run(args.provider, args.model, args.data_dir))


if __name__ == "__main__":
    main()
