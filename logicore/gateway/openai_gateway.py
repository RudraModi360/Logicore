"""
OpenAI-compatible gateway for providers like OpenAI and Groq.
"""

from typing import List, Dict, Any, Optional
import json
import asyncio
import queue
import threading

from .base import (
    ProviderGateway,
    NormalizedMessage,
    _gateway_debug,
    _dispatch_stream_text,
    _dispatch_stream_reasoning,
    _dispatch_event,
    _convert_local_images_to_base64,
    _normalize_openai_tool_calls,
    _accumulate_openai_stream_tool_calls,
    _strip_provider_specific_fields,
    _serialize_tool_call_arguments,
    _flush_deferred_tool_images,
    _queue_stream,
    _normalize_usage_obj,
    ProviderEndpointError,
    _openai_compat_capabilities,
    _create_with_param_retry,
    _to_endpoint_error,
)
from .errors import is_image_capability_error, is_safety_error


def _use_responses_api(provider) -> bool:
    """Use the Responses API only when the provider declared support for it.

    Groq's official endpoint declares it (cache info is Responses-only);
    custom Groq-compatible endpoints default to Chat Completions instead
    of failing on a route they don't implement.
    """
    return bool(_openai_compat_capabilities(provider)["responses_api"])


def _convert_messages_to_responses_input(messages: list) -> list:
    """Convert Chat Completions messages to Responses API input format."""
    input_items = []
    deferred_images = []

    def _flush_images():
        if not deferred_images:
            return
        total = len(deferred_images)
        content_items = [{
            "type": "input_text",
            "text": "[Image(s) returned by the tool call(s) above, in call order]",
        }]
        for idx, (cid, img_name, img_item) in enumerate(deferred_images, 1):
            label = f"[Image {idx}/{total}"
            if cid:
                label += f" — call_id={cid}"
            if img_name:
                label += f" — {img_name}"
            label += "]"
            content_items.append({"type": "input_text", "text": label})
            content_items.append(img_item)
        input_items.append({"role": "user", "content": content_items})
        deferred_images.clear()

    def _to_responses_content(content_val, text_type: str):
        """Return plain string for text-only messages; part list only when images exist."""
        if isinstance(content_val, str):
            return content_val
        if isinstance(content_val, list):
            parts = []
            has_image = False
            for part in content_val:
                if not isinstance(part, dict):
                    if isinstance(part, str):
                        parts.append({"type": text_type, "text": part})
                    continue
                if isinstance(part.get("text"), str):
                    parts.append({"type": text_type, "text": part["text"]})
                elif part.get("type") == "image_url" or "image_url" in part:
                    img_obj = part.get("image_url")
                    url = img_obj.get("url") if isinstance(img_obj, dict) else img_obj
                    if url:
                        has_image = True
                        img_item = {"type": "input_image", "image_url": url}
                        detail = str(
                            part.get("_image_detail")
                            or (img_obj.get("detail") if isinstance(img_obj, dict) else "")
                            or ""
                        ).strip().lower()
                        if detail in ("low", "high", "auto"):
                            img_item["detail"] = detail
                        parts.append(img_item)
            if not has_image:
                return "\n".join(p["text"] for p in parts if p.get("text"))
            return parts
        return str(content_val) if content_val else ""

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content", "")
        if role != "tool":
            _flush_images()

        if role == "system":
            input_items.append({"role": "developer", "content": content if isinstance(content, str) else str(content)})
        elif role == "user":
            input_items.append({"role": "user", "content": _to_responses_content(content, "input_text")})
        elif role == "assistant":
            converted = _to_responses_content(content, "output_text")
            if converted:
                input_items.append({"role": "assistant", "content": converted})
            for tc in (msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                args = fn.get("arguments", "{}")
                if not isinstance(args, str):
                    try:
                        args = json.dumps(args)
                    except (TypeError, ValueError):
                        args = str(args)
                input_items.append({
                    "type": "function_call",
                    "call_id": tc.get("id") or f"call_{fn.get('name', 'tool')}",
                    "name": fn.get("name", ""),
                    "arguments": args,
                })
        elif role == "tool":
            call_id = msg.get("tool_call_id") or f"call_{msg.get('name', 'tool')}"
            if isinstance(content, list):
                text_chunks = []
                for part in content:
                    if isinstance(part, dict) and (part.get("type") == "image_url" or "image_url" in part):
                        img_obj = part.get("image_url")
                        url = img_obj.get("url") if isinstance(img_obj, dict) else img_obj
                        if url:
                            img_item = {"type": "input_image", "image_url": url}
                            detail = str(
                                part.get("_image_detail")
                                or (img_obj.get("detail") if isinstance(img_obj, dict) else "")
                                or ""
                            ).strip().lower()
                            if detail in ("low", "high", "auto"):
                                img_item["detail"] = detail
                            deferred_images.append((call_id, str(part.get("_image_name") or "").strip(), img_item))
                    elif isinstance(part, dict) and isinstance(part.get("text"), str):
                        text_chunks.append(part["text"])
                    elif isinstance(part, str):
                        text_chunks.append(part)
                output_text = "\n".join(text_chunks).strip() or "(image attached below)"
            else:
                output_text = str(content or "")
            input_items.append({
                "type": "function_call_output",
                "call_id": call_id,
                "output": output_text,
            })

    _flush_images()
    return input_items


def _extract_responses_instructions_and_input(messages: list) -> tuple[Optional[str], list]:
    """Split ``role='system'`` into top-level ``instructions`` and typed ``input`` items.

    Azure AI Foundry Responses API (e.g. DeepSeek) rejects ``role='developer'``/``'system'``
    items inside ``input`` with HTTP 400 (``Invalid value: ''``), and Groq's Qwen chat
    templates reject ``role='developer'`` with ``Unexpected message role``. Passing system
    prompts via top-level ``instructions`` and explicit ``type='message'`` items is
    accepted cleanly by OpenAI, Azure, and Groq Responses APIs alike.
    """
    system_parts: List[str] = []
    conv_messages: List[Dict[str, Any]] = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "system":
            c = msg.get("content", "")
            text = c if isinstance(c, str) else "\n".join(
                p.get("text", "") for p in c if isinstance(p, dict) and isinstance(p.get("text"), str)
            ) if isinstance(c, list) else str(c)
            if text.strip():
                system_parts.append(text.strip())
        else:
            conv_messages.append(msg)

    raw_items = _convert_messages_to_responses_input(conv_messages)
    typed_items: List[Dict[str, Any]] = []
    for item in raw_items:
        if isinstance(item, dict) and "type" not in item and item.get("role") in ("user", "assistant"):
            typed_items.append({"type": "message", **item})
        else:
            typed_items.append(item)

    instructions = "\n\n".join(system_parts) if system_parts else None
    return instructions, typed_items


def _convert_tools_to_responses_format(tools: list) -> list:
    """Convert Chat Completions tools to Responses API format.

    Chat Completions: {"type": "function", "function": {"name": ..., "description": ..., "parameters": ...}}
    Responses API:    {"type": "function", "name": ..., "description": ..., "parameters": ...}
    """
    if not tools:
        return []
    responses_tools = []
    for tool in tools:
        if tool.get("type") == "function":
            func = tool.get("function", {})
            responses_tools.append({
                "type": "function",
                "name": func.get("name", ""),
                "description": func.get("description", ""),
                "parameters": func.get("parameters", {}),
            })
        else:
            responses_tools.append(tool)
    return responses_tools


def _parse_responses_output(output: list) -> tuple:
    """Parse Responses API output into (content, tool_calls, reasoning_text).

    Handles both Pydantic model objects (from SDK) and dicts (from mock/test).
    Returns:
        (content, tool_calls, reasoning_text)
    """
    content = ""
    reasoning_text = ""
    tool_calls = []

    def _get(obj, key, default=None):
        if obj is None:
            return default
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    for item in output:
        item_type = _get(item, "type", "")

        if item_type == "reasoning":
            reasoning_content = _get(item, "content", None)
            if reasoning_content:
                for part in reasoning_content:
                    text = _get(part, "text", None)
                    if text:
                        reasoning_text += text

        elif item_type == "message":
            msg_content = _get(item, "content", None)
            if msg_content:
                for part in msg_content:
                    text = _get(part, "text", None)
                    if text:
                        content += text

        elif item_type == "function_call":
            name = _get(item, "name", "")
            arguments = _get(item, "arguments", "")
            call_id = _get(item, "call_id", "")
            tool_calls.append({
                "id": call_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": arguments,
                },
            })

    return content, tool_calls, reasoning_text


