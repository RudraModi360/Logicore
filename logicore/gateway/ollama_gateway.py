"""
Ollama gateway for local models via the ollama SDK.
"""
import logging
logger = logging.getLogger(__name__)

from typing import List, Dict, Any, Optional
import asyncio
import logging
import threading

from .base import (
    ProviderGateway,
    NormalizedMessage,
    _gateway_debug,
    _dispatch_stream_text,
    _dispatch_stream_reasoning,
    _dispatch_event,
    STREAM_IDLE_TIMEOUT_SECONDS,
    STREAM_HEARTBEAT_INTERVAL_SECONDS,
    StreamIdleTimeout,
    ProviderEndpointError,
    _flush_deferred_tool_images,
    _to_endpoint_error,
)
from .errors import is_image_capability_error, is_safety_error


# Transient empty-response retries (local Ollama occasionally returns an
# empty message under concurrent load; re-issuing usually succeeds).
OLLAMA_EMPTY_RETRY_ATTEMPTS = 5
OLLAMA_EMPTY_RETRY_BACKOFF = 0.5


def _pick(obj, key):
    """Read a field from either a dict or an attribute-style object."""
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


def _ollama_usage(response) -> Optional[dict]:
    """Build a usage dict from Ollama final-chunk stats.

    Per https://github.com/ollama/ollama/blob/main/docs/api.md the final
    response carries ``prompt_eval_count`` (prompt tokens),
    ``prompt_eval_cached_count`` (prompt tokens served from KV cache) and
    ``eval_count`` (generated tokens). All three are provider-reported --
    no local estimation involved.
    """
    prompt_eval = _pick(response, "prompt_eval_count")
    eval_count = _pick(response, "eval_count")
    cached = _pick(response, "prompt_eval_cached_count")
    raw = _pick(response, "usage") or {}
    usage = None
    if isinstance(raw, dict) and raw:
        usage = {k: v for k, v in raw.items() if k in ("prompt_tokens", "completion_tokens", "total_tokens")}
    if prompt_eval is not None or eval_count is not None or cached is not None:
        if usage is None:
            usage = {}
        if "prompt_tokens" not in usage and prompt_eval is not None:
            usage["prompt_tokens"] = prompt_eval
        if "completion_tokens" not in usage and eval_count is not None:
            usage["completion_tokens"] = eval_count
        if cached:
            usage["prompt_tokens_details"] = {"cached_tokens": cached}
        if "prompt_tokens" in usage and "completion_tokens" in usage:
            usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    return usage


def _normalize_ollama_tool_calls(raw_calls) -> List[Dict[str, Any]]:
    """Convert Ollama SDK ToolCall objects or dicts to standard OpenAI-style dicts.

    Without this, downstream adapters that expect dicts (e.g. ContextManager /
    experiment_adapter) silently drop Ollama tool calls and break assistant ->
    tool pairing, causing vision/tool loops on local models.
    """
    import json as _json

    out: List[Dict[str, Any]] = []
    for idx, tc in enumerate(raw_calls or []):
        if isinstance(tc, dict):
            fn = tc.get("function") or {}
            name = fn.get("name") or tc.get("name") or ""
            args = fn.get("arguments", tc.get("arguments", {}))
            cid = tc.get("id") or f"call_{name or 'tool'}_{idx}"
        elif hasattr(tc, "function"):
            fn = getattr(tc, "function", None)
            name = getattr(fn, "name", "") if fn is not None else ""
            args = getattr(fn, "arguments", {}) if fn is not None else {}
            cid = getattr(tc, "id", None) or f"call_{name or 'tool'}_{idx}"
        else:
            continue
        if isinstance(args, str):
            try:
                args = _json.loads(args) if args.strip() else {}
            except (ValueError, TypeError):
                args = {"__invalid_json__": args[:300]}
        elif not isinstance(args, dict):
            try:
                args = dict(args)
            except Exception:
                args = {}
        out.append({
            "id": str(cid),
            "type": "function",
            "function": {"name": str(name), "arguments": _json.dumps(args)},
        })
    return out


