"""
AgentRunResult: the unified async streaming return object.

Returned by ``agent.stream_run(...)`` and ``agent.astream(...)``:

* Direct async iteration: ``async for event in run:``
* Token-only stream:      ``async for tok in run.tokens():``
* Reasoning-only stream:  ``async for r in run.reasoning():``
* SSE frames:             ``StreamingResponse(run.to_sse(), media_type="text/event-stream")``
* Final result awaitable: ``final = await run``
* Properties:             ``run.text``, ``run.usage``, ``run.session_id``, ``run.run_id``
"""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterable, Dict, Optional

from .emitter import StreamEmitter
from .events import StreamEvent, StreamEventType
from .sse import as_sse


class AgentRunResult:
    """Unified async streaming + awaitable result for an agent run."""

    def __init__(self, emitter: StreamEmitter, task: "asyncio.Task", agent: Any = None):
        self._emitter = emitter
        self._task = task
        self._agent = agent
        self._consumed = False

    @property
    def session_id(self) -> Optional[str]:
        return self._emitter.session_id

    @property
    def run_id(self) -> Optional[str]:
        return self._emitter.run_id

    @property
    def text(self) -> str:
        """Final response text when complete, or streamed tokens so far."""
        return self._emitter.text

    @property
    def usage(self) -> Optional[Dict[str, Any]]:
        """Most recent canonical usage/cost payload emitted during the run."""
        return self._emitter.usage

    # --- Iterate events ---------------------------------------------------

    def __aiter__(self) -> AsyncIterable[StreamEvent]:
        """Iterate :class:`StreamEvent` objects directly (``async for ev in run:``)."""
        return self.stream_events()

    async def stream_events(self) -> AsyncIterable[StreamEvent]:
        """Drain streamed events until the run completes or is cancelled."""
        self._consumed = True
        try:
            async for ev in self._emitter:
                yield ev
        except (GeneratorExit, asyncio.CancelledError):
            self.cancel()
            raise
        if not self._task.done():
            await self._task

    async def tokens(self) -> AsyncIterable[str]:
        """Yield assistant text delta tokens only (LangChain-style)."""
        async for ev in self.stream_events():
            if ev.type == StreamEventType.TOKEN:
                delta = ev.data.get("delta", "") if isinstance(ev.data, dict) else ""
                if delta:
                    yield delta

    async def reasoning(self) -> AsyncIterable[str]:
        """Yield reasoning / thinking delta chunks only."""
        async for ev in self.stream_events():
            if ev.type == StreamEventType.REASONING:
                delta = ev.data.get("delta", "") if isinstance(ev.data, dict) else ""
                if delta:
                    yield delta

    async def to_sse(self, *, with_done: bool = True) -> AsyncIterable[str]:
        """Yield Server-Sent Events (SSE) frames directly."""
        async for frame in as_sse(self.stream_events(), with_done=with_done):
            yield frame

    # --- Await final result ----------------------------------------------

    def __await__(self):
        return self._finalize().__await__()

    async def _finalize(self) -> Any:
        await self._task
        return self._emitter.final

    # --- Control ----------------------------------------------------------

    def cancel(self) -> None:
        """Cancel the underlying agent run and close the stream."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._emitter.close()

    @property
    def cancelled(self) -> bool:
        return self._task is not None and self._task.cancelled()


__all__ = ["AgentRunResult"]