def _extract_responses_usage(response) -> dict:
    """Extract usage dict from Responses API response."""
    usage_obj = getattr(response, "usage", None)
    if not usage_obj:
        return None

    usage = {}
    for attr in ("input_tokens", "output_tokens", "total_tokens"):
        val = getattr(usage_obj, attr, None)
        if val is not None:
            usage[attr] = val

    # Map to Chat Completions naming for canonical normalizer
    if "input_tokens" in usage:
        usage["prompt_tokens"] = usage.pop("input_tokens")
    if "output_tokens" in usage:
        usage["completion_tokens"] = usage.pop("output_tokens")

    details = getattr(usage_obj, "input_tokens_details", None)
    if details:
        pd = {}
        cached = getattr(details, "cached_tokens", None)
        if cached is not None:
            pd["cached_tokens"] = cached
        if pd:
            usage["prompt_tokens_details"] = pd

    out_details = getattr(usage_obj, "output_tokens_details", None)
    if out_details:
        od = {}
        odr = getattr(out_details, "reasoning_tokens", None)
        if odr is not None:
            od["reasoning_tokens"] = odr
        if od:
            usage["output_tokens_details"] = od

    return usage if usage else None


class OpenAIGateway(ProviderGateway):
    """Gateway for OpenAI-compatible APIs (OpenAI, Groq)."""

    async def chat(
        self,
        messages,
        tools=None,
        max_tokens=None,
        temperature=None,
        reasoning_effort=None,
        stop=None,
    ) -> NormalizedMessage:
        messages = _convert_local_images_to_base64(messages)
        messages = _strip_provider_specific_fields(messages)
        messages = _serialize_tool_call_arguments(messages)

        if _use_responses_api(self.provider):
            return await self._chat_responses(
                messages, tools, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )

        messages = _flush_deferred_tool_images(messages)
        return await self._chat_completions(
            messages, tools, max_tokens,
            temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
        )

    async def _chat_completions(
        self, messages, tools, max_tokens,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        caps = _openai_compat_capabilities(self.provider)
        kwargs = {"model": self.model_name, "messages": messages}
        if tools:
            kwargs["tools"] = tools
            if caps["tool_choice"]:
                kwargs["tool_choice"] = "auto"
        if max_tokens:
            kwargs[caps["max_tokens_param"]] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature
        if reasoning_effort is not None and str(reasoning_effort).lower() not in ("", "default"):
            kwargs["reasoning_effort"] = reasoning_effort
        if stop:
            kwargs["stop"] = stop

        _gateway_debug(self, f"chat request: messages={len(messages)}, tools={len(tools) if tools else 0}")

        try:
            response = await asyncio.to_thread(
                _create_with_param_retry,
                self.provider.client.chat.completions.create, kwargs,
                provider=self.provider, model=self.model_name, label="openai-compat chat",
            )
            msg = response.choices[0].message
            normalized_tool_calls = _normalize_openai_tool_calls(getattr(msg, "tool_calls", None))
            content = getattr(msg, "content", "") or ""
            reasoning = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or None
            if not content and not normalized_tool_calls and not reasoning:
                raise ValueError("OpenAI-compatible model returned empty response with no content or tool calls")

            usage = _normalize_usage_obj(getattr(response, "usage", None))

            _gateway_debug(self, f"chat response: content_len={len(content)}, tool_calls={len(normalized_tool_calls)}")
            if usage:
                _gateway_debug(self, f"chat usage: {usage}")
            return NormalizedMessage(
                role=getattr(msg, "role", "assistant"),
                content=content,
                tool_calls=normalized_tool_calls,
                usage=usage,
                finish_reason=getattr(response.choices[0], "finish_reason", None)
                or ("tool_calls" if normalized_tool_calls else "stop"),
                reasoning=reasoning,
            )
        except ProviderEndpointError:
            raise
        except Exception as e:
            error_msg = str(e).lower()

            if "output text or tool calls" in error_msg:
                raise ValueError(f"Model returned empty response. Original: {e}")
            if not is_safety_error(e) and is_image_capability_error(e):
                raise ValueError("Model does not support image/media input. Please remove media from your request.") from e
            # Honest endpoint errors: status + server body snippet, endpoint, model.
            raise _to_endpoint_error(e, self.provider, self.model_name) from e

    async def _chat_responses(
        self, messages, tools, max_tokens,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        """Non-streaming call via Responses API (OpenAI / Groq / Azure AI Foundry)."""
        instructions, input_items = _extract_responses_instructions_and_input(messages)
        kwargs = {"model": self.model_name, "input": input_items}
        if instructions:
            kwargs["instructions"] = instructions
        if tools:
            kwargs["tools"] = _convert_tools_to_responses_format(tools)
        if max_tokens:
            kwargs["max_output_tokens"] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature
        if reasoning_effort is not None and str(reasoning_effort).lower() not in ("", "default"):
            effort = str(reasoning_effort).lower()
            if effort == "minimal" and "deepseek" in str(self.model_name or "").lower():
                effort = "low"
            kwargs["reasoning"] = {"effort": effort}

        _gateway_debug(self, f"responses request: input={len(input_items)}, tools={len(tools) if tools else 0}")

        _resp_client = getattr(self.provider, "_responses_client", None) or self.provider.client
        try:
            response = await asyncio.to_thread(
                _create_with_param_retry,
                _resp_client.responses.create, kwargs,
                provider=self.provider, model=self.model_name, label="responses chat",
            )
            output = getattr(response, "output", []) or []
            content, tool_calls, reasoning_text = _parse_responses_output(output)
            incomplete = getattr(response, "incomplete_details", None)
            inc_reason = (
                incomplete.get("reason") if isinstance(incomplete, dict)
                else getattr(incomplete, "reason", None)
            ) if incomplete else None

            _gateway_debug(self, f"responses raw: output_items={len(output)}, content='{content[:50]}', tool_calls={len(tool_calls)}, reasoning={len(reasoning_text)}")

            if not content and not tool_calls and not reasoning_text:
                raise ValueError("Groq Responses API returned empty response with no content or tool calls")

            usage = _extract_responses_usage(response)

            _gateway_debug(self, f"responses response: content_len={len(content)}, tool_calls={len(tool_calls)}")
            if usage:
                _gateway_debug(self, f"responses usage: {usage}")
            return NormalizedMessage(
                role="assistant",
                content=content,
                tool_calls=tool_calls,
                usage=usage,
                finish_reason=inc_reason or ("tool_calls" if tool_calls else "stop"),
                reasoning=reasoning_text or None,
            )
        except ProviderEndpointError:
            raise
        except Exception as e:
            error_msg = str(e).lower()
            if "output text or tool calls" in error_msg:
                raise ValueError(f"Model returned empty response. Original: {e}")
            raise _to_endpoint_error(e, self.provider, self.model_name) from e

    async def chat_stream(
        self,
        messages,
        tools=None,
        on_token=None,
        on_event=None,
        max_tokens=None,
        temperature=None,
        reasoning_effort=None,
        stop=None,
    ) -> NormalizedMessage:
        messages = _convert_local_images_to_base64(messages)
        messages = _strip_provider_specific_fields(messages)
        messages = _serialize_tool_call_arguments(messages)

        if _use_responses_api(self.provider):
            return await self._chat_stream_responses(
                messages, tools, on_token, on_event, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )

        messages = _flush_deferred_tool_images(messages)
        return await self._chat_stream_completions(
            messages, tools, on_token, on_event, max_tokens,
            temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
        )

    async def _chat_stream_completions(
        self, messages, tools, on_token, on_event, max_tokens,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        caps = _openai_compat_capabilities(self.provider)
        kwargs = {"model": self.model_name, "messages": messages, "stream": True}
        if caps["stream_options"]:
            kwargs["stream_options"] = {"include_usage": True}
        if tools:
            kwargs["tools"] = tools
            if caps["tool_choice"]:
                kwargs["tool_choice"] = "auto"
        if max_tokens:
            kwargs[caps["max_tokens_param"]] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature
        if reasoning_effort is not None and str(reasoning_effort).lower() not in ("", "default"):
            kwargs["reasoning_effort"] = reasoning_effort
        if stop:
            kwargs["stop"] = stop

        _gateway_debug(self, f"chat_stream request: messages={len(messages)}, tools={len(tools) if tools else 0}")

        q = queue.Queue()

        def worker():
            try:
                stream = _create_with_param_retry(
                    self.provider.client.chat.completions.create, kwargs,
                    provider=self.provider, model=self.model_name, label="openai-compat stream",
                )
                for chunk in stream:
                    q.put(("chunk", chunk))
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        q.put(("usage", chunk_usage))
                q.put(("done", None))
            except ProviderEndpointError as e:
                _gateway_debug(self, f"Stream error: {e}")
                q.put(("error", e))
            except Exception as e:
                _gateway_debug(self, f"Stream error: {e}")
                q.put(("error", _to_endpoint_error(e, self.provider, self.model_name)))

        threading.Thread(target=worker, daemon=True).start()

        accumulated_content = ""
        accumulated_reasoning = ""
        tool_call_chunks = {}
        finish_reason = None
        final_usage = None

        async for msg_type, data in _queue_stream(q, on_event):
                if msg_type == "usage":
                    final_usage = data
                    continue

                chunk = data
                if not chunk or not chunk.choices:
                    continue
                if chunk.choices[0].finish_reason:
                    finish_reason = chunk.choices[0].finish_reason
                delta = chunk.choices[0].delta

                if hasattr(delta, "reasoning_content") and delta.reasoning_content:
                    accumulated_reasoning += delta.reasoning_content
                    await _dispatch_stream_reasoning(on_token, on_event, delta.reasoning_content)

                if hasattr(delta, "content") and delta.content:
                    accumulated_content += delta.content
                    await _dispatch_stream_text(on_token, delta.content)
                    await _dispatch_event(on_event, "token", {"delta": delta.content})

                if hasattr(delta, "tool_calls") and delta.tool_calls:
                    for tc in delta.tool_calls:
                        idx = tc.index
                        if idx not in tool_call_chunks:
                            tool_call_chunks[idx] = {"id": "", "name": "", "args": ""}
                        if tc.id and not tool_call_chunks[idx]["id"]:
                            tool_call_chunks[idx]["id"] = tc.id
                        if tc.function:
                            if tc.function.name:
                                if not tool_call_chunks[idx]["name"]:
                                    await _dispatch_event(
                                        on_event, "tool_call_chunk",
                                        {"call_id": tc.id, "name": tc.function.name, "args_delta": ""},
                                    )
                                tool_call_chunks[idx]["name"] += tc.function.name
                            if tc.function.arguments:
                                tool_call_chunks[idx]["args"] += tc.function.arguments
                                await _dispatch_event(
                                    on_event, "tool_call_chunk",
                                    {"call_id": tc.id, "name": tool_call_chunks[idx]["name"], "args_delta": tc.function.arguments},
                                )

        tool_calls = _accumulate_openai_stream_tool_calls(tool_call_chunks)
        if not accumulated_content and not tool_calls and not accumulated_reasoning:
            raise ValueError("OpenAI-compatible model stream ended with no content or tool calls")

        usage = _normalize_usage_obj(final_usage)
        if usage:
            _gateway_debug(self, f"chat_stream usage: {usage}")

        _gateway_debug(self, f"chat_stream response: content_len={len(accumulated_content)}, tool_calls={len(tool_calls)}")
        return NormalizedMessage(
            role="assistant",
            content=accumulated_content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason or ("tool_calls" if tool_calls else "stop"),
            reasoning=accumulated_reasoning or None,
        )

    async def _chat_stream_responses(
        self, messages, tools, on_token, on_event, max_tokens,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        """Streaming call via Groq Responses API (returns cache info in response.completed event)."""
        import queue
        import threading

        instructions, input_items = _extract_responses_instructions_and_input(messages)
        kwargs = {"model": self.model_name, "input": input_items, "stream": True}
        if instructions:
            kwargs["instructions"] = instructions
        if tools:
            kwargs["tools"] = _convert_tools_to_responses_format(tools)
        if max_tokens:
            kwargs["max_output_tokens"] = max_tokens
        if temperature is not None:
            kwargs["temperature"] = temperature
        if reasoning_effort is not None and str(reasoning_effort).lower() not in ("", "default"):
            effort = str(reasoning_effort).lower()
            if effort == "minimal" and "deepseek" in str(self.model_name or "").lower():
                effort = "low"
            kwargs["reasoning"] = {"effort": effort}

        _gateway_debug(self, f"responses_stream request: input={len(input_items)}, tools={len(tools) if tools else 0}")

        q = queue.Queue()

        _resp_client = getattr(self.provider, "_responses_client", None) or self.provider.client

        def worker():
            try:
                stream = _create_with_param_retry(
                    _resp_client.responses.create, kwargs,
                    provider=self.provider, model=self.model_name, label="responses stream",
                )
                for event in stream:
                    q.put(("event", event))
                q.put(("done", None))
            except ProviderEndpointError as e:
                _gateway_debug(self, f"Responses stream error: {e}")
                q.put(("error", e))
            except Exception as e:
                _gateway_debug(self, f"Responses stream error: {type(e).__name__}: {e}")
                q.put(("error", _to_endpoint_error(e, self.provider, self.model_name)))

        threading.Thread(target=worker, daemon=True).start()

        accumulated_content = ""
        accumulated_reasoning = ""
        # Track tool call items by their ID
        tool_call_items = {}  # call_id -> {"id": str, "name": str, "args": str}
        final_usage = None
        finish_reason = None

        async for msg_type, data in _queue_stream(q, on_event):
                event = data
                ev = event.model_dump() if hasattr(event, "model_dump") else event
                event_type = ev.get("type", "")

                if event_type == "response.output_text.delta":
                    delta = ev.get("delta", "")
                    if delta:
                        accumulated_content += delta
                        await _dispatch_stream_text(on_token, delta)
                        await _dispatch_event(on_event, "token", {"delta": delta})

                elif event_type == "response.reasoning_text.delta":
                    delta = ev.get("delta", "")
                    if delta:
                        accumulated_reasoning += delta
                        await _dispatch_stream_reasoning(on_token, on_event, delta)

                elif event_type == "response.function_call_arguments.delta":
                    delta = ev.get("delta", "")
                    item_id = ev.get("item_id", "")
                    if delta and item_id:
                        if item_id not in tool_call_items:
                            tool_call_items[item_id] = {"id": item_id, "name": "", "args": ""}
                        tool_call_items[item_id]["args"] += delta

                elif event_type == "response.output_item.added":
                    item = ev.get("item", {})
                    if item.get("type") == "function_call":
                        item_id = item.get("id", "")
                        call_id = item.get("call_id") or item_id
                        name = item.get("name", "")
                        if item_id:
                            existing = tool_call_items.get(item_id)
                            if existing is not None:
                                existing["id"] = call_id or existing["id"]
                                if name:
                                    existing["name"] = name
                            else:
                                tool_call_items[item_id] = {"id": call_id, "name": name, "args": ""}
                            await _dispatch_event(
                                on_event, "tool_call_chunk",
                                {"call_id": call_id, "name": name, "args_delta": ""},
                            )

                elif event_type == "response.completed":
                    resp = ev.get("response", {})
                    final_usage = resp.get("usage")
                    incomplete = resp.get("incomplete_details") or {}
                    if incomplete.get("reason"):
                        finish_reason = incomplete["reason"]

        tool_calls = []
        for tc in tool_call_items.values():
            if tc["name"]:
                tool_calls.append({
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        "arguments": tc["args"],
                    },
                })

        if not accumulated_content and not tool_calls and not accumulated_reasoning:
            raise ValueError("Groq Responses API stream ended with no content or tool calls")

        usage = None
        if final_usage:
            usage = {}
            for attr in ("input_tokens", "output_tokens", "total_tokens"):
                val = final_usage.get(attr)
                if val is not None:
                    usage[attr] = val
            # Map to Chat Completions naming for canonical normalizer
            if "input_tokens" in usage:
                usage["prompt_tokens"] = usage.pop("input_tokens")
            if "output_tokens" in usage:
                usage["completion_tokens"] = usage.pop("output_tokens")

            details = final_usage.get("input_tokens_details")
            if details:
                pd = {}
                cached = details.get("cached_tokens")
                if cached is not None:
                    pd["cached_tokens"] = cached
                if pd:
                    usage["prompt_tokens_details"] = pd

            out_details = final_usage.get("output_tokens_details")
            if out_details:
                od = {}
                odr = out_details.get("reasoning_tokens")
                if odr is not None:
                    od["reasoning_tokens"] = odr
                if od:
                    usage["output_tokens_details"] = od

            _gateway_debug(self, f"responses_stream usage: {usage}")

        _gateway_debug(self, f"responses_stream response: content_len={len(accumulated_content)}, tool_calls={len(tool_calls)}")
        return NormalizedMessage(
            role="assistant",
            content=accumulated_content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason or ("tool_calls" if tool_calls else "stop"),
            reasoning=accumulated_reasoning or None,
        )