class OllamaGateway(ProviderGateway):
    """Gateway for Ollama (local models via ollama SDK).
    
    Configuration options:
        think (bool): Enable thinking/reasoning in requests. Default: None (let model decide).
        treat_thinking_as_content (bool): If True, treat thinking tokens as normal content
            instead of reasoning events. Useful for models that don't properly separate
            thinking from content. Default: False.
    """

    def _prepare_messages(
        self,
        messages,
        include_assistant_tool_calls: bool = True,
        coerce_tool_messages_to_user: bool = False,
    ):
        """Convert OpenAI-style messages → Ollama format. Returns (filtered, has_images)."""
        from logicore.providers.utils import extract_content

        messages = _flush_deferred_tool_images(messages)
        _gateway_debug(
            self,
            (
                "prepare_messages input: "
                f"count={len(messages)}, "
                f"include_assistant_tool_calls={include_assistant_tool_calls}, "
                f"coerce_tool_messages_to_user={coerce_tool_messages_to_user}"
            ),
        )

        filtered = []
        has_images = False

        for msg in messages:
            role = msg.get("role")
            raw_content = msg.get("content", "")
            tool_calls = msg.get("tool_calls")

            if role == "tool" and coerce_tool_messages_to_user:
                tool_name = msg.get("name")
                tool_call_id = msg.get("tool_call_id", "")
                if not tool_name and isinstance(tool_call_id, str) and tool_call_id.startswith("call_"):
                    tool_name = tool_call_id[5:]
                role = "user"
                raw_content = f"Tool '{tool_name or 'unknown_tool'}' result: {raw_content}"

            text_content, images = extract_content(raw_content)
            ollama_msg = {"role": role, "content": text_content}

            if images:
                has_images = True
                import base64
                ollama_images = []
                for img in images:
                    if img.get("data"):
                        ollama_images.append(base64.b64encode(img["data"]).decode("utf-8"))
                if ollama_images:
                    ollama_msg["images"] = ollama_images

            if tool_calls:
                if role == "assistant" and not include_assistant_tool_calls:
                    tool_calls = None

                if isinstance(tool_calls, dict):
                    if "required" in tool_calls or "properties" in tool_calls:
                        tool_calls = None
                    else:
                        tool_calls = [tool_calls]

                if tool_calls:
                    clean_calls = []
                    for tc in tool_calls:
                        if isinstance(tc, dict):
                            if "required" in tc or "properties" in tc:
                                continue
                            clean_calls.append(tc)
                        elif hasattr(tc, "function"):
                            clean_calls.append({
                                "function": {
                                    "name": getattr(tc.function, "name", ""),
                                    "arguments": getattr(tc.function, "arguments", {}),
                                }
                            })
                    if clean_calls:
                        ollama_msg["tool_calls"] = clean_calls

            if role in ("assistant", "tool") and "name" in msg:
                ollama_msg["name"] = msg["name"]
            if role == "tool" and "tool_call_id" in msg:
                ollama_msg["tool_call_id"] = msg["tool_call_id"]

            if role and (text_content or images or tool_calls):
                filtered.append(ollama_msg)

        _gateway_debug(self, f"prepare_messages output: count={len(filtered)}, has_images={has_images}")
        return filtered, has_images

    def _simplify_tools(self, tools, has_images=False):
        """Simplify tool schemas for Ollama while preserving tools with images."""
        if not tools:
            return None
        from logicore.providers.utils import simplify_tool_schema
        return [simplify_tool_schema(t) for t in tools]

    def _resolve_think(self, reasoning_effort: Optional[str] = None) -> Optional[bool]:
        if reasoning_effort is not None:
            norm = str(reasoning_effort).strip().lower()
            if norm in ("off", "none", "disabled", "false"):
                return False
            if norm in ("low", "medium", "high", "deep", "minimal", "true"):
                return True
        return getattr(self, "think", None)

    async def chat(
        self, messages, tools=None, max_tokens=None,
        temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        filtered, has_images = await asyncio.to_thread(self._prepare_messages, messages)
        if not filtered:
            raise ValueError("No valid messages to send to Ollama")

        sdk_tools = self._simplify_tools(tools, has_images)

        _gateway_debug(self, f"chat request: messages={len(filtered)}, tools={len(sdk_tools) if sdk_tools else 0}")

        try:
            kwargs = dict(model=self.model_name, messages=filtered)
            if sdk_tools:
                kwargs["tools"] = sdk_tools
            options = {}
            if max_tokens:
                options["num_predict"] = max_tokens
            if temperature is not None:
                options["temperature"] = temperature
            if stop:
                options["stop"] = stop
            # Pass context window size to Ollama (default 4096 is too small for most agents)
            ctx = getattr(self.provider, "context_window", None)
            if ctx is None:
                try:
                    from logicore.runtime.context.token_estimator import get_model_context_window
                    ctx = get_model_context_window(self.model_name, self.provider)
                except Exception:
                    logger.debug("Ignored exception in logicore/gateway/ollama_gateway.py:%d", 254, exc_info=True)
            if ctx:
                options["num_ctx"] = int(ctx)
            if options:
                kwargs["options"] = options

            # Keep model resident for KV-cache reuse across turns (only when
            # the endpoint declared keep_alive support; old servers reject it)
            if getattr(self.provider, "supports_keep_alive", True) is not False:
                kwargs["keep_alive"] = getattr(self, "keep_alive", -1)

            # Enable/disable thinking explicitly based on reasoning_effort or gateway.think
            think = self._resolve_think(reasoning_effort)
            if think is not None:
                kwargs["think"] = think

            # Retry a few times: local Ollama occasionally returns an empty
            # message under concurrent load, which is transient (not a real
            # failure). Re-issuing the request usually succeeds.
            last_err: Optional[Exception] = None
            response: Any = None
            for _attempt in range(OLLAMA_EMPTY_RETRY_ATTEMPTS):
                try:
                    response = await asyncio.to_thread(self.provider.client.chat, **kwargs)
                    if response and "message" in response:
                        message = response["message"]
                        if message.get("content") or message.get("tool_calls") or message.get("thinking"):
                            break
                    last_err = ValueError(
                        "Ollama returned empty message with no content or tool calls"
                    )
                except Exception as _e:  # noqa: BLE001
                    last_err = _e
                # brief backoff before retrying an empty/transient response
                if _attempt < OLLAMA_EMPTY_RETRY_ATTEMPTS - 1:
                    await asyncio.sleep(OLLAMA_EMPTY_RETRY_BACKOFF)

            if not response or "message" not in response:
                raise last_err or ValueError("Ollama returned invalid response structure")

            message = response["message"]
            thinking = message.get("thinking", "") or ""
            content = message.get("content", "") or ""
            if not content and not message.get("tool_calls") and not thinking:
                raise ValueError("Ollama returned empty message with no content or tool calls")

            if thinking and not content:
                _gateway_debug(self, f"Model returned thinking only ({len(thinking)} chars), no content")

            tcs = _normalize_ollama_tool_calls(message.get("tool_calls") or [])
            if tcs:
                names = [tc.get("function", {}).get("name") for tc in tcs]
                _gateway_debug(
                    self,
                    f"Response: {len(content)} chars content, tool_calls={names}",
                )
            else:
                _gateway_debug(self, f"Response: {len(content)} chars content, no tool calls")

            usage = _ollama_usage(response)
            _gateway_debug(self, f"Ollama extracted usage: {usage}")

            return NormalizedMessage(
                role=message.get("role", "assistant"),
                content=content,
                tool_calls=tcs,
                usage=usage,
                finish_reason=_pick(response, "done_reason") or ("tool_calls" if tcs else "stop"),
                reasoning=thinking or None,
            )
        except Exception as e:
            error_msg = str(e).lower()
            if (
                "thought_signature" in error_msg
                or "function_response.name" in error_msg
                or "functioon_response.name" in error_msg
                or "name cannot be empty" in error_msg
            ):
                _gateway_debug(self, "gemini-style tool-history error detected, retrying with sanitized history")
                filtered_retry, _ = await asyncio.to_thread(
                    self._prepare_messages,
                    messages,
                    include_assistant_tool_calls=False,
                    coerce_tool_messages_to_user=True,
                )
                retry_kw = dict(model=self.model_name, messages=filtered_retry)
                if sdk_tools:
                    retry_kw["tools"] = sdk_tools
                response = await asyncio.to_thread(self.provider.client.chat, **retry_kw)
                if not response or "message" not in response:
                    raise ValueError("Ollama retry returned invalid response structure")
                message = response["message"]
                if not message.get("content") and not message.get("tool_calls"):
                    raise ValueError("Ollama retry returned empty message with no content or tool calls")

                usage = _ollama_usage(response)

                tcs_retry = _normalize_ollama_tool_calls(message.get("tool_calls") or [])
                return NormalizedMessage(
                    role=message.get("role", "assistant"),
                    content=message.get("content", ""),
                    tool_calls=tcs_retry,
                    usage=usage,
                    finish_reason=_pick(response, "done_reason") or ("tool_calls" if tcs_retry else "stop"),
                    reasoning=message.get("thinking") or None,
                )
            if "empty" in error_msg or "invalid" in error_msg:
                if "must be a string" not in error_msg:
                    raise ValueError(f"Ollama error: {e}. Try a different model or check Ollama is running.")
            if not is_safety_error(e) and is_image_capability_error(e):
                raise ValueError("Model does not support image/media input. Please remove media from your request.") from e
            if isinstance(e, ProviderEndpointError):
                raise
            raise _to_endpoint_error(e, self.provider, self.model_name) from e

    async def chat_stream(
        self, messages, tools=None, on_token=None, on_event=None, max_tokens=None,
        temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        filtered, has_images = await asyncio.to_thread(self._prepare_messages, messages)
        if not filtered:
            raise ValueError("No valid messages to send to Ollama")

        sdk_tools = self._simplify_tools(tools, has_images)
        # Queue carries dicts: {"kind": "token"|"event", ...} or None sentinel.
        item_queue = asyncio.Queue()
        result_holder = {"message": None, "error": None, "usage": None, "reasoning": ""}

        loop = asyncio.get_running_loop()
        stopped = threading.Event()

        def enqueue(item):
            if not stopped.is_set():
                try:
                    loop.call_soon_threadsafe(item_queue.put_nowait, item)
                except RuntimeError:
                    logger.debug("Ignored exception in logicore/gateway/ollama_gateway.py:%d", 390, exc_info=True)  # The consumer's loop has already closed.
        
        # Get configuration options
        treat_thinking_as_content = getattr(self, "treat_thinking_as_content", False)
        think = self._resolve_think(reasoning_effort)

        _gateway_debug(self, f"chat_stream request: messages={len(filtered)}, tools={len(sdk_tools) if sdk_tools else 0}, treat_thinking_as_content={treat_thinking_as_content}")

        def sync_stream(stream_messages):
            full_content = ""
            full_thinking = ""
            tool_calls_result = []
            stream_usage = None
            stream = None

            try:
                kwargs = dict(model=self.model_name, messages=stream_messages, stream=True)
                if sdk_tools:
                    kwargs["tools"] = sdk_tools
                options = {}
                if max_tokens:
                    options["num_predict"] = max_tokens
                if temperature is not None:
                    options["temperature"] = temperature
                if stop:
                    options["stop"] = stop
                ctx = getattr(self.provider, "context_window", None)
                if ctx is None:
                    try:
                        from logicore.runtime.context.token_estimator import get_model_context_window
                        ctx = get_model_context_window(self.model_name, self.provider)
                    except Exception:
                        logger.debug("Ignored exception in logicore/gateway/ollama_gateway.py:%d", 422, exc_info=True)
                if ctx:
                    options["num_ctx"] = int(ctx)
                if options:
                    kwargs["options"] = options
                
                # Keep model resident for KV-cache reuse across turns
                if getattr(self.provider, "supports_keep_alive", True) is not False:
                    kwargs["keep_alive"] = getattr(self, "keep_alive", -1)

                # Enable thinking if configured
                if think is not None:
                    kwargs["think"] = think
                    
                stream = self.provider.client.chat(**kwargs)

                for chunk in stream:
                    if stopped.is_set():
                        break
                    msg = None
                    if isinstance(chunk, dict) and "message" in chunk:
                        msg = chunk["message"]
                    elif hasattr(chunk, "message"):
                        msg = chunk.message

                    # Capture usage from stream chunks (Ollama provides this)
                    if isinstance(chunk, dict):
                        pe = chunk.get("prompt_eval_count")
                        ec = chunk.get("eval_count")
                        cc = chunk.get("prompt_eval_cached_count")
                    else:
                        pe = getattr(chunk, "prompt_eval_count", None)
                        ec = getattr(chunk, "eval_count", None)
                        cc = getattr(chunk, "prompt_eval_cached_count", None)
                    if pe is not None or ec is not None or cc:
                        stream_usage = {}
                        if pe is not None:
                            stream_usage["prompt_tokens"] = pe
                        if ec is not None:
                            stream_usage["completion_tokens"] = ec
                        if cc:
                            stream_usage["prompt_tokens_details"] = {"cached_tokens": cc}
                        if "prompt_tokens" in stream_usage and "completion_tokens" in stream_usage:
                            stream_usage["total_tokens"] = stream_usage["prompt_tokens"] + stream_usage["completion_tokens"]

                    _dr = chunk.get("done_reason") if isinstance(chunk, dict) else getattr(chunk, "done_reason", None)
                    if _dr:
                        result_holder["finish_reason"] = str(_dr)

                    if msg is not None:
                        token = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
                        if token:
                            full_content += token
                            enqueue({"kind": "token", "text": token})

                        # Reasoning / extended-thinking tokens.
                        # If treat_thinking_as_content is True, treat thinking tokens as normal content.
                        think_token = msg.get("thinking") if isinstance(msg, dict) else getattr(msg, "thinking", None)
                        if think_token:
                            if treat_thinking_as_content:
                                # Treat thinking as normal content (useful for models that don't separate thinking)
                                full_content += think_token
                                enqueue({"kind": "token", "text": think_token})
                            else:
                                # Emit as reasoning event (default behavior)
                                full_thinking += think_token
                                enqueue({"kind": "event", "event": {"type": "reasoning", "data": {"delta": think_token}}})

                        tc = msg.get("tool_calls") if isinstance(msg, dict) else getattr(msg, "tool_calls", None)
                        if tc:
                            if isinstance(tc, list):
                                tool_calls_result.extend(tc)
                            else:
                                tool_calls_result.append(tc)

                final = {"role": "assistant", "content": full_content}
                if tool_calls_result:
                    final["tool_calls"] = tool_calls_result
                result_holder["message"] = final
                result_holder["usage"] = stream_usage
                result_holder["reasoning"] = full_thinking
            except Exception as e:
                result_holder["error"] = e
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        logger.debug("Ignored exception in logicore/gateway/ollama_gateway.py:%d", 511, exc_info=True)
                enqueue(None)

        import concurrent.futures
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(sync_stream, filtered)

        # Wait on the asyncio queue without an unbounded block: emit
        # heartbeats while the local server is quiet and fail with
        # StreamIdleTimeout instead of hanging forever on a stalled stream.
        _get_task = None
        try:
            _get_task = asyncio.create_task(item_queue.get())
            _idle_waited = 0.0
            while True:
                _done, _pending = await asyncio.wait({_get_task}, timeout=STREAM_HEARTBEAT_INTERVAL_SECONDS)
                if not _done:
                    _idle_waited += STREAM_HEARTBEAT_INTERVAL_SECONDS
                    await _dispatch_event(on_event, "heartbeat", {"idle_seconds": _idle_waited})
                    if _idle_waited >= STREAM_IDLE_TIMEOUT_SECONDS:
                        raise StreamIdleTimeout(
                            f"Ollama stream idle timeout: no chunk for {STREAM_IDLE_TIMEOUT_SECONDS:.0f}s"
                        )
                    continue
                item = _get_task.result()
                if item is None:
                    break
                _get_task = asyncio.create_task(item_queue.get())
                _idle_waited = 0.0
                if item["kind"] == "token":
                    await _dispatch_stream_text(on_token, item["text"])
                    await _dispatch_event(on_event, "token", {"delta": item["text"]})
                elif item["kind"] == "event":
                    ev_type = item["event"]["type"]
                    ev_data = item["event"].get("data", {})
                    if ev_type == "reasoning":
                        await _dispatch_stream_reasoning(on_token, on_event, ev_data.get("delta", ""))
                    else:
                        await _dispatch_event(on_event, ev_type, ev_data)
            await asyncio.wrap_future(future)
        finally:
            stopped.set()
            if _get_task is not None and not _get_task.done():
                _get_task.cancel()
            executor.shutdown(wait=False, cancel_futures=True)

        if result_holder["error"]:
            error_msg = str(result_holder["error"]).lower()
            if (
                "thought_signature" in error_msg
                or "function_response.name" in error_msg
                or "functioon_response.name" in error_msg
                or "name cannot be empty" in error_msg
            ):
                _gateway_debug(self, "gemini-style tool-history error detected in stream, retrying through sanitized non-stream path")
                filtered_retry, _ = await asyncio.to_thread(
                    self._prepare_messages,
                    messages,
                    include_assistant_tool_calls=False,
                    coerce_tool_messages_to_user=True,
                )
                sdk_tools_retry = self._simplify_tools(tools, has_images)
                response = await asyncio.to_thread(
                    self.provider.client.chat,
                    model=self.model_name, messages=filtered_retry, tools=sdk_tools_retry,
                )
                if not response or "message" not in response:
                    raise ValueError("Ollama sanitized retry returned invalid response structure")
                message = response["message"]
                if not message.get("content") and not message.get("tool_calls"):
                    raise ValueError("Ollama sanitized retry returned empty message with no content or tool calls")
                retry_usage = _ollama_usage(response)
                tcs_retry = _normalize_ollama_tool_calls(message.get("tool_calls") or [])
                return NormalizedMessage(
                    role=message.get("role", "assistant"),
                    content=message.get("content", ""),
                    tool_calls=tcs_retry,
                    usage=retry_usage,
                    finish_reason=_pick(response, "done_reason") or ("tool_calls" if tcs_retry else "stop"),
                    reasoning=message.get("thinking") or None,
                )
            if ("support" in error_msg and "image" in error_msg) or "must be a string" in error_msg:
                raise ValueError("Model does not support image/media input. Please remove media from your request.") from result_holder["error"]
            if result_holder["error"]:
                _err = result_holder["error"]
                if isinstance(_err, ProviderEndpointError):
                    raise _err
                raise _to_endpoint_error(_err, self.provider, self.model_name) from _err

        msg = result_holder["message"]
        _tool_calls = _normalize_ollama_tool_calls(msg.get("tool_calls", []))
        return NormalizedMessage(
            role=msg.get("role", "assistant"),
            content=msg.get("content", ""),
            tool_calls=_tool_calls,
            usage=result_holder.get("usage"),
            finish_reason=result_holder.get("finish_reason") or ("tool_calls" if _tool_calls else "stop"),
            reasoning=result_holder.get("reasoning") or None,
        )
