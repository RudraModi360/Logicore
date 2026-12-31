"""read_memory / save_memory tools for Persistent Memory v2.

Registered dynamically by ``PersistentMemory.attach_to`` — when memory is
not attached, no tool exists at all (strict opt-in modularity).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from pydantic import BaseModel, Field

from logicore.memory.reader import MemoryReader
from logicore.tools.base import BaseTool, ToolResult


class ReadMemoryParams(BaseModel):
    memory_id: Optional[str] = Field(
        None, description="Direct memory id, e.g. 'mem_042' or archive pointer 'arc_2026_11'."
    )
    query: Optional[str] = Field(
        None, description="Keyword search over active and archived memories (no LLM)."
    )
    include_archive: bool = Field(True, description="Include archived digests/files in lookup and search.")
    max_chars: int = Field(4000, ge=200, le=50000, description="Hard output ceiling in characters.")


class ReadMemoryTool(BaseTool):
    name = "read_memory"
    description = (
        "Load full details of a persistent memory from the frozen index in the system "
        "prompt. Use memory_id from the index (mem_* or arc_*) for an exact load, or "
        "query for a keyword search. Read-only; no LLM is involved."
    )
    args_schema = ReadMemoryParams

    def __init__(self, reader: MemoryReader):
        self._reader = reader

    def is_read_only(self, args: Optional[dict] = None) -> bool:
        return True

    def is_concurrency_safe(self, args: Optional[dict] = None) -> bool:
        return True

    def run(
        self,
        memory_id: Optional[str] = None,
        query: Optional[str] = None,
        include_archive: bool = True,
        max_chars: int = 4000,
        **kwargs: Any,
    ) -> ToolResult:
        result = self._reader.read(
            memory_id=memory_id,
            query=query,
            include_archive=include_archive,
            max_chars=max_chars,
        )
        if not result.get("found"):
            return ToolResult(
                success=False,
                error=result.get("message") or "No matching memory found.",
                capped=True,
            )
        blocks = []
        for item in result["results"]:
            pin = " | pinned" if item.get("pinned") else ""
            lines = [f"[{item['id']} | {item['scope']}{pin}] {item.get('title') or ''}"]
            if item.get("archived") and item.get("archived_file_ids"):
                lines.append(
                    "Archived entries (call read_memory with one of these ids for verbatim text): "
                    + ", ".join(item["archived_file_ids"])
                )
            lines.append(item.get("body") or item.get("snippet") or "")
            blocks.append("\n".join(lines).strip())
        return ToolResult(success=True, content="\n\n".join(blocks), capped=True)


class SaveMemoryParams(BaseModel):
    title: str = Field(..., description="Short snake_case slug/title for the memory.")
    body: str = Field(..., description="The concrete grounded facts to persist.")
    domain: str = Field("knowledge", description="identity|preferences|relationships|knowledge|domain|operational|additional_learning")
    kind: str = Field("fact", description="fact|guideline|context|pointer|lesson")
    importance: float = Field(0.7, ge=0.0, le=1.0)
    pinned: bool = Field(False, description="Pinned memories are never archived by roll-up.")


class SaveMemoryTool(BaseTool):
    """Explicit save (only registered when config.enable_explicit_save_tool)."""

    name = "save_memory"
    description = "Explicitly persist one memory now (synchronous, bypasses background extraction)."
    args_schema = SaveMemoryParams

    def __init__(self, save_fn: Callable[..., dict]):
        self._save_fn = save_fn

    def is_read_only(self, args: Optional[dict] = None) -> bool:
        return False

    def is_concurrency_safe(self, args: Optional[dict] = None) -> bool:
        return False

    def run(self, title: str, body: str, domain: str = "knowledge", kind: str = "fact",
            importance: float = 0.7, pinned: bool = False, **kwargs: Any) -> ToolResult:
        try:
            saved = self._save_fn(
                title=title, body=body, domain=domain, kind=kind,
                importance=importance, pinned=pinned,
            )
        except Exception as exc:  # failure isolation: never break the agent loop
            return ToolResult(success=False, error=f"save_memory failed: {exc}", capped=True)
        return ToolResult(
            success=True,
            content=f"Saved {saved.get('memory_id')} ({saved.get('scope')}): {title}",
            capped=True,
        )
