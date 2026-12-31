# Context Engine & Persistent Memory v2

> **This page has moved.** The Context Engine & Persistent Memory v2 documentation is now organized into a dedicated multi-file specification suite under [`docs/context-and-memory/`](../context-and-memory/README.md).

## Quick Routing

- **[Overview & Quick Start](../context-and-memory/README.md)** — Subsystem matrix, configuration summary, and end-to-end composition example.
- **[Architecture](../context-and-memory/architecture.md)** — 3-plane Context Engine pipeline, 6 maintenance strategies, Persistent Memory v2 pull-first daemon, compaction piggyback callback, and KV-cache prefix stability.
- **[Context Engine](../context-and-memory/context-engine.md)** — `ContextEngineAdapter`, `ContextManager`, `FileTracker`, `WorkingState`, `SessionStore`, `TokenCounter` calibration, and `ContextTelemetry`.
- **[Policy & Compaction](../context-and-memory/policy-and-compaction.md)** — `ModelProfile` 4-tier resolution, `KNOWN_REGISTRY`, derived token formulas, and all 17 `ContextV2Policy` sub-dataclasses.
- **[Persistent Memory v2](../context-and-memory/persistent-memory-v2.md)** — `PersistentMemory` plugin, `PersistentMemoryConfig`, 4 scopes & hybrid routing, `SalienceGate`, `MemoryDaemonWorker`, `DualConditionRollup`, and taxonomy enums.
