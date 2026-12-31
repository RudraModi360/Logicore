"""
Base gateway classes and shared utilities.

Provides the abstract ProviderGateway and NormalizedMessage format
used by all provider gateways.
"""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, Callable, Tuple
import asyncio
import inspect
import logging
import re as _re

logger = logging.getLogger(__name__)


def _gateway_debug(gateway: "ProviderGateway", message: str):
    """Emit gateway debug logs only when provider debug mode is enabled."""
    if getattr(gateway.provider, "debug", False):
        logger.debug(f"[Gateway:{gateway.provider_name}] {message}")


class NormalizedMessage:
    """Standard message format returned by all gateways."""

    def __init__(self, role: str, content: str = "", tool_calls: List[Dict[str, Any]] = None,
                 name: str = None, tool_call_id: str = None, extra: Dict[str, Any] = None,
                 usage: Optional[Dict[str, Any]] = None, finish_reason: Optional[str] = None,
                 reasoning: Optional[str] = None, reasoning_tokens: Optional[int] = None,
                 thought_signature: Optional[bytes] = None, server_capped: bool = False):
        self.role = role
        self.content = content
        self.tool_calls = tool_calls or []
        self.name = name
        self.tool_call_id = tool_call_id
        self.extra = extra or {}
        self.usage = usage
        self.finish_reason = finish_reason
        self.reasoning = reasoning
        if reasoning_tokens is None and isinstance(usage, dict):
            od = usage.get("output_tokens_details") or usage.get("completion_tokens_details") or {}
            if isinstance(od, dict) and od.get("reasoning_tokens") is not None:
                reasoning_tokens = int(od["reasoning_tokens"])
        self.reasoning_tokens = reasoning_tokens
        self.thought_signature = thought_signature
        self.server_capped = bool(server_capped)

    @property
    def is_truncated(self) -> bool:
        from .errors import is_truncated_reason
        return bool(self.server_capped or is_truncated_reason(self.finish_reason))

    def to_dict(self) -> Dict[str, Any]:
        result = {"role": self.role, "content": self.content}
        if self.tool_calls:
            result["tool_calls"] = self.tool_calls
        if self.name:
            result["name"] = self.name
        if self.tool_call_id:
            result["tool_call_id"] = self.tool_call_id
        if self.finish_reason:
            result["finish_reason"] = self.finish_reason
        if self.reasoning:
            result["reasoning"] = self.reasoning
        if self.reasoning_tokens is not None:
            result["reasoning_tokens"] = self.reasoning_tokens
        if self.server_capped:
            result["server_capped"] = True
        if self.thought_signature is not None:
            result["thought_signature"] = self.thought_signature
        if self.extra:
            result.update(self.extra)
        return result


class ProviderGateway(ABC):
    """Abstract base for all provider gateways."""

    def __init__(self, provider):
        self.provider = provider
        self.model_name = (
            provider.get_model_name()
            if hasattr(provider, "get_model_name")
            else provider.model_name
        )
        self.provider_name = getattr(provider, "provider_name", "unknown")

    @abstractmethod
    async def chat(
        self, messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[List[str]] = None,
    ) -> NormalizedMessage:
        pass

    @abstractmethod
    async def chat_stream(
        self, messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        on_token: Optional[Callable[[str], None]] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[List[str]] = None,
    ) -> NormalizedMessage:
        pass

    async def stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[List[str]] = None,
        *,
        session_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ):
        """Canonical async iterator of :class:`StreamEvent` across all providers.

        Wraps :meth:`chat_stream` onto a bounded, thread-safe
        :class:`StreamEmitter` so callers never have to write per-provider
        ``on_token`` / ``on_event`` callback handlers.
        """
        from logicore.stream.emitter import StreamEmitter
        from logicore.stream.events import StreamEvent, StreamEventType

        emitter = StreamEmitter(session_id=session_id, run_id=run_id)

        async def _on_event(ev: Dict[str, Any]) -> None:
            emitter.emit(ev)

        async def _produce() -> None:
            try:
                result = await self.chat_stream(
                    messages,
                    tools=tools,
                    on_event=_on_event,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    reasoning_effort=reasoning_effort,
                    stop=stop,
                )
                emitter.final = result
                if result.usage is not None:
                    usage_payload = (
                        result.usage
                        if isinstance(result.usage, dict)
                        else {"raw": result.usage}
                    )
                    emitter.emit(StreamEvent.create(StreamEventType.USAGE, usage_payload))
                emitter.emit(StreamEvent.create(
                    StreamEventType.DONE,
                    {
                        "content": result.content or "",
                        "tool_calls": result.tool_calls or [],
                        "finish_reason": getattr(result, "finish_reason", None),
                    },
                ))
            except asyncio.CancelledError:
                emitter.emit(StreamEvent.create(
                    StreamEventType.DONE,
                    {"content": emitter.text, "cancelled": True},
                ))
                raise
            except Exception as exc:
                emitter.emit(StreamEvent.create(
                    StreamEventType.ERROR,
                    {"message": str(exc), "recoverable": False},
                ))
            finally:
                emitter.close()

        task = asyncio.create_task(_produce())
        try:
            async for ev in emitter:
                yield ev
        finally:
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                logger.debug("Ignored exception in logicore/gateway/base.py:%d", 190, exc_info=True)


