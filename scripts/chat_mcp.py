"""Minimal MCPAgent chat with default configuration.

Usage:
    python scripts/chat_mcp.py
    python scripts/chat_mcp.py --mcp-config ./mcp.json
"""

import argparse
import asyncio

from logicore import MCPAgent
from logicore.stream import make_console_stream_handler


async def main() -> None:
    p = argparse.ArgumentParser(description="Minimal MCPAgent test script")
    p.add_argument("--provider", default="ollama")
    p.add_argument("--model", default="llama2", help="Model name for the provider")
    p.add_argument("--mcp-config", default=None, help="Path to mcp.json")
    p.add_argument("--api-key" , default=None, help="API key for the provider")
    p.add_argument("--endpoint", default=None, help="Endpoint for the provider")
    args = p.parse_args()

    agent = (
        MCPAgent(provider=args.provider, mcp_config_path=args.mcp_config , api_key=args.api_key, endpoint=args.endpoint, model=args.model)
        .configure_telemetry(debug=False)
        .configure_context(
            context_mode="experiment",
            save_transcripts=True,
        )
        )

    
    if args.mcp_config:
        await agent.init_mcp_servers()

    all_tools = await agent.get_all_tools()

    on_event = make_console_stream_handler()
    while (msg := input("You: ").strip()) not in ("", "quit", "exit"):
        run = await agent.stream_run(msg)
        async for ev in run.stream_events():
            on_event(ev)
        await run
        print()


asyncio.run(main())
