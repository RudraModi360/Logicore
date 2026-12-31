# Contributing to Logicore

Thank you for helping improve **Logicore**!

## 1. Local Development Setup

```bash
git clone https://github.com/RudraModi360/Agentry.git
cd Logicore
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[all,dev]"
```

## 2. Architecture Guidelines

- Read [ARCHITECTURE.md](../ARCHITECTURE.md) and [docs/architecture-and-runtime.md](architecture-and-runtime.md) before modifying the core loop.
- **Keep prompts lean and OS-agnostic**: put platform specifics inside `build_runtime_env_block()`, never hardcoded in templates.
- **Preserve fail-closed tool safety**: new `BaseTool` subclasses default to `is_read_only()=False`, `is_concurrency_safe()=False`, and `is_destructive()=False`. Never allow `is_read_only()` to override `DANGEROUS_TOOLS` or `APPROVAL_REQUIRED_TOOLS`.
- **Keep provider imports lazy** in `logicore/__init__.py` and `logicore/providers/__init__.py` so `import logicore` works with only base dependencies.
- **Scope request state via `ToolContext` / `contextvars`**, never module globals.

## 3. Running Verification Tests

```bash
# Offline P0-P5 + core regression suite (fast, no API keys required)
pytest test_cases/p5/ test_cases/p4/ test_cases/p3/ test_cases/p2/ test_cases/p1/ test_cases/p0/ \
       test_cases/context/ test_cases/providers/ test_cases/tools/ \
       test_cases/production_readiness/test_readiness.py::TestRuntimeConfig \
       test_cases/production_readiness/test_readiness.py::TestTelemetryTracker \
       test_cases/security/test_security_fixes.py::TestSQLInjection \
       --ignore=test_cases/p0/test_p0_live_providers.py \
       --ignore=test_cases/p2/test_p2_live_providers.py \
       --ignore=test_cases/p3/test_p3_live_providers.py \
       --ignore=test_cases/p4/test_p4_live_providers.py \
       --ignore=test_cases/p5/test_p5_live_providers.py -q

# Live multi-provider E2E suites (real API calls across Groq, Gemini, Azure, Ollama)
LOGICORE_LIVE_TESTS=1 pytest test_cases/p0/test_p0_live_providers.py \
                             test_cases/p2/test_p2_live_providers.py \
                             test_cases/p3/test_p3_live_providers.py \
                             test_cases/p4/test_p4_live_providers.py \
                             test_cases/p5/test_p5_live_providers.py -v -s
```

## 4. Pull Request Checklist

- Add focused offline regression tests (positive + negative cases) for every bug fix or feature.
- Verify no hardcoded secrets, personal paths, `eval`/`exec`, or unvalidated filesystem/URL access.
- Update relevant documentation in `docs/` when changing public APIs, base classes, or flags.
- Run the offline P0–P5 suite (and live multi-provider E2E when touching providers, prompts, loops, or tools).
