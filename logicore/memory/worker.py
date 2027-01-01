"""MemoryDaemonWorker — background daemon thread for Persistent Memory v2.

Mirrors ``logicore/storage/snapshot/worker.py:SnapshotWorker``:
dedicated daemon thread + ``queue.Queue`` + crash-safe JSONL outbox
(``queue/pending_jobs.jsonl``, recovered on start) + bounded ``atexit``
drain + dead-letter log (``logs/worker_errors.jsonl``).

The worker owns one event loop for its lifetime (created and used only
inside the worker thread) because providers expose async ``chat()`` and
must never be driven from the main agent loop. The worker LLM provider is
resolved lazily inside the worker thread for the same reason.

Failure isolation: no exception ever propagates to the main agent; failed
jobs retry with RetryPolicy backoff, trip a circuit breaker after repeated
failures, and are finally dead-lettered.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import queue as queue_module
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

from logicore.memory.config import PersistentMemoryConfig
from logicore.memory.grounding import is_grounded
from logicore.memory.rollup import DualConditionRollup
from logicore.memory.salience import SalienceGate
from logicore.memory.storage import ScopedMemoryStore
from logicore.memory.types import (
    LEGACY_TYPE_MAPPING,
    MemoryDomain,
    MemoryKind,
    MemoryMetadata,
    MemoryStability,
    MemoryType,
)
from logicore.providers.policies import RetryPolicy, _classify_failure_standalone

logger = logging.getLogger(__name__)

EXTRACT_SYSTEM_PROMPT = """You are a memory extraction subagent for a persistent-memory system.
Given the compact ACTIVE_INDEX and one incremental conversation delta, return a JSON
array of operations: create / update only (never delete). Each operation:
{"action": "create"|"update", "memory_id": "mem_042" (required for update),
 "slug": "short_snake_case", "domain": "...", "kind": "...", "stability": "...",
 "confidence": 0-1, "importance": 0-1, "pinned": false,
 "index_summary": "one-line summary for the index", "tags": [...], "body": "..."}
