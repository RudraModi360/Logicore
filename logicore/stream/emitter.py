"""
StreamEmitter: per-run async event bus (thread-safe, bounded backpressure).

The emitter is the single channel through which gateways and the orchestrator
publish :class:`StreamEvent` objects. Consumers drain it with ``async for``.

Design notes
------------
* Producer and consumer are decoupled through a bounded ``asyncio.Queue``
  (default ``maxsize=1024``) for real backpressure and isolation.
* Cross-thread ``emit()`` calls are marshalled onto the owning event loop via
  ``loop.call_soon_threadsafe(...)`` instead of mutating ``asyncio.Queue``
  directly from worker threads.
* A ``None`` sentinel marks end-of-stream.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Dict, List, Optional

from .events import StreamEvent, StreamEventType

logger = logging.getLogger(__name__)


class StreamEmitter:
    """Thread-safe async event bus for a single agent or gateway run."""

    def __init__(
        self,
        session_id: Optional[str] = None,
        run_id: Optional[str] = None,
        *,
        maxsize: int = 1024,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ):
        self.session_id = session_id
        self.run_id = run_id
        self._maxsize = max(0, int(maxsize))
        self._queue: "asyncio.Queue[Optional[StreamEvent]]" = asyncio.Queue(maxsize=self._maxsize)
        try:
            self._loop: Optional[asyncio.AbstractEventLoop] = loop or asyncio.get_running_loop()
        except RuntimeError:
            self._loop = loop
        self._seq = 0
        self._seq_lock = threading.Lock()
        self.final: Any = None
        self.usage: Optional[Dict[str, Any]] = None
        self._text_parts: List[str] = []
        self._closed = False
        self._sentinel_pending = False

    def _capture_loop(self) -> None:
        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                logger.debug("Ignored exception in logicore/stream/emitter.py:%d", 61, exc_info=True)

    # --- Publishing -------------------------------------------------------

    def _normalize(self, event: Any) -> StreamEvent:
        if isinstance(event, StreamEvent):
            ev = event
        elif isinstance(event, dict):
            ev = StreamEvent.from_dict(event)
        else:
            raise TypeError(f"Cannot emit non-event object: {type(event)!r}")
        if ev.session_id is None:
            ev.session_id = self.session_id
        if ev.run_id is None:
            ev.run_id = self.run_id
        if ev.seq == 0:
            with self._seq_lock:
                self._seq += 1
                ev.seq = self._seq
        # Track canonical text & usage so AgentRunResult.text / .usage stay live.
        if ev.type == StreamEventType.TOKEN:
            delta = ev.data.get("delta", "") if isinstance(ev.data, dict) else ""
            if isinstance(delta, str) and delta:
                self._text_parts.append(delta)
        elif ev.type == StreamEventType.USAGE and isinstance(ev.data, dict):
            self.usage = dict(ev.data)
        elif ev.type == StreamEventType.DONE and isinstance(ev.data, dict):
            if "content" in ev.data and self.final is None:
                self.final = ev.data["content"]
        return ev

    @property
    def text(self) -> str:
        """Final response text when complete, or tokens streamed so far."""
        if self.final is not None:
            return str(self.final)
        return "".join(self._text_parts)

    def _on_owning_loop(self) -> bool:
        if self._loop is None:
            return True
        try:
            return asyncio.get_running_loop() is self._loop
        except RuntimeError:
            return False

    def _enqueue_nowait_safe(self, ev: Optional[StreamEvent]) -> None:
        if ev is None:
            if self._sentinel_pending:
                return
            try:
                self._queue.put_nowait(None)
                self._sentinel_pending = True
            except asyncio.QueueFull:
                # Guarantee termination even if consumer stalled: drop oldest heartbeat/item
                try:
                    self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    logger.debug("Ignored exception in logicore/stream/emitter.py:%d", 119, exc_info=True)
                try:
                    self._queue.put_nowait(None)
                    self._sentinel_pending = True
                except asyncio.QueueFull:
                    logger.warning("StreamEmitter could not enqueue end-of-stream sentinel")
            return
        try:
            self._queue.put_nowait(ev)
        except asyncio.QueueFull:
            if ev.type == StreamEventType.HEARTBEAT:
                return
            logger.warning(
                "StreamEmitter queue full (maxsize=%d); dropping event type=%s seq=%d",
                self._maxsize, ev.type, ev.seq,
            )

    def emit(self, event: Any) -> None:
        """Publish an event synchronously (safe from both loop & worker threads)."""
        if self._closed:
            return
        self._capture_loop()
        ev = self._normalize(event)
        if self._loop is not None and not self._loop.is_closed() and not self._on_owning_loop():
            try:
                self._loop.call_soon_threadsafe(self._enqueue_nowait_safe, ev)
            except RuntimeError:
                logger.debug("Ignored exception in logicore/stream/emitter.py:%d", 146, exc_info=True)
            return
        self._enqueue_nowait_safe(ev)

    async def emit_async(self, event: Any) -> None:
        """Publish an event with async backpressure when the queue is full."""
        if self._closed:
            return
        self._capture_loop()
        ev = self._normalize(event)
        await self._queue.put(ev)

    def close(self) -> None:
        """Signal end-of-stream by pushing the sentinel (thread-safe)."""
        if self._closed:
            return
        self._closed = True
        self._capture_loop()
        if self._loop is not None and not self._loop.is_closed() and not self._on_owning_loop():
            try:
                self._loop.call_soon_threadsafe(self._enqueue_nowait_safe, None)
            except RuntimeError:
                logger.debug("Ignored exception in logicore/stream/emitter.py:%d", 168, exc_info=True)
            return
        self._enqueue_nowait_safe(None)

    # --- Consuming --------------------------------------------------------

    def __aiter__(self):
        return self._drain()

    async def _drain(self):
        self._capture_loop()
        while True:
            item = await self._queue.get()
            if item is None:
                return
            yield item

    # --- Convenience constructors ----------------------------------------

    def make(self, type: "StreamEventType | str", data: Optional[Dict[str, Any]] = None) -> StreamEvent:
        """Build a scoped :class:`StreamEvent` without emitting it."""
        return StreamEvent.create(type, data, session_id=self.session_id, run_id=self.run_id)


__all__ = ["StreamEmitter"]
