# Logicore Test Suite

Run all offline tests:

```bash
pytest test_cases/ -k "not live" -q
```

Run live multi-provider E2E tests (requires API keys / local Ollama):

```bash
LOGICORE_LIVE_TESTS=1 pytest test_cases/live/ -v -s
```

## Directory Map

| Folder | Scope |
|---|---|
| `architecture/` | Minimal `Agent.__init__`, variant parity, modular storage, unified streaming, and security/reliability wave regressions |
| `context/` | 3-plane context engine, compaction, transcript gating, and isolation |
| `core/` | Basic agent workflows, tool calls, and permission checks |
| `hygiene/` | Static AST checks, duplicate detection, and PEP 562 lazy-export validation |
| `integration/` | Cross-module integration tests |
| `live/` | Opt-in live-provider E2E suites (`LOGICORE_LIVE_TESTS=1`) |
| `memory/` | Persistent Memory plugin (`PersistentMemory`, worker, rollup, salience, reader) |
| `providers/` | OpenAI-compatible and provider gateway tests |
| `readiness/` | Package imports, config defaults, version consistency, storage, and MCP smoke tests |
| `regressions/` | Targeted regression assertions for prior fixes |
| `runtime/` | Recovery, retries, and loop-guard behavior |
| `security/` | Path traversal, SSRF, SQL injection, and command-safety tests |
| `skills/` | Skill loading, installer, and custom-agent scenarios |
| `tools/` | Tool-specific unit tests |
| `vision/` | Multimodal input, image handling, and vision-model routing |
| `workspace/` | Parallel file operations, workspace confinement, and compaction |