def invalid_json_args(raw_args: str, exc: Exception) -> Dict[str, Any]:
    """Structured diagnostic payload for unparseable tool-call arguments."""
    raw = str(raw_args or "")
    stripped = raw.strip()
    pos = getattr(exc, "pos", None)
    msg = getattr(exc, "msg", str(exc))
    err_detail = f"{msg} (at char {pos} of {len(raw)})" if pos is not None else f"{msg} (len={len(raw)})"
    return {
        "__invalid_json__": raw[:300],
        "__invalid_json_error__": err_detail,
        "__invalid_json_len__": len(raw),
        "__invalid_json_truncated__": bool(stripped and not stripped.endswith("}")),
        "__invalid_json_collision__": "}{" in stripped,
    }


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

async def _dispatch_token(on_token, token):
    """Call on_token callback, handling both sync and async."""
    if on_token:
        if inspect.iscoroutinefunction(on_token):
            await on_token(token)
        else:
            on_token(token)


async def _dispatch_event(on_event, type: str, data: Dict[str, Any]) -> None:
    """
    Emit a structured stream event to the consumer's ``on_event`` sink.

    ``on_event`` receives a plain dict ``{"type": ..., "data": ...}`` so it can
    be forwarded straight into a :class:`~logicore.stream.emitter.StreamEmitter`.
    Handles both sync and async sinks. Exceptions in the sink are swallowed so a
    broken UI callback can never break the agent loop.

    **Suspension guarantee** — even when ``on_event`` is a sync callback, this
    function yields control back to the event loop so a concurrent consumer (e.g.
    ``async for ev in run.stream_events()``) can drain the event. Without this,
    all events pile up in the asyncio queue and burst out together once the
    provider stream ends, defeating the purpose of streaming.
    """
    if not on_event:
        return
    event = {"type": str(type), "data": data or {}}
    try:
        if inspect.iscoroutinefunction(on_event):
            await on_event(event)
        else:
            on_event(event)
            await asyncio.sleep(0)  # yield so consumer can drain the event
    except Exception as exc:
        # Isolation: a failing consumer must not crash the provider stream.
        logger.warning("on_event callback raised %s: %s", type(exc).__name__, exc)


# ---------------------------------------------------------------------------
# Stream liveness: heartbeat + idle timeout
#
# Provider streams run in worker threads feeding a sync ``queue.Queue`` (or,
# for Gemini, a true async iterator). The previous pattern — a blocking
# ``q.get(timeout=60)`` inside ``async def`` — froze the event loop for the
# whole inter-chunk gap and then silently truncated the reply on timeout.
# These helpers wait without blocking the loop, emit a ``heartbeat`` event
# while the model is quiet (so consumers can tell "thinking" from "dead"),
# and raise ``StreamIdleTimeout`` after a long total silence instead of
# returning partial content as if complete.
# ---------------------------------------------------------------------------

STREAM_IDLE_TIMEOUT_SECONDS = 180.0
STREAM_HEARTBEAT_INTERVAL_SECONDS = 15.0


class StreamIdleTimeout(TimeoutError):
    """A provider stream produced no chunk within the idle-timeout budget."""


async def _queue_stream(q, on_event=None, *, idle_timeout: float = STREAM_IDLE_TIMEOUT_SECONDS,
                        heartbeat_interval: float = STREAM_HEARTBEAT_INTERVAL_SECONDS):
    """Yield ``(msg_type, data)`` items from a sync queue fed by a worker thread.

    Stops cleanly on ``("done", None)``; re-raises ``("error", exc)`` payloads;
    raises :class:`StreamIdleTimeout` after ``idle_timeout`` seconds without
    any item (emitting ``heartbeat`` events meanwhile).
    """
    import queue as _queue

    while True:
        get_task = asyncio.ensure_future(asyncio.to_thread(q.get, True, idle_timeout))
        waited = 0.0
        while True:
            done, _pending = await asyncio.wait({get_task}, timeout=heartbeat_interval)
            if done:
                break
            waited += heartbeat_interval
            await _dispatch_event(on_event, "heartbeat", {"idle_seconds": waited})
            if waited >= idle_timeout:
                get_task.cancel()
                raise StreamIdleTimeout(
                    f"stream idle timeout: no chunk for {idle_timeout:.0f}s"
                )
        try:
            msg_type, data = get_task.result()
        except _queue.Empty:
            raise StreamIdleTimeout(
                f"stream idle timeout: no chunk for {idle_timeout:.0f}s"
            ) from None
        if msg_type == "error":
            raise data
        if msg_type == "done":
            return
        yield msg_type, data


