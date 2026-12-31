"""Interactive vision chat — Agent + .configure_vision() + local image attachment.

InputEnricher automatically detects local image paths in your message when
vision is enabled, preprocesses them, and sends multimodal content parts
(or falls back to OCR when --vision off).

Usage:
    python scripts/chat_vision.py
    python scripts/chat_vision.py --provider gemini --model gemini-2.5-flash --image ./shot.png
    python scripts/chat_vision.py --vision auto --vision-model llava
"""

import argparse
import asyncio
import os

from logicore import Agent
from logicore.stream import make_console_stream_handler


async def main() -> None:
    p = argparse.ArgumentParser(description="Minimal vision chat with Agent")
    p.add_argument("--provider", default=os.environ.get("PROVIDER", "ollama"))
    p.add_argument("--model", default=os.environ.get("MODEL", "gemma4:cloud"))
    p.add_argument("--api-key", default=os.environ.get("API_KEY"))
    p.add_argument("--endpoint", default=os.environ.get("ENDPOINT"))
    p.add_argument("--vision", default="auto", choices=("auto", "on", "off"))
    p.add_argument("--vision-model", default=None, help="Dedicated vision model override")
    p.add_argument("--image", default=None, help="Optional initial image path to ask about")
    p.add_argument("--prompt", default="Describe this image in detail.")
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()

    agent = (
        Agent(
            provider=args.provider,
            model=args.model,
            api_key=args.api_key,
            endpoint=args.endpoint,
        )
        .configure_vision(vision=args.vision, vision_model=args.vision_model)
        .configure_telemetry(telemetry=True, debug=args.debug)
        .configure_tools()
    )

    on_event = make_console_stream_handler()
    print(f"Vision chat ready: {agent.model_name} (vision={args.vision})")
    print("Include any local image path in your message. Type 'quit' to exit.\n")

    first_msg = f"{args.prompt} {args.image}" if args.image else None

    try:
        while True:
            if first_msg is not None:
                msg, first_msg = first_msg, None
                print(f"You: {msg}")
            else:
                msg = input("You: ").strip()
            if not msg or msg.lower() in ("quit", "exit"):
                break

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
