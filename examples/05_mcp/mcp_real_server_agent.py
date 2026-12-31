"""Real External MCP Server Agent — plug in any open-source MCP server.

Connects Logicore's ``MCPAgent`` to a real MCP server over stdio (e.g.
``@modelcontextprotocol/server-filesystem`` or ``@modelcontextprotocol/server-memory``)
or any custom ``--mcp-cmd`` you pass on the CLI.

Prerequisites:
  - Node.js / ``npx`` installed for official @modelcontextprotocol/* servers
  - Or pass your own command with ``--mcp-cmd "python my_mcp_server.py"``

Run:
    python examples/05_mcp/mcp_real_server_agent.py --provider gemini --server filesystem
    python examples/05_mcp/mcp_real_server_agent.py --provider azure --server memory
    python examples/05_mcp/mcp_real_server_agent.py --provider ollama --mcp-cmd "npx -y @modelcontextprotocol/server-everything"
"""

from __future__ import annotations

import argparse
import asyncio
import shlex
import shutil
from pathlib import Path
from typing import List, Optional

from examples._common import DEFAULT_MODELS, add_provider_args, load_env_with_fallbacks


def _resolve_server_cmd(server: str, custom_cmd: Optional[str], allowed_dir: Path) -> List[str]:
    if custom_cmd:
        return shlex.split(custom_cmd)
    if not shutil.which("npx"):
        raise SystemExit(
            "npx is not installed on PATH. Install Node.js or pass --mcp-cmd '<your server command>'."
        )
    if server == "filesystem":
        return ["npx", "-y", "@modelcontextprotocol/server-filesystem", str(allowed_dir)]
    if server == "memory":
        return ["npx", "-y", "@modelcontextprotocol/server-memory"]
    if server == "everything":
        return ["npx", "-y", "@modelcontextprotocol/server-everything"]
    raise SystemExit(f"Unknown preset MCP server: {server}")


async def run(
    provider: str,
    model: Optional[str],
    server: str,
    custom_cmd: Optional[str],
    allowed_dir: Path,
    prompt: Optional[str],
) -> None:
    from logicore import MCPAgent

    env = load_env_with_fallbacks()
    chosen_model = model or env.get(f"LOGICORE_{provider.upper()}_MODEL") or DEFAULT_MODELS[provider]
    cmd_parts = _resolve_server_cmd(server, custom_cmd, allowed_dir)
    command, args = cmd_parts[0], cmd_parts[1:]

    kwargs = {"provider": provider, "model": chosen_model}
    if provider == "azure":
        kwargs["api_key"] = env.get("AZURE_API_KEY") or env.get("AZURE_OPENAI_API_KEY")
        kwargs["endpoint"] = (
            env.get("AZURE_API_ENDPOINT")
            or env.get("AZURE_OPENAI_ENDPOINT")
            or env.get("AZURE_ENDPOINT")
        )
    elif provider == "gemini":
        kwargs["api_key"] = env.get("GEMINI_API_KEY")
    elif provider == "groq":
        kwargs["api_key"] = env.get("GROQ_API_KEY")

    agent = MCPAgent(**kwargs)
    print(f"[mcp-agent] provider={provider} model={chosen_model}")
    print(f"[mcp-agent] connecting to: {command} {' '.join(args)}")

    server_name = f"mcp-{server}" if not custom_cmd else "mcp-custom"
    try:
        await agent.connect_mcp_server(server_name, command=command, args=args)
        tools = agent.list_mcp_tools() if hasattr(agent, "list_mcp_tools") else []
        print(f"[mcp-agent] connected — discovered {len(tools)} MCP tool(s)")

        if prompt:
            reply = await agent.chat(prompt)
            print(f"\n{reply}\n")
            return

        print("Type a task using the connected MCP tools, or 'quit' to exit.\n")
        while True:
            try:
                msg = input("You: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not msg or msg.lower() in {"quit", "exit"}:
                break
            print(f"\nMCP Agent: {await agent.chat(msg)}\n")
    finally:
        if hasattr(agent, "cleanup"):
            await agent.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="Logicore Real External MCP Server Agent")
    add_provider_args(parser, default_provider="gemini")
    parser.add_argument(
        "--server",
        choices=("filesystem", "memory", "everything"),
        default="filesystem",
        help="Official @modelcontextprotocol/* preset server (default: %(default)s)",
    )
    parser.add_argument(
        "--mcp-cmd",
        default=None,
        help="Custom MCP stdio server command (overrides --server)",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path.cwd() / "docs",
        help="Directory exposed to --server filesystem (default: ./docs)",
    )
    args = parser.parse_args()
    asyncio.run(run(args.provider, args.model, args.server, args.mcp_cmd, args.dir.resolve(), args.prompt))


if __name__ == "__main__":
    main()