async def _async_iter_stream(aiter, on_event=None, *, idle_timeout: float = STREAM_IDLE_TIMEOUT_SECONDS,
                             heartbeat_interval: float = STREAM_HEARTBEAT_INTERVAL_SECONDS):
    """Yield items from an async iterator with heartbeat/idle-timeout handling."""
    iterator = aiter.__aiter__()
    while True:
        next_task = asyncio.ensure_future(anext(iterator))
        waited = 0.0
        while True:
            done, _pending = await asyncio.wait({next_task}, timeout=heartbeat_interval)
            if done:
                break
            waited += heartbeat_interval
            await _dispatch_event(on_event, "heartbeat", {"idle_seconds": waited})
            if waited >= idle_timeout:
                next_task.cancel()
                try:
                    await next_task
                except BaseException:
                    logger.debug("Ignored exception in logicore/gateway/base.py:%d", 327, exc_info=True)
                raise StreamIdleTimeout(
                    f"stream idle timeout: no chunk for {idle_timeout:.0f}s"
                )
        try:
            item = next_task.result()
        except StopAsyncIteration:
            return
        yield item


def _normalize_usage_obj(final_usage) -> Optional[Dict[str, Any]]:
    """Normalize an SDK usage object (or dict) to the canonical usage dict."""
    if final_usage is None:
        return None
    if isinstance(final_usage, dict):
        raw = final_usage
        usage: Dict[str, Any] = {}
        for src, dst in (("prompt_tokens", "prompt_tokens"), ("input_tokens", "prompt_tokens"),
                         ("completion_tokens", "completion_tokens"), ("output_tokens", "completion_tokens"),
                         ("total_tokens", "total_tokens")):
            if raw.get(src) is not None and dst not in usage:
                usage[dst] = raw[src]
        details = raw.get("prompt_tokens_details") or raw.get("input_tokens_details") or {}
        if isinstance(details, dict) and details:
            usage["prompt_tokens_details"] = {
                k: details[k] for k in ("cached_tokens", "cache_write_tokens", "reasoning_tokens")
                if details.get(k) is not None
            }
        out_details = raw.get("completion_tokens_details") or raw.get("output_tokens_details") or {}
        if isinstance(out_details, dict) and out_details.get("reasoning_tokens") is not None:
            usage["output_tokens_details"] = {"reasoning_tokens": out_details["reasoning_tokens"]}
        return usage or None
    usage = {}
    for src, dst in (("prompt_tokens", "prompt_tokens"), ("input_tokens", "prompt_tokens"),
                     ("completion_tokens", "completion_tokens"), ("output_tokens", "completion_tokens"),
                     ("total_tokens", "total_tokens")):
        val = getattr(final_usage, src, None)
        if val is not None and dst not in usage:
            usage[dst] = val
    for attr in ("prompt_tokens_details", "input_tokens_details"):
        details = getattr(final_usage, attr, None)
        if details is not None:
            pd = {}
            for dattr in ("cached_tokens", "cache_write_tokens", "reasoning_tokens"):
                dval = getattr(details, dattr, None)
                if dval is not None:
                    pd[dattr] = dval
            if pd:
                usage["prompt_tokens_details"] = pd
            break
    for attr in ("completion_tokens_details", "output_tokens_details"):
        out_details = getattr(final_usage, attr, None)
        if out_details is not None:
            odr = getattr(out_details, "reasoning_tokens", None)
            if odr is not None:
                usage["output_tokens_details"] = {"reasoning_tokens": odr}
            break
    return usage or None


# ---------------------------------------------------------------------------
# Endpoint capability declaration + honest endpoint errors
#
# Generic OpenAI-compatible servers (llama.cpp, vLLM, LM Studio, NIM, …)
# reject OpenAI-specific request fields (`stream_options`, `tool_choice`,
# `max_completion_tokens`, …) with a 400 naming the offending field. The
# gateway therefore (a) only sends fields the provider declared support
# for, and (b) for undeclared endpoints, retries once without/renaming the
# rejected field instead of failing the turn. Tools/messages/model are
# never silently altered. All other endpoint HTTP failures surface as
# ProviderEndpointError carrying status + response-body snippet, so a
# rejection reads as "400: <server's own words>" rather than a generic
# empty-response error.
# ---------------------------------------------------------------------------


