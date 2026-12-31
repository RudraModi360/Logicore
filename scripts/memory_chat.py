"""SmartAgent with persistent memory across sessions."""
import asyncio
from logicore import BasicAgent
from logicore.memory.manager import MemoryManager
from logicore.stream import make_console_stream_handler


async def main():
    memory = MemoryManager(
        llm_provider="ollama",
        llm_model="smollm2:135m",
        throttle_interval=1.0,
        debug=True,
    )
    await memory.start()

    agent = BasicAgent(provider="ollama", model="gpt-oss:20b-cloud", debug=False)
    on_event = make_console_stream_handler()

    print("SmartAgent with memory ready. Type 'quit' to exit.\n")

    while (msg := input("You: ").strip()) and msg != "quit":
        messages = [{"role": "user", "content": msg}]
        messages = await memory.inject_context(messages, user_input=msg, use_llm_selection=True)
        print(messages)  # --- IGNORE ---

        run = await agent.stream_run(messages)
        try:
            async for ev in run.stream_events():
                on_event(ev)
        except asyncio.CancelledError:
            pass
        resp = await run
        print()

        await memory.submit_for_extraction(
            messages + [{"role": "assistant", "content": resp}],
            session_id="default",
        )
        memory.flush()  # v2 daemon worker: bounded drain of pending extractions
        print("[Memory] Extraction complete.")

    print("[Memory] Flushing pending extractions...")
    memory.flush()
    await memory.stop()
    print("[Memory] Done.")

asyncio.run(main())
