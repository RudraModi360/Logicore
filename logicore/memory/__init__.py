"""
Memory subsystem for persistent memory across sessions.

Persistent Memory v2 (current engine)::

    from logicore.memory import PersistentMemory, PersistentMemoryConfig
    agent = Agent(provider="ollama", model="...").use(PersistentMemory(...))

Pull-first frozen ACTIVE_INDEX (0 ms hot-path LLM, KV-cache safe), an async
daemon write worker with a zero-LLM salience gate, and dual-condition
zero-data-loss roll-up. The v1 ``MemoryManager`` remains as a deprecated
shim delegating to ``PersistentMemory``.
"""

# Lazy imports to avoid circular dependencies
__all__ = [
    # --- Persistent Memory v2 (preferred) ---
    "PersistentMemory",
    "PersistentMemoryConfig",
    "resolve_memory_dir",
    "ScopedMemoryStore",
    "MemoryReader",
    "MemoryDaemonWorker",
    "SalienceGate",
    "DualConditionRollup",
    "ReadMemoryTool",
    "SaveMemoryTool",
    "MemoryScope",
    "IndexEntry",
    "ArchivePointer",
    # --- Types ---
    "MemoryDomain",
    "MemoryKind",
    "MemoryStability",
    "MemoryType",
    "MemoryMetadata",
    "MemoryHeader",
    # --- Grounding guard ---
    "is_grounded",
    # --- Deprecated shim ---
    "MemoryManager",
    "get_memory_manager",
    "reset_memory_manager",
]

_LAZY = {
    "MemoryDomain": "logicore.memory.types",
    "MemoryKind": "logicore.memory.types",
    "MemoryStability": "logicore.memory.types",
    "MemoryType": "logicore.memory.types",
    "MemoryMetadata": "logicore.memory.types",
    "MemoryHeader": "logicore.memory.types",
    "MemoryScope": "logicore.memory.types",
    "IndexEntry": "logicore.memory.types",
    "ArchivePointer": "logicore.memory.types",
    "is_grounded": "logicore.memory.grounding",
    "ScopedMemoryStore": "logicore.memory.storage",
    "PersistentMemoryConfig": "logicore.memory.config",
    "resolve_memory_dir": "logicore.memory.config",
    "PersistentMemory": "logicore.memory.plugin",
    "MemoryReader": "logicore.memory.reader",
    "MemoryDaemonWorker": "logicore.memory.worker",
    "SalienceGate": "logicore.memory.salience",
    "DualConditionRollup": "logicore.memory.rollup",
    "ReadMemoryTool": "logicore.memory.tools",
    "SaveMemoryTool": "logicore.memory.tools",
    "MemoryManager": "logicore.memory.manager",
    "get_memory_manager": "logicore.memory.manager",
    "reset_memory_manager": "logicore.memory.manager",
}


def __getattr__(name):
    """Lazy import to avoid circular dependencies."""
    module_path = _LAZY.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module = importlib.import_module(module_path)
    value = getattr(module, name)
    globals()[name] = value
    return value
