"""Production Operations Triage Agent — real-world multi-provider showcase.

Demonstrates:
  - Minimal Agent.__init__ + fluent .configure_context/.configure_tools/.configure_permissions
  - Custom typed business tools with realistic structured JSON outputs
  - Explicit RetryPolicy on ResilientGateway for transient 502/503/429 handling
  - All 4 verified providers: azure, gemini, groq, ollama

Run:
    python examples/01_basics/real_world_ops_agent.py --provider gemini
    python examples/01_basics/real_world_ops_agent.py --provider azure --prompt "Triage payments ERROR logs and file an incident ticket."
    python examples/01_basics/real_world_ops_agent.py --provider ollama
    python examples/01_basics/real_world_ops_agent.py --provider groq
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone
from typing import Dict, List

from examples._common import add_provider_args, create_configured_agent

_SERVICE_LOGS: List[Dict[str, str]] = [
    {"ts": "2026-12-31T08:01:02Z", "service": "payments", "level": "INFO", "msg": "Worker pool started (size=16)"},
    {"ts": "2026-12-31T08:14:09Z", "service": "payments", "level": "WARN", "msg": "Checkout latency p99 crossed 1200ms"},
    {"ts": "2026-12-31T08:14:41Z", "service": "payments", "level": "ERROR", "msg": "DB pool exhausted: timeout after 5000ms"},
    {"ts": "2026-12-31T08:14:52Z", "service": "payments", "level": "ERROR", "msg": "Charge ch_8821 failed: DB pool exhausted"},
    {"ts": "2026-12-31T08:16:03Z", "service": "auth", "level": "WARN", "msg": "JWT verification p95 elevated (310ms)"},
    {"ts": "2026-12-31T08:17:20Z", "service": "payments", "level": "INFO", "msg": "Pool recovered after idle sweep"},
]

_TICKETS: List[Dict[str, str]] = []


def query_service_logs(service: str = "", level: str = "") -> str:
    """Query production service logs optionally filtered by service name and level (INFO/WARN/ERROR)."""
    svc = (service or "").strip().lower()
    lvl = (level or "").strip().upper()
    hits = [
        row for row in _SERVICE_LOGS
        if (not svc or row["service"] == svc) and (not lvl or row["level"] == lvl)
    ]
    return json.dumps({"count": len(hits), "entries": hits})


def get_service_slo(service: str) -> str:
    """Return current SLA/SLO target and on-call owner for a production service."""
    catalog = {
        "payments": {"slo_availability": "99.95%", "p99_budget_ms": 800, "oncall": "payments-oncall@acme.example"},
        "auth": {"slo_availability": "99.99%", "p99_budget_ms": 200, "oncall": "identity-oncall@acme.example"},
    }
    key = (service or "").strip().lower()
    if key not in catalog:
        return json.dumps({"error": f"Unknown service '{service}'", "known": sorted(catalog)})
    return json.dumps({"service": key, **catalog[key]})


def create_incident_ticket(title: str, severity: str, root_cause: str, owner: str = "") -> str:
    """File an incident ticket with severity ('low', 'medium', 'high', 'critical')."""
    sev = (severity or "medium").strip().lower()
    if sev not in {"low", "medium", "high", "critical"}:
        return json.dumps({"error": f"Invalid severity '{severity}'"})
    ticket = {
        "ticket_id": f"INC-{1040 + len(_TICKETS)}",
        "title": title,
        "severity": sev,
        "root_cause": root_cause,
        "owner": owner or "unassigned",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _TICKETS.append(ticket)
    return json.dumps(ticket)


async def run(provider: str, model: str | None, prompt: str | None) -> None:
    tools = [query_service_logs, get_service_slo, create_incident_ticket]
    agent = create_configured_agent(
        provider=provider,
        model=model,
        tools=tools,
        allow_tools={t.__name__ for t in tools},
    )
    print(f"[ops-agent] provider={provider} model={agent.model_name}")

    if prompt:
        reply = await agent.chat(prompt, session_id="ops-oneshot")
        print(f"\n{reply}\n")
        return

    default_demo = (
        "Investigate ERROR logs in 'payments', check its SLO and on-call owner, "
        "file an incident ticket with the right severity, and summarize timeline + recovery."
    )
    print(f"Try: {default_demo}\nType 'quit' to exit.\n")
    while True:
        try:
            msg = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not msg or msg.lower() in {"quit", "exit"}:
            break
        reply = await agent.chat(msg, session_id="ops-repl")
        print(f"\nAgent: {reply}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Logicore Production Ops Triage Agent")
    add_provider_args(parser, default_provider="gemini")
    args = parser.parse_args()
    asyncio.run(run(args.provider, args.model, args.prompt))


if __name__ == "__main__":
    main()