class ProviderEndpointError(RuntimeError):
    """An endpoint HTTP failure, with status and the server's own words."""

    def __init__(self, message: str, *, status_code: Optional[int] = None,
                 body_snippet: Optional[str] = None, endpoint: Optional[str] = None,
                 model: Optional[str] = None):
        self.status_code = status_code
        self.body_snippet = body_snippet
        self.endpoint = endpoint
        self.model = model
        bits = [message]
        if status_code is not None:
            bits.append(f"status={status_code}")
        if endpoint:
            bits.append(f"endpoint={endpoint}")
        if model:
            bits.append(f"model={model}")
        if body_snippet:
            bits.append(f"body: {body_snippet}")
        super().__init__("; ".join(bits))


def _endpoint_error_info(exc: BaseException) -> Tuple[Optional[int], str]:
    """Extract (status_code, body_text) from common SDK/HTTP exceptions."""
    status: Optional[int] = None
    body = ""
    for attr in ("status_code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            status = val
            break
    response = getattr(exc, "response", None)
    if status is None and response is not None:
        rstatus = getattr(response, "status_code", None)
        if isinstance(rstatus, int):
            status = rstatus
    raw_body = getattr(exc, "body", None)
    if isinstance(raw_body, dict):
        try:
            import json as _json

            body = _json.dumps(raw_body, default=str)
        except Exception:
            body = str(raw_body)
    elif raw_body:
        body = str(raw_body)
    if not body and response is not None:
        rtext = getattr(response, "text", None)
        if isinstance(rtext, str) and rtext:
            body = rtext
    if not body:
        body = str(exc)
    snippet = " ".join(body.split())[:500]
    return status, snippet


def _to_endpoint_error(exc: BaseException, provider=None, model: Optional[str] = None) -> ProviderEndpointError:
    if isinstance(exc, ProviderEndpointError):
        return exc
    status, snippet = _endpoint_error_info(exc)
    endpoint = getattr(provider, "endpoint", None)
    if not isinstance(endpoint, str):
        endpoint = None
    return ProviderEndpointError(
        f"endpoint request failed ({type(exc).__name__})",
        status_code=status,
        body_snippet=snippet or None,
        endpoint=endpoint,
        model=model or getattr(provider, "model_name", None),
    )


def _declared_bool(provider, name: str) -> Optional[bool]:
    val = getattr(provider, name, None)
    return val if isinstance(val, bool) else None


def _openai_compat_capabilities(provider) -> Dict[str, Any]:
    """Resolve which OpenAI-flavored request fields an endpoint declared.

    Explicit provider attributes (``supports_stream_options`` etc.) win.
    Otherwise only the first-party OpenAI/Groq endpoints are assumed to
    support the extra fields; every other endpoint (custom/compatible)
    gets the minimal field set. ``_is_ollama`` (legacy flag) forces
    ``stream_options`` off.
    """
    name = str(getattr(provider, "provider_name", "") or "").lower()
    endpoint = getattr(provider, "endpoint", None)
    if not isinstance(endpoint, str):
        endpoint = None
    official_openai = name == "openai" and (not endpoint or "api.openai.com" in endpoint.lower())
    official_groq = name == "groq" and (not endpoint or "api.groq.com" in endpoint.lower())

    stream_options = _declared_bool(provider, "supports_stream_options")
    if stream_options is None:
        stream_options = bool(
            (official_openai or official_groq)
            and getattr(provider, "_is_ollama", False) is not True
        )

    tool_choice = _declared_bool(provider, "supports_tool_choice")
    if tool_choice is None:
        tool_choice = bool(official_openai or official_groq or name == "azure")

    responses_api = _declared_bool(provider, "supports_responses_api")
    if responses_api is None:
        responses_api = official_groq

    max_tokens_param = getattr(provider, "max_tokens_param", None)
    if max_tokens_param not in ("max_tokens", "max_completion_tokens"):
        max_tokens_param = "max_tokens"

    return {
        "stream_options": stream_options,
        "tool_choice": tool_choice,
        "responses_api": responses_api,
        "max_tokens_param": max_tokens_param,
    }


def _create_with_param_retry(create_fn, kwargs: Dict[str, Any], *, provider=None,
                             model: Optional[str] = None, label: str = "endpoint"):
    """Call ``create_fn(**kwargs)``, stripping/renaming fields a 400 rejects.

    Only transport-ish optional fields are ever adjusted
    (``stream_options``, ``tool_choice``, ``max_tokens`` ⇄
    ``max_completion_tokens``, ``max_output_tokens``); tools, messages and
    model are never altered. Non-400 or unrecognized-parameter failures
    raise :class:`ProviderEndpointError` with status + body snippet.
    """
    attempt_kwargs = dict(kwargs)
    last_exc: Optional[BaseException] = None
    for _attempt in range(4):
        try:
            return create_fn(**attempt_kwargs)
        except Exception as exc:  # noqa: BLE001 - reclassified below
            last_exc = exc
            _status, snippet = _endpoint_error_info(exc)
            text = f"{exc} {snippet}".lower()
            # Only strip/rename request parameters on 400/422 validation errors
            # (or explicit unsupported-parameter text when status is unavailable),
            # never on 429/500/context-length errors that happen to mention words like "stop".
            _is_param_error = (
                _status in (400, 422)
                or (
                    _status is None
                    and any(
                        p in text
                        for p in ("unsupported parameter", "unknown parameter", "unrecognized request argument", "unexpected keyword", "invalid parameter")
                    )
                )
            )
            if not _is_param_error:
                raise _to_endpoint_error(exc, provider, model) from exc
            adjusted: Optional[str] = None
            if "stream_options" in attempt_kwargs and "stream_options" in text:
                attempt_kwargs.pop("stream_options")
                adjusted = "stream_options"
            elif "tool_choice" in attempt_kwargs and "tool_choice" in text:
                attempt_kwargs.pop("tool_choice")
                adjusted = "tool_choice"
            elif "max_completion_tokens" in attempt_kwargs and "max_completion_tokens" in text:
                attempt_kwargs["max_tokens"] = attempt_kwargs.pop("max_completion_tokens")
                adjusted = "max_completion_tokens->max_tokens"
            elif "max_tokens" in attempt_kwargs and "max_tokens" in text:
                attempt_kwargs["max_completion_tokens"] = attempt_kwargs.pop("max_tokens")
                adjusted = "max_tokens->max_completion_tokens"
            elif "max_output_tokens" in attempt_kwargs and "max_output_tokens" in text:
                attempt_kwargs.pop("max_output_tokens")
                adjusted = "max_output_tokens"
            elif "reasoning_effort" in attempt_kwargs and "reasoning_effort" in text:
                attempt_kwargs.pop("reasoning_effort")
                adjusted = "reasoning_effort"
            elif "temperature" in attempt_kwargs and "temperature" in text:
                attempt_kwargs.pop("temperature")
                adjusted = "temperature"
            elif "stop" in attempt_kwargs and "stop" in text:
                attempt_kwargs.pop("stop")
                adjusted = "stop"
            if adjusted is None:
                raise _to_endpoint_error(exc, provider, model) from exc
            logger.warning(
                "[%s] endpoint rejected %s (400); retrying adjusted (%s)",
                label, adjusted.split("->")[0], adjusted,
            )
    raise _to_endpoint_error(last_exc, provider, model)  # type: ignore[arg-type]


async def _dispatch_stream_text(on_token, text: str):
    """Emit streamed text progressively to ensure visible token-level updates."""
    if not text:
        return
    await _dispatch_token(on_token, text)


async def _dispatch_stream_reasoning(on_token, on_event, text: str):
    """Dual-dispatch reasoning/thinking tokens.

    Like tokens, reasoning is emitted through *both* channels so that
    gateway-level ``on_token`` callbacks receive thinking text
    when no ``on_event`` sink is available.  When ``on_event`` is set the
    structured ``reasoning`` event is the primary path; ``on_token`` serves as
    a fallback for consumers that only implement the raw-callback interface.
    """
    if not text:
        return
    await _dispatch_event(on_event, "reasoning", {"delta": text})
    if not on_event:
        await _dispatch_token(on_token, text)


# Keys that belong to non-OpenAI providers (Anthropic, Gemini, ...).
# OpenAI-compatible APIs (OpenAI, Groq, etc.) reject them with a 400.
_OPENAI_UNSUPPORTED_MESSAGE_KEYS = (
    "tool_call_ids",
    "gemini_content",
    "thought_signature",
    "reasoning",
    "reasoning_tokens",
    "server_capped",
    "_meta",
)


def _strip_provider_specific_fields(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Remove message keys that are unsupported by OpenAI-compatible APIs.

    The orchestrator emits provider-agnostic messages that may carry fields
    specific to Anthropic (``tool_call_ids``) or Gemini (``gemini_content``,
    ``thought_signature``). Forwarding those to OpenAI/Groq yields a 400 such as
    ``property 'tool_call_ids' is unsupported``. This returns a new list with
    those keys removed so OpenAI-style providers stay happy, while other
    providers keep using the keys untouched.
    """
    cleaned = []
    for msg in messages:
        if isinstance(msg, dict) and any(k in msg for k in _OPENAI_UNSUPPORTED_MESSAGE_KEYS):
            msg = {k: v for k, v in msg.items() if k not in _OPENAI_UNSUPPORTED_MESSAGE_KEYS}
        if isinstance(msg, dict) and msg.get("tool_calls"):
            tcs = []
            mutated = False
            for tc in msg["tool_calls"]:
                if isinstance(tc, dict) and "thought_signature" in tc:
                    tc = {k: v for k, v in tc.items() if k != "thought_signature"}
                    mutated = True
                tcs.append(tc)
            if mutated:
                msg = dict(msg)
                msg["tool_calls"] = tcs
        cleaned.append(msg)
    return cleaned


def _flush_deferred_tool_images(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Move image parts out of ``role='tool'`` messages into a following user message.

    Strict OpenAI-compatible APIs (OpenAI, Azure OpenAI, NVIDIA NIM, vLLM)
    reject ``image_url`` blocks inside ``role='tool'`` messages. Tool results
    stay text-only (preserving ``tool_call_id`` pairing), and their images are
    attached in call order to the next user message (or a synthetic user message
    inserted right after the tool-result group).
    """
    out: List[Dict[str, Any]] = []
    deferred: List[tuple] = []  # (call_id, img_name, part)

    def _build_deferred_parts() -> List[Dict[str, Any]]:
        total = len(deferred)
        header = "[Image(s) returned by the tool call(s) above, in call order]"
        parts: List[Dict[str, Any]] = [{"type": "text", "text": header}]
        for idx, (cid, name, part) in enumerate(deferred, 1):
            label = f"[Image {idx}/{total}"
            if cid:
                label += f" — call_id={cid}"
            if name:
                label += f" — {name}"
            label += "]"
            parts.append({"type": "text", "text": label})
            parts.append(part)
        deferred.clear()
        return parts

    def _flush(target_user_msg: Optional[Dict[str, Any]] = None) -> None:
        if not deferred:
            return
        parts = _build_deferred_parts()
        if target_user_msg is not None:
            existing = target_user_msg.get("content")
            if isinstance(existing, list):
                target_user_msg["content"] = parts + existing
            elif isinstance(existing, str) and existing.strip():
                target_user_msg["content"] = parts + [{"type": "text", "text": existing}]
            else:
                target_user_msg["content"] = parts
        else:
            out.append({"role": "user", "content": parts})

    for original in messages:
        if not isinstance(original, dict):
            _flush(None)
            out.append(original)
            continue
        msg = dict(original)
        role = str(msg.get("role") or "").lower()

        if role != "tool" and deferred:
            if role == "user":
                _flush(msg)
            else:
                _flush(None)

        if role == "tool" and isinstance(msg.get("content"), list):
            text_parts: List[str] = []
            cid = str(msg.get("tool_call_id") or "")
            for part in msg["content"]:
                if isinstance(part, dict) and (
                    part.get("type") in ("image_url", "image") or "image_url" in part
                ):
                    clean_part = {
                        k: v for k, v in part.items() if not str(k).startswith("_")
                    }
                    img_name = str(part.get("_image_name") or "").strip()
                    deferred.append((cid, img_name, clean_part))
                elif isinstance(part, dict) and isinstance(part.get("text"), str):
                    text_parts.append(part["text"])
                elif isinstance(part, str):
                    text_parts.append(part)
            msg["content"] = "\n".join(text_parts).strip() or "(image attached below)"

        out.append(msg)

    if deferred:
        _flush(None)
    return out


def _serialize_tool_call_arguments(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Ensure every assistant tool_call's ``function.arguments`` is a JSON string.

    The orchestrator may store already-parsed tool calls (``arguments`` as a
    dict/object) when echoing assistant turns back to the model. OpenAI-
    compatible APIs require ``arguments`` to be a JSON-encoded string, and
    reject objects with a 400 (``value must be a string``). This re-serializes
    any non-string arguments so the request is valid for OpenAI/Groq.
    """
    import json

    cleaned = []
    for msg in messages:
        if not isinstance(msg, dict):
            cleaned.append(msg)
            continue
        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            cleaned.append(msg)
            continue
        fixed_calls = []
        for tc in tool_calls:
            if not isinstance(tc, dict):
                fixed_calls.append(tc)
                continue
            tc = dict(tc)
            func = tc.get("function")
            if isinstance(func, dict):
                args = func.get("arguments")
                if args is not None and not isinstance(args, str):
                    try:
                        func = dict(func)
                        func["arguments"] = json.dumps(args)
                        tc["function"] = func
                    except (TypeError, ValueError):
                        logger.debug("Ignored exception in logicore/gateway/base.py:%d", 776, exc_info=True)
            fixed_calls.append(tc)
        new_msg = dict(msg)
        new_msg["tool_calls"] = fixed_calls
        cleaned.append(new_msg)
    return cleaned


def _convert_local_images_to_base64(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert local image file paths to base64 data URLs (OpenAI-compatible APIs)."""
    import os
    import base64
    import mimetypes

    converted = []
    for msg in messages:
        new_msg = msg.copy()
        content = msg.get("content")

        if isinstance(content, list):
            new_content = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    new_part = part.copy()
                    image_url_data = part.get("image_url")
                    url = image_url_data.get("url") if isinstance(image_url_data, dict) else image_url_data

                    if url and not str(url).startswith(("http://", "https://", "data:")):
                        local_path = str(url).replace("\\\\", "\\")
                        if os.path.isfile(local_path):
                            try:
                                with open(local_path, "rb") as f:
                                    data = f.read()
                                mime_type, _ = mimetypes.guess_type(local_path)
                                mime_type = mime_type or "image/png"
                                encoded = base64.b64encode(data).decode("utf-8")
                                new_part["image_url"] = {"url": f"data:{mime_type};base64,{encoded}"}
                            except Exception:
                                logger.debug("Ignored exception in logicore/gateway/base.py:%d", 814, exc_info=True)
                    new_content.append(new_part)
                elif isinstance(part, dict) and part.get("type") == "image":
                    data = part.get("data", "")
                    url = data if isinstance(data, str) and data.startswith("data:") else f"data:{part.get('mime_type', 'image/png')};base64,{data}"
                    new_content.append({"type": "image_url", "image_url": {"url": url}})
                else:
                    new_content.append(part)
            new_msg["content"] = new_content

        converted.append(new_msg)
    return converted


def _normalize_openai_tool_calls(raw_tool_calls) -> List[Dict[str, Any]]:
    """Convert SDK tool_calls objects *or* plain dicts to standard dicts.

    Several callers hand us raw JSON instead of SDK objects (the Azure
    Inference HTTP fallback, OpenAI-compatible proxies, mocks/tests). Those
    dict-shaped calls must not be silently dropped: a lost tool call makes the
    orchestrator see ``tool_calls == []`` and treat the response as the final
    answer, so the run stops right where the model tried to call a tool and
    control bounces back to the user for the next turn.
    """
    tool_calls = []
    if not raw_tool_calls:
        return tool_calls

    for tc in raw_tool_calls:
        if isinstance(tc, dict):
            func = tc.get("function")
            if isinstance(func, dict):
                name = func.get("name")
                arguments = func.get("arguments")
            else:
                # Flat shape: {"name": ..., "arguments"/"args": ...}
                name = tc.get("name")
                arguments = tc.get("arguments", tc.get("args"))
            if not name:
                continue
            if arguments is None:
                arguments = "{}"
            tool_calls.append({
                "id": tc.get("id") or f"call_{name}",
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            })
        elif hasattr(tc, "function"):
            tool_calls.append({
                "id": getattr(tc, "id", ""),
                "type": "function",
                "function": {
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                },
            })
    return tool_calls


def _accumulate_openai_stream_tool_calls(tool_call_chunks: dict) -> List[Dict[str, Any]]:
    """Reassemble streamed tool-call deltas into complete tool calls.
    
    Parses the accumulated JSON string arguments into proper objects.
    """
    import json
    result = []
    for idx in sorted(tool_call_chunks.keys()):
        tc = tool_call_chunks[idx]
        args_str = tc["args"]
        
        # Parse JSON string into object
        try:
            arguments = json.loads(args_str) if args_str else {}
        except json.JSONDecodeError:
            # If JSON parsing fails, keep as string (some providers may return non-JSON)
            arguments = args_str
        
        result.append({
            "id": tc["id"],
            "type": "function",
            "function": {"name": tc["name"], "arguments": arguments},
        })
    return result


# ---------------------------------------------------------------------------
# Text-embedded tool call recovery (provider-agnostic fallback)
# ---------------------------------------------------------------------------

_FENCED_BLOCK_RE = _re.compile(
    r"```[ \t]*([A-Za-z0-9_+\-]*)?[ \t]*(?:\r?\n)?(.*?)```", _re.DOTALL
)

# Argument-bearing keys, tried in order, for flat/dict tool-call shapes.
_ARGUMENT_KEYS = ("arguments", "args", "params", "parameters")
# Name-bearing keys, tried in order.
_NAME_KEYS = ("tool_name", "tool", "name")


def _coerce_tool_call(candidate: Any, available_tools: Optional[set] = None) -> Optional[Dict[str, Any]]:
    """Turn one parsed JSON candidate into a normalized tool call dict.

    Accepted shapes (what models actually emit when they write the call
    instead of — or in addition to — using the native tool-call channel):

    - ``{"type": "function", "function": {"name": ..., "arguments": {...}}}``
    - ``{"name": ..., "arguments": {...}}``
    - ``{"tool_name": ..., "params"/"arguments": {...}}``

    Returns ``None`` when the candidate is not a tool call, or when its name
    is not in ``available_tools`` (guard against executing JSON the model only
    *mentioned* in prose/examples).
    """
    import json as _json

    if not isinstance(candidate, dict):
        return None

    func = candidate.get("function")
    if isinstance(func, dict):
        name = func.get("name")
        arguments = func.get("arguments")
    else:
        name = None
        for key in _NAME_KEYS:
            value = candidate.get(key)
            if isinstance(value, str) and value.strip():
                name = value.strip()
                break
        arguments = None
        for key in _ARGUMENT_KEYS:
            if key in candidate:
                arguments = candidate.get(key)
                break

    if not name or not isinstance(name, str):
        return None
    # Guard: only execute calls to tools that are actually registered.
    if available_tools is not None and name not in available_tools:
        return None

    if arguments is None:
        arguments = {}
    elif isinstance(arguments, str):
        try:
            parsed = _json.loads(arguments) if arguments.strip() else {}
        except (ValueError, TypeError):
            parsed = arguments  # keep raw; tool executor reports a clear error
        arguments = parsed
    if not isinstance(arguments, dict):
        # e.g. a JSON array/scalar — wrap so the executor still gets an object.
        arguments = {"input": arguments}

    return {
        "id": f"call_text_{name}",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def extract_tool_calls_from_text(
    content: Optional[str],
    available_tools: Optional[List[str]] = None,
    max_calls: int = 4,
) -> List[Dict[str, Any]]:
    """Recover tool calls a model wrote into its answer text.

    Used as a fallback by the orchestrator when the provider reported **no**
    native tool calls: models that can't (or don't) emit the native channel —
    or providers that drop them — print the call as a fenced JSON block, and
    without this the orchestrator treats that text as the final response, the
    turn ends and the user is asked for input again ("stops right when it made
    the tool call").

    Conservative by design so a JSON snippet the model merely *mentions* is
    never executed: only fenced ``` blocks (or a message that is a single JSON
    object) are considered, the payload must be a dict, and the tool name must
    be in ``available_tools`` when that is provided.
    """
    if not content or not content.strip():
        return []

    allowed = set(available_tools) if available_tools is not None else None
    candidates: List[Any] = []

    for match in _FENCED_BLOCK_RE.finditer(content):
        block = match.group(2).strip()
        if not block:
            continue
        try:
            candidates.append(_json_loads_object(block))
        except (ValueError, TypeError):
            continue

    # Whole message is a bare JSON object (no fence).
    stripped = content.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            candidates.append(_json_loads_object(stripped))
        except (ValueError, TypeError):
            logger.debug("Ignored exception in logicore/gateway/base.py:%d", 1014, exc_info=True)

    # Later blocks are the model's most recent intent → try them first.
    recovered: List[Dict[str, Any]] = []
    seen_names = set()
    for candidate in reversed(candidates):
        if isinstance(candidate, list):
            # A block holding a list of calls: {"calls": [...]} style payloads
            # are rare; keep it simple and only accept dicts of a single call.
            continue
        call = _coerce_tool_call(candidate, allowed)
        if call and call["function"]["name"] not in seen_names:
            recovered.append(call)
            seen_names.add(call["function"]["name"])
            if len(recovered) >= max_calls:
                break

    recovered.reverse()
    return recovered


def _json_loads_object(text: str) -> Any:
    """``json.loads`` with a small tolerance for prose around the object.

    Models often wrap the call ("Here is the call:\n```json ... ```"), so if a
    strict parse fails we retry on the outermost ``{...}`` region.
    """
    import json
    try:
        obj = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise
        obj = json.loads(text[start:end + 1])
    if isinstance(obj, dict):
        return obj
    raise ValueError("not a JSON object")
