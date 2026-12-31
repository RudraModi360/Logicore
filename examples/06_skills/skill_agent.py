"""Skills Agent — real 2-tier lazy skill discovery & execution across all 4 providers.

Fixes the old relative-path bug (previously pointed to examples/logicore/skills/defaults)
and demonstrates Logicore's modern ``Agent.configure_skills(...)`` API.

Run:
    python examples/06_skills/skill_agent.py --list-skills
    python examples/06_skills/skill_agent.py --provider gemini --prompt "Summarize what skills you have available."
    python examples/06_skills/skill_agent.py --provider azure
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import List, Optional

from examples._common import add_provider_args, create_configured_agent


def discover_skill_roots() -> List[Path]:
    """Return real existing Logicore skill root directories."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    candidates = [
        repo_root / "logicore" / "skills" / "defaults",
        Path.home() / ".agents" / "skills",
        Path.home() / ".logicore" / "skills",
    ]
    return [p for p in candidates if p.is_dir()]


def list_available_skills() -> None:
    roots = discover_skill_roots()
    if not roots:
        print("No skill directories found.")
        return

    print("Available Logicore Skill Roots:")
    print("=" * 60)
    for root in roots:
        print(f"\n[{root}]")
        for entry in sorted(root.iterdir()):
            if entry.is_dir() and (entry / "SKILL.md").is_file():
                print(f"  - {entry.name}")


async def run(provider: str, model: Optional[str], skills: Optional[List[str]], prompt: Optional[str]) -> None:
    roots = [str(r) for r in discover_skill_roots()]
    agent = create_configured_agent(
        provider=provider,
        model=model,
        skills=skills,
        skill_roots=roots,
    )
    print(f"[skill-agent] provider={provider} model={agent.model_name} roots={len(roots)}")
    available = agent.list_available_skills() if hasattr(agent, "list_available_skills") else []
    print(f"[skill-agent] discovered {len(available)} skill(s)")

    if prompt:
        print(f"\n{await agent.chat(prompt, session_id='skill-oneshot')}\n")
        return

    print("Type 'quit' to exit.\n")
    while True:
        try:
            msg = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not msg or msg.lower() in {"quit", "exit"}:
            break
        print(f"\nAgent: {await agent.chat(msg, session_id='skill-repl')}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Logicore Skills Agent")
    add_provider_args(parser, default_provider="gemini")
    parser.add_argument("--list-skills", action="store_true", help="List available skills and exit")
    parser.add_argument("--skill", action="append", dest="skills", default=None, help="Restrict to specific skill name(s)")
    args = parser.parse_args()

    if args.list_skills:
        list_available_skills()
        return

    asyncio.run(run(args.provider, args.model, args.skills, args.prompt))


if __name__ == "__main__":
    main()
