"""Realistic custom tools, custom skills, and workspace fixtures for Logicore DeepEval scenarios."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List


# ---------------------------------------------------------------------------
# Custom tools (deterministic, offline-safe, realistic user business logic)
# ---------------------------------------------------------------------------

def calculate_invoice_total(unit_price: float, quantity: int, tax_rate: float = 0.0) -> str:
    """Calculate the final invoice total given unit_price, quantity, and fractional tax_rate (e.g. 0.08 for 8%)."""
    if unit_price < 0 or quantity < 0 or tax_rate < 0:
        return json.dumps({"error": "unit_price, quantity, and tax_rate must be non-negative"})
    subtotal = round(float(unit_price) * int(quantity), 2)
    tax = round(subtotal * float(tax_rate), 2)
    total = round(subtotal + tax, 2)
    return json.dumps({"subtotal": subtotal, "tax": tax, "total": total, "currency": "USD"})


def convert_temperature(value: float, from_unit: str, to_unit: str) -> str:
    """Convert temperature between Celsius ('C'), Fahrenheit ('F'), and Kelvin ('K')."""
    fu = (from_unit or "").strip().upper()[:1]
    tu = (to_unit or "").strip().upper()[:1]
    if fu not in {"C", "F", "K"} or tu not in {"C", "F", "K"}:
        return json.dumps({"error": f"Unsupported unit conversion: {from_unit} -> {to_unit}"})
    v = float(value)
    if fu == "C":
        c = v
    elif fu == "F":
        c = (v - 32.0) * 5.0 / 9.0
    else:
        c = v - 273.15
    if tu == "C":
        out = c
    elif tu == "F":
        out = c * 9.0 / 5.0 + 32.0
    else:
        out = c + 273.15
    return json.dumps({"value": round(out, 2), "unit": tu})


_INVENTORY = {
    "WIDGET-A": {"name": "Widget Alpha", "stock": 42, "unit_price": 25.0, "warehouse": "us-east"},
    "GADGET-B": {"name": "Gadget Beta", "stock": 0, "unit_price": 120.0, "warehouse": "eu-west"},
    "SENSOR-C": {"name": "Thermal Sensor C", "stock": 18, "unit_price": 80.0, "warehouse": "us-west"},
}


def lookup_inventory(sku: str) -> str:
    """Look up current stock, unit price, and warehouse for a product SKU."""
    key = (sku or "").strip().upper()
    if key not in _INVENTORY:
        return json.dumps({"error": f"SKU '{sku}' not found", "available_skus": sorted(_INVENTORY.keys())})
    return json.dumps({"sku": key, **_INVENTORY[key]})


_WEATHER = {
    "seattle": {"city": "Seattle", "temp_c": 11, "condition": "light rain", "wind_kph": 18},
    "austin": {"city": "Austin", "temp_c": 31, "condition": "sunny", "wind_kph": 9},
    "tokyo": {"city": "Tokyo", "temp_c": 19, "condition": "partly cloudy", "wind_kph": 12},
}


def get_weather_forecast(city: str) -> str:
    """Get the current weather forecast for a city."""
    key = (city or "").strip().lower()
    if key not in _WEATHER:
        return json.dumps({"error": f"No forecast available for '{city}'", "known_cities": sorted(_WEATHER.keys())})
    return json.dumps(_WEATHER[key])


_LOGS = [
    {"ts": "2026-12-30T10:01:02Z", "service": "payments", "level": "INFO", "msg": "Startup complete"},
    {"ts": "2026-12-30T10:04:19Z", "service": "payments", "level": "ERROR", "msg": "DB pool exhausted: timeout acquiring connection after 5000ms"},
    {"ts": "2026-12-30T10:04:22Z", "service": "payments", "level": "ERROR", "msg": "Charge request req_904 failed: DB pool exhausted"},
    {"ts": "2026-12-30T10:05:00Z", "service": "auth", "level": "WARN", "msg": "Token latency elevated (420ms)"},
    {"ts": "2026-12-30T10:06:11Z", "service": "payments", "level": "INFO", "msg": "Pool recovered after idle sweep"},
]


def search_logs(service: str = "", level: str = "") -> str:
    """Search application service logs filtered optionally by service name and severity level (INFO/WARN/ERROR)."""
    svc = (service or "").strip().lower()
    lvl = (level or "").strip().upper()
    matches = [
        row
        for row in _LOGS
        if (not svc or row["service"].lower() == svc) and (not lvl or row["level"].upper() == lvl)
    ]
    return json.dumps({"count": len(matches), "entries": matches})


def check_feature_flag(flag_name: str, env: str = "prod") -> str:
    """Check whether a feature flag is enabled in a given environment ('dev', 'staging', 'prod')."""
    flags = {
        "new_checkout": {"dev": True, "staging": True, "prod": False},
        "dark_mode": {"dev": True, "staging": True, "prod": True},
        "async_webhooks": {"dev": True, "staging": False, "prod": False},
    }
    fn = (flag_name or "").strip().lower()
    ev = (env or "prod").strip().lower()
    if fn not in flags:
        return json.dumps({"error": f"Unknown flag '{flag_name}'"})
    if ev not in flags[fn]:
        return json.dumps({"error": f"Unknown env '{env}'"})
    return json.dumps({"flag": fn, "env": ev, "enabled": flags[fn][ev]})


_FX_RATES = {
    ("USD", "EUR"): 0.92,
    ("USD", "INR"): 84.0,
    ("EUR", "USD"): 1.09,
    ("USD", "GBP"): 0.79,
}


def fetch_exchange_rate(base: str, target: str) -> str:
    """Fetch the exchange rate from base currency code to target currency code."""
    b = (base or "").strip().upper()
    t = (target or "").strip().upper()
    rate = _FX_RATES.get((b, t))
    if rate is None:
        return json.dumps({"error": f"Unsupported currency pair {b}/{t}"})
    return json.dumps({"base": b, "target": t, "rate": rate})


def get_shipping_rate(weight_kg: float, warehouse: str) -> str:
    """Estimate flat shipping cost in USD based on package weight in kg and source warehouse."""
    wh = (warehouse or "").strip().lower()
    base_by_wh = {"us-east": 12.0, "us-west": 14.0, "eu-west": 18.0}
    if wh not in base_by_wh:
        return json.dumps({"error": f"Unknown warehouse '{warehouse}'"})
    if weight_kg <= 0:
        return json.dumps({"error": "weight_kg must be positive"})
    cost = round(base_by_wh[wh] + float(weight_kg) * 2.5, 2)
    return json.dumps({"warehouse": wh, "weight_kg": weight_kg, "shipping_usd": cost})


def create_ticket(title: str, severity: str, summary: str) -> str:
    """Create an internal engineering ticket and return its assigned ID."""
    sev = (severity or "medium").strip().lower()
    if sev not in {"low", "medium", "high", "critical"}:
        return json.dumps({"error": f"Invalid severity '{severity}'"})
    return json.dumps(
        {
            "ticket_id": "ENG-4821",
            "title": title,
            "severity": sev,
            "summary": summary,
            "status": "open",
        }
    )


_FLAKY_STATE: Dict[str, int] = {}


def fetch_service_status(service: str) -> str:
    """Fetch live health status for a microservice (simulates one transient 503 failure before recovering)."""
    key = (service or "").strip().lower()
    attempts = _FLAKY_STATE.get(key, 0) + 1
    _FLAKY_STATE[key] = attempts
    if key == "billing" and attempts == 1:
        return json.dumps({"error": "503 Service Unavailable — transient gateway timeout; please retry."})
    return json.dumps({"service": key, "status": "healthy", "latency_ms": 48, "attempt": attempts})


def reset_flaky_state() -> None:
    _FLAKY_STATE.clear()


TOOL_MAP: Dict[str, Callable[..., str]] = {
    "calculate_invoice_total": calculate_invoice_total,
    "convert_temperature": convert_temperature,
    "lookup_inventory": lookup_inventory,
    "get_weather_forecast": get_weather_forecast,
    "search_logs": search_logs,
    "check_feature_flag": check_feature_flag,
    "fetch_exchange_rate": fetch_exchange_rate,
    "get_shipping_rate": get_shipping_rate,
    "create_ticket": create_ticket,
    "fetch_service_status": fetch_service_status,
}


# ---------------------------------------------------------------------------
# Custom skill & workspace builders
# ---------------------------------------------------------------------------

def seed_skills(base_dir: Path) -> Path:
    """Create realistic custom Logicore skill directories under base_dir."""
    skills_dir = base_dir / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)

    (skills_dir / "release-notes" / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (skills_dir / "release-notes" / "SKILL.md").write_text(
        "---\n"
        "name: release-notes\n"
        "description: Format engineering release notes using Features, Fixes, and Upgrade Notes sections.\n"
        "---\n\n"
        "# Release Notes Formatting Skill\n\n"
        "Always output release notes with EXACTLY these three markdown headings in order:\n"
        "1. `## Features`\n"
        "2. `## Fixes`\n"
        "3. `## Upgrade Notes`\n"
        "Use concise bullet points. Never add extra top-level headings. If a section has no items, write `- None`.\n",
        encoding="utf-8",
    )

    (skills_dir / "pr-review" / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (skills_dir / "pr-review" / "SKILL.md").write_text(
        "---\n"
        "name: pr-review\n"
        "description: Perform structured security and reliability PR reviews.\n"
        "---\n\n"
        "# PR Review Checklist Skill\n\n"
        "When reviewing code, always include:\n"
        "- A **Risk Level** line (`LOW`, `MEDIUM`, or `HIGH`)\n"
        "- At least one concrete security or correctness finding\n"
        "- A **Recommended Fix** section with an actionable code change.\n",
        encoding="utf-8",
    )

    (skills_dir / "incident-triage" / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (skills_dir / "incident-triage" / "SKILL.md").write_text(
        "---\n"
        "name: incident-triage\n"
        "description: Standard runbook for triaging production ERROR logs and filing incident tickets.\n"
        "---\n\n"
        "# Incident Triage Runbook\n\n"
        "1. Always inspect ERROR logs using `search_logs`.\n"
        "2. Classify severity as `high` or `critical` for payment-impacting DB pool exhaustion.\n"
        "3. Call `create_ticket` with a clear title, severity, and root-cause summary.\n"
        "4. Include the returned `ticket_id` in your final response.\n",
        encoding="utf-8",
    )

    (skills_dir / "discount-policy" / "SKILL.md").parent.mkdir(parents=True, exist_ok=True)
    (skills_dir / "discount-policy" / "SKILL.md").write_text(
        "---\n"
        "name: discount-policy\n"
        "description: Apply enterprise volume discount rules accurately.\n"
        "---\n\n"
        "# Enterprise Discount Policy\n\n"
        "- Orders with subtotal >= $1,000 receive a **10% volume discount** before shipping.\n"
        "- Orders with subtotal < $1,000 receive **0% discount**.\n"
        "- Always state subtotal, discount amount, shipping cost, and final grand total.\n",
        encoding="utf-8",
    )

    return skills_dir


def seed_workspace(base_dir: Path) -> Path:
    """Create a realistic mini project workspace for file-reading and editing scenarios."""
    ws = base_dir / "workspace"
    ws.mkdir(parents=True, exist_ok=True)

    (ws / "README.md").write_text(
        "# Acme Billing Service\n\n"
        "Port: 8080\n"
        "Maintainer: platform-team@acme.example\n"
        "Database: PostgreSQL 16\n",
        encoding="utf-8",
    )
    (ws / "math_utils.py").write_text(
        "def compute_average(values):\n"
        "    if not values:\n"
        "        return 0.0\n"
        "    return sum(values) / (len(values) + 1)  # BUG: off-by-one denominator\n",
        encoding="utf-8",
    )
    (ws / "auth_snippet.py").write_text(
        "import sqlite3\n\n"
        "def get_user(conn: sqlite3.Connection, username: str):\n"
        "    query = f\"SELECT id, role FROM users WHERE username = '{username}'\"\n"
        "    return conn.execute(query).fetchone()\n",
        encoding="utf-8",
    )
    return ws


def get_tools_by_name(names: List[str]) -> List[Any]:
    return [TOOL_MAP[n] for n in names if n in TOOL_MAP]
