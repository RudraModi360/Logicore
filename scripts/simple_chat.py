"""Simple interactive chatbot — using SmartAgent with live streaming."""

import asyncio
import os


from logicore import SmartAgent, MCPAgent, BasicAgent, Agent
from logicore.stream import make_console_stream_handler
from logicore.utils.colors import BLUE, RESET


async def main():
    import os

    api_key = os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise RuntimeError("Set NVIDIA_API_KEY in your environment before running simple_chat.py")

    agent = (
        Agent(
            provider="custom",
            model="thinkingmachines/inkling-2-mini",
            api_key=api_key,
            endpoint="https://integrate.api.nvidia.com/v1/chat/completions",
            max_iterations=60,
            model_config={"context_length": 65536, "model_tier": "large"},
        )
        .configure_telemetry(telemetry=True, debug=False)
        .configure_context(save_transcripts=True)
        .configure_tools()
    )
    
    print(f"Using model: {BLUE}{agent.model_name}{RESET}\n")
    p = agent.model_profile

    on_event = make_console_stream_handler()
    print("Agent ready. Type 'quit' to exit.\n")
    while (msg := input("You: ").strip()) and msg != "quit":
        run = await agent.stream_run(msg)
        try:
            async for ev in run.stream_events():
                on_event(ev)
        except asyncio.CancelledError:
            pass
        await run
        print()


asyncio.run(main())
