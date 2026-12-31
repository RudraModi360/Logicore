"""Minimal 10-line BasicAgent chat with default configuration."""

from logicore import BasicAgent

agent = BasicAgent(provider="ollama",model="nemotron-3.5-bolt:e4b")

while (msg := input("You: ").strip()) not in ("", "quit", "exit"):
    print(f"AI: {agent.chat_sync(msg)}\n")
