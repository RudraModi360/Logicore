# Contributing to Logicore

Thank you for helping improve **Logicore**! Contributions of bug fixes, provider adapters, tools, docs, and evaluation scenarios are all welcome.

## 1. Local Development Setup

```bash
git clone https://github.com/RudraModi360/Agentry.git
cd Logicore
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[all,dev]"
```

## 2. Architecture Guidelines

- Read [ARCHITECTURE.md](../ARCHITECTURE.md), [docs/README.md](./README.md), and [docs/architecture-and-runtime.md](./architecture-and-runtime.md) before modifying the core loop.
- **Keep `Agent.__init__` minimal (7 core args):** Attach optional capabilities via fluent `.configure_*()` methods and `.use(...)` plugins (`StorageManager`, `PersistentMemory`).
- **Keep prompts lean and OS-agnostic:** Put platform specifics inside `build_runtime_env_block()`, never hardcoded in templates.
- **Preserve fail-closed tool safety:** New `BaseTool` subclasses default to `is_read_only()=False`, `is_concurrency_safe()=False`, and `is_destructive()=False`. Never allow `is_read_only()` to override `DANGEROUS_TOOLS` or `APPROVAL_REQUIRED_TOOLS`.
- **Keep provider imports lazy** in `logicore/__init__.py` and `logicore/providers/__init__.py` so `import logicore` spawns zero threads and writes zero files.
- **Scope request state via `ToolContext` / `contextvars`**, never module globals.

## 3. Running Verification Tests & Quality Gates

```bash
# Offline regression suite (fast, no API keys required)
pytest test_cases/ -k "not live" -q

# Live multi-provider E2E suites (real API calls across Groq, Gemini, Azure, Ollama)
LOGICORE_LIVE_TESTS=1 pytest test_cases/live/ -v -s

# DeepEval real-world scenario suite (20 scenarios across Easy/Intermediate/Complex)
LOGICORE_LIVE_TESTS=1 deepeval test run test_cases/evals/test_logicore_evals.py -v

# Static analysis & security checks (matches .github/workflows/ci.yml)
ruff check logicore/ test_cases/
mypy logicore/
bandit -r logicore/ -ll
pip-audit
```

## 4. Pull Request Checklist

- Add focused offline regression tests (positive + negative cases) for every bug fix or feature.
- Verify no hardcoded secrets, personal paths, `eval`/`exec`, or unvalidated filesystem/URL access.
- Update relevant documentation in `docs/` when changing public APIs, constructor parameters, base classes, or flags.
- Run the offline test suite (and live multi-provider E2E / DeepEval when touching providers, prompts, loops, or tools).
- Verify documentation links resolve cleanly before opening a PR.