Domains: identity|preferences|relationships|knowledge|domain|additional_learning|operational
Kinds: fact|guideline|context|pointer|lesson. Stability: stable|evolving|volatile|ephemeral.
The body MUST contain the concrete grounded facts from the delta (never a bare
timestamp, never a restatement of the question). Return ONLY a JSON array; [] if
nothing is worth remembering. Do not duplicate what the index already has — update it."""


class _DeltaOperation(BaseModel):
    action: str
    memory_id: Optional[str] = None
    slug: Optional[str] = None
    filename: Optional[str] = None  # legacy tolerance
    domain: Optional[str] = None
    kind: Optional[str] = None
    stability: Optional[str] = "evolving"
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    pinned: bool = False
    index_summary: Optional[str] = None
    description: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    body: str = ""

    @field_validator("domain", "kind", "stability")
    @classmethod
    def _enum_or_none(cls, v, info):
        allowed = {
            "domain": {d.value for d in MemoryDomain},
            "kind": {k.value for k in MemoryKind},
            "stability": {s.value for s in MemoryStability},
        }[info.field_name]
        if v is not None and v not in allowed:
            return "evolving" if info.field_name == "stability" else None
        return v


def _parse_operations(response: str) -> List[_DeltaOperation]:
    if not response:
        return []
    match = re.search(r"\[.*\]", response, re.DOTALL)
    if not match:
        # Tolerate a single object reply too.
        obj = re.search(r"\{.*\}", response, re.DOTALL)
        if not obj:
            return []
        try:
            raw = json.loads(obj.group(0))
        except json.JSONDecodeError:
            return []
        raw = [raw]
    else:
        try:
            raw = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    ops: List[_DeltaOperation] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        if item.get("action") not in ("create", "update"):
            continue
        try:
            ops.append(_DeltaOperation.model_validate(item))
        except ValidationError as exc:
            logger.debug("[memory-worker] invalid op dropped: %s", exc)
    return ops


def _is_explicit_empty(response: str) -> bool:
    text = (response or "").strip()
    fence = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    return text in ("[]", "")


class MemoryDaemonWorker:
    """Single daemon thread draining extraction/touch/rollup jobs."""

    def __init__(
        self,
        store: ScopedMemoryStore,
        config: PersistentMemoryConfig,
        on_idle: Optional[Callable[[], None]] = None,
    ):
        self.store = store
        self.config = config
        self._on_idle = on_idle
        self._gate = SalienceGate(config)
        self._retry_policy = RetryPolicy(
            max_attempts=max(1, config.max_retries), base_delay=config.retry_base_delay
        )
        self._queue: queue_module.Queue = queue_module.Queue()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._processing = False
        self._drained = threading.Event()
        self._drained.set()
        self._atexit_registered = False
        self._provider: Any = None
        self._provider_resolved = False
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._total_extractions = 0
        self._total_rollups = 0
        self._failed_jobs = 0
        self._last_error: Optional[str] = None
        self._rollup = DualConditionRollup(store, config, llm_caller=self._call_llm_text)

    # ------------------------------------------------------------- lifecycle

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def pending_count(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._drained.clear()
        if not self._atexit_registered:
            atexit.register(self._atexit_shutdown)
            self._atexit_registered = True
        self._thread = threading.Thread(
            target=self._thread_main, name="memory-worker", daemon=True
        )
        self._thread.start()
        # Crash recovery: re-enqueue anything left in the JSONL outbox.
        try:
            recovered = self.store.list_jobs()
            for job in recovered:
                self._queue.put_nowait(job)
            if recovered:
                logger.debug("[memory-worker] recovered %d pending job(s)", len(recovered))
        except Exception as exc:
            logger.warning("[memory-worker] outbox recovery failed: %s", exc)

    def stop(self, timeout: float = 2.0) -> None:
        if not self._running:
            return
        self._running = False
        try:
            self._queue.put_nowait(None)
        except Exception as exc:
            logger.debug("[memory-worker] stop sentinel enqueue failed: %s", exc)
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=timeout)
        self._thread = None

    def _atexit_shutdown(self) -> None:
        if self._running:
            self.stop(timeout=self.config.drain_timeout)

    def wait_drained(self, timeout: float = 30.0) -> bool:
        return self._drained.wait(timeout=timeout)

    # ------------------------------------------------------------- enqueue

    def enqueue(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """Enqueue a job. Never raises.

        Only ``extract`` jobs are persisted to the crash-safe JSONL outbox:
        they carry conversation deltas that must survive a crash. ``touch``
        and ``rollup_check`` jobs are idempotent/cosmetic and stay in-memory
        only, so read paths never churn the outbox on disk.
        """
        job = dict(job)
        job.setdefault("job_id", f"job_{uuid.uuid4().hex[:12]}")
        job.setdefault("created_at", datetime.now().isoformat())
        job.setdefault("attempts", 0)
        if job.get("kind", "extract") == "extract":
            try:
                self.store.append_job(job)
            except Exception as exc:
                logger.warning("[memory-worker] outbox append failed: %s", exc)
        if self._running:
            self._drained.clear()
            self._queue.put_nowait(job)
        return job

    # ------------------------------------------------------------- thread

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._async_loop())
        except Exception as exc:  # failure isolation: thread dies quiet, health() reports it
            logger.warning("[memory-worker] worker loop exited: %s", exc)
            self._last_error = str(exc)
        finally:
            try:
                loop.close()
            except Exception as exc:
                logger.debug("[memory-worker] event loop close failed: %s", exc)

    async def _async_loop(self) -> None:
        while self._running:
            try:
                job = await asyncio.to_thread(self._queue.get, timeout=0.5)
            except queue_module.Empty:
                # Idle tick: let the plugin flush its delta buffer (idle debounce).
                if self._on_idle:
                    try:
                        self._on_idle()
                    except Exception as exc:
                        logger.debug("[memory-worker] idle flush hook failed: %s", exc)
                if self._queue.empty() and not self._processing:
                    self._drained.set()
                continue
            except Exception as exc:
                logger.debug("[memory-worker] queue poll failed: %s", exc)
                continue
            if job is None:  # stop sentinel
                try:
                    self._queue.task_done()
                except ValueError as exc:
                    logger.debug("[memory-worker] stop sentinel task_done failed: %s", exc)
                break
            self._processing = True
            try:
                await self._process_job(job)
            except Exception as exc:
                self._last_error = str(exc)
                logger.warning("[memory-worker] job failed: %s", exc)
            finally:
                self._processing = False
                try:
                    self._queue.task_done()
                except ValueError as exc:
                    logger.debug("[memory-worker] job task_done failed: %s", exc)
                if self._queue.empty():
                    self._drained.set()

    def _resolve_provider(self) -> Any:
        if self._provider_resolved:
            return self._provider
        self._provider_resolved = True
        raw = self.config.worker_provider
        if raw is None:
            self._provider = None
        elif isinstance(raw, str):
            try:
                from logicore.providers.factory import create_provider

                self._provider = create_provider(
                    raw,
                    model=self.config.worker_model,
                    api_key=self.config.worker_api_key,
                    endpoint=self.config.worker_endpoint,
                )
            except Exception as exc:
                logger.warning("[memory-worker] provider %r unavailable: %s", raw, exc)
                self._provider = None
        else:
            self._provider = raw  # instance supplied by the caller
        return self._provider

    async def _call_llm_text(
        self,
        messages: List[Dict[str, Any]],
        *,
        retry: bool = True,
    ) -> Optional[str]:
        provider = self._resolve_provider()
        if provider is None:
            return None
        if not retry:
            # Single attempt: caller (_process_job) owns retry, backoff, circuit breaker, and dead-lettering.
            response = await provider.chat(messages)
            return response.content if hasattr(response, "content") else str(response)
        attempt = 1
        while True:
            try:
                response = await provider.chat(messages)
                return response.content if hasattr(response, "content") else str(response)
            except Exception as exc:
                category = _classify_failure_standalone(exc)
                if not self._retry_policy.should_retry(category, attempt):
                    logger.debug("[memory-worker] LLM terminal failure (%s): %s", category, exc)
                    return None
                await asyncio.sleep(self._retry_policy.calculate_delay(attempt, category))
                attempt += 1

    # ------------------------------------------------------------- processing

    async def _process_job(self, job: Dict[str, Any]) -> None:
        kind = job.get("kind", "extract")
        # Circuit breaker: pause instead of spinning against a dead Ollama.
        while time.time() < self._circuit_open_until and self._running:
            await asyncio.sleep(0.5)
        try:
            if kind == "touch":
                self._process_touch(job)
            elif kind == "rollup_check":
                await self._process_rollup_check(job)
            else:
                await self._process_extract(job)
            self._consecutive_failures = 0
            self._ack(job)
        except Exception as exc:
            self._last_error = str(exc)
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.config.circuit_failure_threshold:
                self._circuit_open_until = time.time() + self.config.circuit_cooldown_seconds
                logger.warning(
                    "[memory-worker] circuit open for %.0fs after %d consecutive failures",
                    self.config.circuit_cooldown_seconds, self._consecutive_failures,
                )
            attempts = int(job.get("attempts", 0)) + 1
            if attempts <= self.config.max_retries:
                job["attempts"] = attempts
                delay = self._retry_policy.calculate_delay(attempts, _classify_failure_standalone(exc))
                await asyncio.sleep(delay)
                if self._running:
                    self._queue.put_nowait(job)
            else:
                self._failed_jobs += 1
                try:
                    self.store.append_dead_letter({
                        "job_id": job.get("job_id"), "kind": kind,
                        "error": str(exc), "failed_at": datetime.now().isoformat(),
                        "session_id": job.get("session_id"),
                    })
                except Exception as dl_exc:
                    logger.warning("[memory-worker] dead-letter write failed: %s", dl_exc)
                self._ack(job)

    def _ack(self, job: Dict[str, Any]) -> None:
        # Only extract jobs were written to the outbox (see enqueue()).
        if job.get("kind", "extract") != "extract":
            return
        try:
            self.store.remove_job(str(job.get("job_id", "")))
        except Exception as exc:
            logger.warning("[memory-worker] outbox ack failed for %s: %s", job.get("job_id"), exc)

    def _process_touch(self, job: Dict[str, Any]) -> None:
        from pathlib import Path

        path = job.get("path")
        if not path:
            return
        try:
            self.store.touch_last_accessed(Path(path), root_name=job.get("root"))
        except (ValueError, KeyError) as exc:
            logger.warning("[memory-worker] rejected unconfined touch path %r: %s", path, exc)

    async def _process_rollup_check(self, job: Dict[str, Any]) -> None:
        for root_name in job.get("roots") or list(self.store.roots.keys()):
            stats = await self._rollup.maybe_rollup(root_name)
            self._total_rollups += int(stats.get("rolled_up", 0))

    async def _process_extract(self, job: Dict[str, Any]) -> None:
        delta: List[Dict[str, Any]] = job.get("delta") or []
        if not self._gate.is_salient(delta):
            return  # dropped with 0 LLM calls
        provider = self._resolve_provider()
        if provider is None:
            raise RuntimeError("memory worker LLM provider is not configured")

        index_text = self.store.load_active_index_text(
            self.config.read_root_names(), max_lines=self.config.max_active_index_lines
        )
        transcript = self._format_delta(delta)
        response = await self._call_llm_text([
            {"role": "system", "content": EXTRACT_SYSTEM_PROMPT},
            {"role": "user", "content": (
                f"ACTIVE_INDEX:\n{index_text or '(empty)'}\n\n"
                f"NEW DELTA (since last extraction):\n{transcript}\n\n"
                "Return a JSON array of create/update operations, or []."
            )},
        ], retry=False)
        if not response:
            raise RuntimeError("empty response from memory worker LLM")
        ops = _parse_operations(response)
        if not ops:
            if _is_explicit_empty(response):
                return
            raise RuntimeError("unparseable memory worker LLM response")

        touched_roots = set()
        for op in ops:
            root_name = self._apply_op(op)
            if root_name:
                touched_roots.add(root_name)
        self._total_extractions += 1
        for root_name in touched_roots:
            with self.store.locked(root_name):
                self.store.rebuild_index(root_name)
            stats = await self._rollup.maybe_rollup(root_name)
            self._total_rollups += int(stats.get("rolled_up", 0))

    def _format_delta(self, delta: List[Dict[str, Any]]) -> str:
        lines = []
        total = 0
        for msg in delta[-self.config.max_delta_messages:]:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if not isinstance(content, str):
                content = str(content)
            clipped = content[:1000]
            lines.append(f"{role}: {clipped}")
            total += len(clipped)
            if total >= self.config.max_delta_chars:
                break
        return "\n".join(lines)[: self.config.max_delta_chars]

    def _apply_op(self, op: _DeltaOperation) -> Optional[str]:
        if not is_grounded(op.body):
            logger.debug("[memory-worker] skipping ungrounded op body")
            return None
        domain_value = op.domain
        # Legacy type hint fallback when the model only sent domain-less ops.
        if not domain_value:
            domain_value = MemoryDomain.KNOWLEDGE.value
        domain = MemoryDomain(domain_value)
        kind = MemoryKind(op.kind) if op.kind else MemoryKind.FACT
        stability = MemoryStability(op.stability or "evolving")
        # Reverse legacy mapping is only a hint; MemoryType is required by the dataclass.
        try:
            legacy_type = next(t for t, (d, _k) in LEGACY_TYPE_MAPPING.items() if d == domain)
        except StopIteration:
            legacy_type = MemoryType.PROJECT
        summary = op.index_summary or op.description or ""

        if op.action == "update" and op.memory_id:
            hit = self.store.find_by_id(op.memory_id, self.config.read_root_names())
            if hit:
                root_name, existing_path, metadata, _body = hit
                # Keep the existing filename slug so the update overwrites in place
                # instead of orphaning a second file with the same memory_id.
                stem = existing_path.stem
                existing_slug = stem[len(op.memory_id) + 1:] if stem.startswith(f"{op.memory_id}_") else None
                metadata.domain = domain
                metadata.kind = kind
                metadata.stability = stability
                metadata.confidence = op.confidence
                metadata.importance = op.importance
                metadata.pinned = bool(op.pinned or metadata.pinned)
                if summary:
                    metadata.description = summary
                    metadata.index_summary = summary
                if op.tags:
                    metadata.tags = op.tags
                with self.store.locked(root_name):
                    self.store.write_entry(root_name, metadata, op.body, slug=op.slug or existing_slug)
                return root_name

        # create (also the fallback when an update target no longer exists)
        root_name = self.config.write_root_for_domain(domain_value)
        metadata = MemoryMetadata(
            name=op.slug or "memory",
            description=summary,
            type=legacy_type,
            domain=domain,
            kind=kind,
            confidence=op.confidence,
            importance=op.importance,
            stability=stability,
            tags=op.tags,
            pinned=op.pinned,
            index_summary=summary or None,
        )
        with self.store.locked(root_name):
            self.store.write_entry(root_name, metadata, op.body, slug=op.slug)
        return root_name

    # ------------------------------------------------------------- health

    def health(self) -> Dict[str, Any]:
        return {
            "running": self._running,
            "queue_depth": self._queue.qsize(),
            "circuit_open": time.time() < self._circuit_open_until,
            "total_extractions": self._total_extractions,
            "total_rollups": self._total_rollups,
            "failed_jobs": self._failed_jobs,
            "last_error": self._last_error,
        }
