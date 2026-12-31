"""
Azure AI gateway supporting OpenAI, Anthropic, and Inference backends.
"""
import logging
logger = logging.getLogger(__name__)

from typing import List, Dict, Any, Optional
import json
import asyncio

from .base import (
    ProviderGateway,
    NormalizedMessage,
    _gateway_debug,
    _dispatch_stream_text,
    _dispatch_stream_reasoning,
    _dispatch_event,
    _convert_local_images_to_base64,
    _strip_provider_specific_fields,
    _serialize_tool_call_arguments,
    _flush_deferred_tool_images,
    _normalize_openai_tool_calls,
    _accumulate_openai_stream_tool_calls,
    _queue_stream,
    _normalize_usage_obj,
    ProviderEndpointError,
    _openai_compat_capabilities,
    _create_with_param_retry,
    _to_endpoint_error,
)


def _azure_supports_stream_options(provider) -> bool:
    """Azure OpenAI only accepts `stream_options` from 2023-09-01-preview on."""
    declared = getattr(provider, "supports_stream_options", None)
    if isinstance(declared, bool):
        return declared
    api_version = str(getattr(provider, "api_version", "") or "")
    date_part = api_version.split("-")[0]
    return date_part >= "2023-09-01" if date_part else False


class AzureGateway(ProviderGateway):
    """Gateway for Azure AI (OpenAI, Anthropic, Inference backends)."""

    async def chat(
        self, messages, tools=None, max_tokens=None,
        temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        model_type = getattr(self.provider, "model_type", "openai")
        if model_type == "responses":
            from .openai_gateway import OpenAIGateway
            return await OpenAIGateway(self.provider).chat(
                messages, tools, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )
        if model_type == "anthropic":
            return await self._chat_anthropic(
                messages, tools, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )
        else:
            return await self._chat_openai(
                messages, tools, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )

    async def chat_stream(
        self, messages, tools=None, on_token=None, on_event=None, max_tokens=None,
        temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        model_type = getattr(self.provider, "model_type", "openai")
        if model_type == "responses":
            from .openai_gateway import OpenAIGateway
            return await OpenAIGateway(self.provider).chat_stream(
                messages, tools, on_token, on_event, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )
        if model_type == "anthropic":
            return await self._chat_anthropic_stream(
                messages, tools, on_token, on_event, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )
        else:
            return await self._chat_openai_stream(
                messages, tools, on_token, on_event, max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )

    async def _chat_openai(
        self, messages, tools=None, max_tokens=None,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        messages = _convert_local_images_to_base64(messages)
        messages = _strip_provider_specific_fields(messages)
        messages = _serialize_tool_call_arguments(messages)
        messages = _flush_deferred_tool_images(messages)
        deployment = getattr(self.provider, "deployment_name", self.model_name)
        caps = _openai_compat_capabilities(self.provider)
        kwargs = {"model": deployment, "messages": messages}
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

        if self.provider.client:
            response = await asyncio.to_thread(
                _create_with_param_retry,
                self.provider.client.chat.completions.create, kwargs,
                provider=self.provider, model=deployment, label="azure chat",
            )
            msg = response.choices[0].message
            normalized_tool_calls = _normalize_openai_tool_calls(getattr(msg, "tool_calls", None))
            content = getattr(msg, "content", "") or ""
            reasoning = getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or None
            if not content and not normalized_tool_calls and not reasoning:
                raise ValueError("Azure OpenAI-compatible model returned empty response with no content or tool calls")

            usage = _normalize_usage_obj(getattr(response, "usage", None))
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
        else:
            return await self._chat_inference_http(
                messages, tools, max_tokens=max_tokens,
                temperature=temperature, reasoning_effort=reasoning_effort, stop=stop,
            )

    async def _chat_openai_stream(
        self, messages, tools=None, on_token=None, on_event=None, max_tokens=None,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        import queue
        import threading
        
        messages = _convert_local_images_to_base64(messages)
        messages = _strip_provider_specific_fields(messages)
        messages = _serialize_tool_call_arguments(messages)
        messages = _flush_deferred_tool_images(messages)
        deployment = getattr(self.provider, "deployment_name", self.model_name)
        caps = _openai_compat_capabilities(self.provider)
        kwargs = {"model": deployment, "messages": messages, "stream": True}
        if _azure_supports_stream_options(self.provider):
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

        # Use thread-based streaming for reliability (OpenAI SDK sync streaming blocks event loop)
        q = queue.Queue()

        def worker():
            try:
                stream = _create_with_param_retry(
                    self.provider.client.chat.completions.create, kwargs,
                    provider=self.provider, model=deployment, label="azure stream",
                )
                for chunk in stream:
                    q.put(("chunk", chunk))
                    chunk_usage = getattr(chunk, "usage", None)
                    if chunk_usage is not None:
                        q.put(("usage", chunk_usage))
                q.put(("done", None))
            except ProviderEndpointError as e:
                q.put(("error", e))
            except Exception as e:
                q.put(("error", _to_endpoint_error(e, self.provider, deployment)))

        threading.Thread(target=worker, daemon=True).start()

        accumulated = ""
        accumulated_reasoning = ""
        tool_call_chunks = {}
        finish_reason = None
        final_usage = None

        async for msg_type, data in _queue_stream(q, on_event):
                if msg_type == "usage":
                    final_usage = data
                    continue

                chunk = data
                if not chunk or not hasattr(chunk, "choices") or not chunk.choices:
                    continue
                if chunk.choices[0].finish_reason:
                    finish_reason = chunk.choices[0].finish_reason
                delta = chunk.choices[0].delta

                if hasattr(delta, "reasoning_content") and delta.reasoning_content:
                    accumulated_reasoning += delta.reasoning_content
                    await _dispatch_stream_reasoning(on_token, on_event, delta.reasoning_content)

                if hasattr(delta, "content") and delta.content:
                    accumulated += delta.content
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
        if not accumulated and not tool_calls and not accumulated_reasoning:
            raise ValueError("Azure OpenAI-compatible stream ended with no content or tool calls")

        usage = _normalize_usage_obj(final_usage)
        if usage:
            _gateway_debug(self, f"chat_stream usage: {usage}")

        _gateway_debug(self, f"chat_stream response: content_len={len(accumulated)}, tool_calls={len(tool_calls)}")
        return NormalizedMessage(
            role="assistant",
            content=accumulated,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason or ("tool_calls" if tool_calls else "stop"),
            reasoning=accumulated_reasoning or None,
        )

    async def _chat_inference_http(
        self, messages, tools=None, *,
        max_tokens=None, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        """Fallback raw-HTTP path for Azure Inference / MaaS."""
        import httpx
        ep = getattr(self.provider, "endpoint", "")
        api_ver = getattr(self.provider, "api_version", "2024-05-01-preview")
        api_key = getattr(self.provider, "api_key", "")
        deployment = getattr(self.provider, "deployment_name", self.model_name)

        url = f"{ep}/chat/completions?api-version={api_ver}"
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
        payload = {"messages": messages, "model": deployment}
        if tools:
            payload["tools"] = tools
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if temperature is not None:
            payload["temperature"] = temperature
        if reasoning_effort is not None and str(reasoning_effort).lower() not in ("", "default"):
            payload["reasoning_effort"] = reasoning_effort
        if stop:
            payload["stop"] = stop

        async with httpx.AsyncClient() as client:
            resp = await client.post(url, headers=headers, json=payload, timeout=60)
            if resp.status_code >= 400:
                snippet = " ".join(resp.text.split())[:500]
                raise ProviderEndpointError(
                    "azure inference endpoint request failed",
                    status_code=resp.status_code,
                    body_snippet=snippet or None,
                    endpoint=ep,
                    model=deployment,
                )
            data = resp.json()
            choice = data["choices"][0]
            msg = choice["message"]

            tool_calls = _normalize_openai_tool_calls(msg.get("tool_calls"))
            usage = _normalize_usage_obj(data.get("usage"))
            reasoning = msg.get("reasoning_content") or msg.get("reasoning") or None

            return NormalizedMessage(
                role="assistant",
                content=msg.get("content", "") or "",
                tool_calls=tool_calls,
                usage=usage,
                finish_reason=choice.get("finish_reason") or ("tool_calls" if tool_calls else "stop"),
                reasoning=reasoning,
            )

    async def _chat_anthropic(
        self, messages, tools=None, max_tokens=None,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        system_content, anthropic_msgs = await asyncio.to_thread(self._format_for_anthropic, messages)
        kwargs = {"model": getattr(self.provider, "deployment_name", self.model_name),
                  "messages": anthropic_msgs, "max_tokens": max_tokens or 4096}
        if system_content:
            kwargs["system"] = system_content
        if tools:
            kwargs["tools"] = self._format_tools_anthropic(tools)
        if temperature is not None:
            kwargs["temperature"] = temperature
        if stop:
            kwargs["stop_sequences"] = stop

        try:
            response = await asyncio.to_thread(
                _create_with_param_retry,
                self.provider.client.messages.create,
                kwargs,
                provider=self.provider,
                model=kwargs["model"],
                label="azure anthropic chat",
            )
        except ProviderEndpointError:
            raise
        except Exception as e:
            raise _to_endpoint_error(e, self.provider, kwargs["model"]) from e

        content = "".join([b.text for b in response.content if hasattr(b, "text")])
        tool_calls = []
        for block in response.content:
            if hasattr(block, "type") and block.type == "tool_use":
                tool_calls.append({
                    "id": block.id, "type": "function",
                    "function": {"name": block.name,
                                 "arguments": json.dumps(block.input) if isinstance(block.input, dict) else str(block.input)},
                })

        usage = None
        if hasattr(response, "usage") and response.usage:
            usage = {}
            for attr in ("input_tokens", "output_tokens"):
                val = getattr(response.usage, attr, None)
                if val is not None:
                    usage[attr] = val
            cr = getattr(response.usage, "cache_read_input_tokens", None)
            if cr is not None:
                usage["cache_read_input_tokens"] = cr
            cw = getattr(response.usage, "cache_creation_input_tokens", None)
            if cw is not None:
                usage["cache_creation_input_tokens"] = cw

        return NormalizedMessage(
            role="assistant",
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=getattr(response, "stop_reason", None) or ("tool_calls" if tool_calls else "stop"),
        )

    async def _chat_anthropic_stream(
        self, messages, tools=None, on_token=None, on_event=None, max_tokens=None,
        *, temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        import queue, threading
        system_content, anthropic_msgs = await asyncio.to_thread(self._format_for_anthropic, messages)
        deployment = getattr(self.provider, "deployment_name", self.model_name)

        kwargs = {"model": deployment, "messages": anthropic_msgs, "max_tokens": max_tokens or 4096}
        if system_content:
            kwargs["system"] = system_content
        if tools:
            kwargs["tools"] = self._format_tools_anthropic(tools)
        if temperature is not None:
            kwargs["temperature"] = temperature
        if stop:
            kwargs["stop_sequences"] = stop

        q = queue.Queue()
        final_message_holder = [None]

        def worker():
            try:
                with self.provider.client.messages.stream(**kwargs) as stream:
                    for event in stream:
                        q.put(("event", event))
                    final_message_holder[0] = stream.get_final_message()
                q.put(("done", None))
            except ProviderEndpointError as e:
                q.put(("error", e))
            except Exception as e:
                q.put(("error", _to_endpoint_error(e, self.provider, deployment)))

        threading.Thread(target=worker, daemon=True).start()

        acc_text = ""
        acc_tools = []
        finish_reason = None

        async for msg_type, data in _queue_stream(q, on_event):
                event = data
                if event.type == "message_delta" and hasattr(event.delta, "stop_reason"):
                    finish_reason = event.delta.stop_reason
                if event.type == "content_block_delta" and hasattr(event.delta, "text"):
                    acc_text += event.delta.text
                    await _dispatch_stream_text(on_token, event.delta.text)
                    await _dispatch_event(on_event, "token", {"delta": event.delta.text})
                elif event.type == "content_block_delta" and hasattr(event.delta, "thinking"):
                    await _dispatch_stream_reasoning(on_token, on_event, event.delta.thinking)
                elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                    acc_tools.append({"id": event.content_block.id, "name": event.content_block.name, "args": ""})
                    await _dispatch_event(
                        on_event, "tool_call_chunk",
                        {"call_id": event.content_block.id, "name": event.content_block.name, "args_delta": ""},
                    )
                elif event.type == "content_block_delta" and hasattr(event.delta, "partial_json"):
                    if acc_tools:
                        acc_tools[-1]["args"] += event.delta.partial_json
                        await _dispatch_event(
                            on_event, "tool_call_chunk",
                            {"call_id": acc_tools[-1]["id"], "name": acc_tools[-1]["name"], "args_delta": event.delta.partial_json},
                        )
        tool_calls = []
        for t in acc_tools:
            # Parse JSON string arguments into objects
            try:
                arguments = json.loads(t["args"]) if t["args"] else {}
            except json.JSONDecodeError:
                arguments = t["args"]
            tool_calls.append({
                "id": t["id"],
                "type": "function",
                "function": {"name": t["name"], "arguments": arguments}
            })
        usage = None
        try:
            final_msg = final_message_holder[0]
            if final_msg and hasattr(final_msg, "usage"):
                fu = final_msg.usage
                usage = {}
                for attr in ("input_tokens", "output_tokens"):
                    val = getattr(fu, attr, None)
                    if val is not None:
                        usage[attr] = val
                cache_read = getattr(fu, "cache_read_input_tokens", None)
                cache_write = getattr(fu, "cache_creation_input_tokens", None)
                if cache_read is not None:
                    usage["cache_read_input_tokens"] = cache_read
                if cache_write is not None:
                    usage["cache_creation_input_tokens"] = cache_write
                _gateway_debug(self, f"chat_stream usage: {usage}")
        except Exception:
            logger.debug("Ignored exception in logicore/gateway/azure_gateway.py:%d", 469, exc_info=True)

        if not finish_reason:
            _fm = final_message_holder[0]
            finish_reason = getattr(_fm, "stop_reason", None) if _fm is not None else None
        return NormalizedMessage(
            role="assistant", content=acc_text, tool_calls=tool_calls, usage=usage,
            finish_reason=finish_reason or ("tool_calls" if tool_calls else "stop"),
        )

    def _format_for_anthropic(self, messages):
        from logicore.providers.utils import extract_content
        import base64

        system_parts: List[Dict[str, Any]] = []
        anthropic_msgs: List[Dict[str, Any]] = []

        for msg in messages:
            role = msg.get("role")
            if role == "system":
                content = msg.get("content", "")
                if isinstance(content, str):
                    if content:
                        system_parts.append({"type": "text", "text": content})
                elif isinstance(content, list):
                    system_parts.extend(content)
                else:
                    system_parts.append({"type": "text", "text": str(content)})
            elif role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": msg["tool_call_id"],
                    "content": msg["content"],
                }
                if anthropic_msgs and anthropic_msgs[-1]["role"] == "user" and isinstance(anthropic_msgs[-1]["content"], list) and all(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in anthropic_msgs[-1]["content"]
                ):
                    anthropic_msgs[-1]["content"].append(block)
                else:
                    anthropic_msgs.append({"role": "user", "content": [block]})
            else:
                raw = msg.get("content", "")
                text, images = extract_content(raw)
                blocks = []
                for img in images:
                    data = img["data"]
                    if isinstance(data, bytes):
                        data = base64.b64encode(data).decode("utf-8")
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": img.get("mime_type", "image/png"), "data": data}})
                if text:
                    blocks.append({"type": "text", "text": text})
                if role == "assistant" and msg.get("tool_calls"):
                    for tc in msg["tool_calls"]:
                        fn = tc.get("function", {}) if isinstance(tc, dict) else {}
                        raw_args = fn.get("arguments", {})
                        if isinstance(raw_args, str):
                            try:
                                parsed_args = json.loads(raw_args) if raw_args else {}
                            except json.JSONDecodeError:
                                parsed_args = {}
                        elif isinstance(raw_args, dict):
                            parsed_args = raw_args
                        else:
                            parsed_args = {}
                        blocks.append({
                            "type": "tool_use",
                            "id": tc.get("id", ""),
                            "name": fn.get("name", ""),
                            "input": parsed_args,
                        })
                anthropic_msgs.append({"role": role, "content": blocks or ""})

        system_content = system_parts if system_parts else None
        return system_content, anthropic_msgs

    def _format_tools_anthropic(self, tools):
        return [
            {"name": t["function"]["name"], "description": t["function"].get("description"), "input_schema": t["function"].get("parameters")}
            for t in tools if "function" in t
        ]
