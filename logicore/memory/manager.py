"""
Legacy MemoryManager — DEPRECATED shim over PersistentMemory (v2).

There is exactly one memory engine in the codebase now: ``PersistentMemory``.
This shim preserves the old public surface (``inject_context``,
``submit_for_extraction``, ``start``/``stop``, the global singleton) so old
scripts keep working, but emits ``DeprecationWarning`` and delegates to the
v2 plugin. Notably, ``inject_context`` no longer makes ANY LLM calls — it
does a local lexical read, matching the v2 pull-first read path.

New code should use::

    from logicore.memory import PersistentMemory, PersistentMemoryConfig
    agent = Agent(...).use(PersistentMemory(PersistentMemoryConfig(scope="hybrid")))
"""

from __future__ import annotations

import logging
import warnings
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

from logicore.memory.config import PersistentMemoryConfig, resolve_memory_dir
from logicore.memory.plugin import PersistentMemory

__all__ = [
    "MemoryManager",
    "get_memory_manager",
    "reset_memory_manager",
    "resolve_memory_dir",
    "DEFAULT_MEMORY_DIR",
    "MEMORY_DIR_ENV_VAR",
]

DEFAULT_MEMORY_DIR = resolve_memory_dir()
MEMORY_DIR_ENV_VAR = "LOGICORE_MEMORY_DIR"

_DEPRECATION = (
    "MemoryManager is deprecated; use PersistentMemory via "
    "Agent(provider=..., memory=PersistentMemory(...)) or agent.use(PersistentMemory(...))."
)


class MemoryManager:
    """Thin deprecated wrapper delegating to :class:`PersistentMemory`."""

    def __init__(
        self,
        memory_dir: Optional[str] = None,
        llm_provider: Any = None,
        llm_model: Optional[str] = None,
        debug: bool = False,
        enabled: bool = True,
        throttle_interval: float = 1.0,
        transcript_window: int = 20,
        persistence_path: Optional[str] = None,
    ):
        warnings.warn(_DEPRECATION, DeprecationWarning, stacklevel=2)
        self.enabled = enabled
        self.debug = debug
        self.memory_dir = resolve_memory_dir(memory_dir)
        self._has_provider = llm_provider is not None
        self._llm_provider = llm_provider if not isinstance(llm_provider, str) else None
        config = PersistentMemoryConfig(
            scope="global",
            global_dir=self.memory_dir,
            worker_provider=llm_provider,
            worker_model=llm_model,
            enabled=enabled,
            debug=debug,
            max_delta_messages=max(1, int(transcript_window)),
        )
        self._plugin = PersistentMemory(config=config)

    # -- compat attributes (old code reached manager.store / .worker / .retriever)
    @property
    def store(self):
        return self._plugin.store

    @property
    def worker(self):
        return self._plugin.worker

    @property
    def retriever(self):
        return self._plugin.reader

    @property
    def plugin(self) -> PersistentMemory:
        return self._plugin

    # -- lifecycle (old async surface)
    async def start(self) -> None:
        self._plugin.start_worker()

    async def stop(self) -> None:
        try:
            self._plugin.flush(drain=True)
        finally:
            self._plugin.stop_worker()

    def flush(self) -> bool:
        return self._plugin.flush(drain=True)

    # -- prompt section (v1 dumped MEMORY.md; v2 returns the frozen bounded index)
    def get_memory_prompt_section(self) -> str:
        if not self.enabled:
            return ""
        self._plugin.ensure_started()
        index = self._plugin.frozen_index_text()
        if not index:
            return ""
        return f"## Persistent Memory\n\n{index}"

    # -- context injection: local lexical read only, ZERO LLM calls
    async def inject_context(
        self,
        messages: List[Dict[str, Any]],
        user_input: str,
        use_llm_selection: bool = False,  # ignored: v2 never selects via LLM
    ) -> List[Dict[str, Any]]:
        if not self.enabled:
            return messages
        self._plugin.ensure_started()
        result = self._plugin.read_memory(query=user_input, include_archive=True)
        if not result.get("found"):
            return messages
        lines = ["## Relevant Memories (local lexical match; call read_memory(id) for full text)"]
        for item in result["results"]:
            lines.append(f"- [{item['id']}] {item.get('title') or ''}: {item.get('snippet') or ''}")
        injection_msg = {
            "role": "system",
            "content": "<system-reminder>\n" + "\n".join(lines) + "\n</system-reminder>",
        }
        insert_idx = len(messages)
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].get("role") == "user":
                insert_idx = i
                break
        messages.insert(insert_idx, injection_msg)
        return messages

    async def submit_for_extraction(
        self,
        conversation: List[Dict[str, Any]],
        session_id: str = "default",
    ) -> None:
        if not self.enabled or not self._has_provider:
            return
        self._plugin.enqueue_delta(conversation, session_id=session_id)

    def reset_session(self) -> None:
        self._plugin.reset_session()

    def get_stats(self) -> Dict[str, Any]:
        stats = self._plugin.stats()
        stats["memory_dir"] = self.memory_dir
        stats["deprecated"] = True
        return stats


# Global memory manager instance (legacy singleton semantics preserved)
_global_manager: Optional[MemoryManager] = None


def get_memory_manager(
    memory_dir: Optional[str] = None,
    llm_provider: Any = None,
    llm_model: Optional[str] = None,
    debug: bool = False,
    enabled: bool = True,
    throttle_interval: float = 1.0,
    transcript_window: int = 20,
    persistence_path: Optional[str] = None,
) -> MemoryManager:
    """Get or create the (deprecated) global MemoryManager shim."""
    global _global_manager
    if _global_manager is None:
        _global_manager = MemoryManager(
            memory_dir=memory_dir,
            llm_provider=llm_provider,
            llm_model=llm_model,
            debug=debug,
            enabled=enabled,
            throttle_interval=throttle_interval,
            transcript_window=transcript_window,
            persistence_path=persistence_path,
        )
    return _global_manager


def reset_memory_manager() -> None:
    """Reset the global shim instance (stops its daemon worker)."""
    global _global_manager
    if _global_manager is not None:
        try:
            _global_manager._plugin.close()
        except Exception as exc:
            logger.debug("[memory-manager] close during reset failed: %s", exc)
    _global_manager = None
