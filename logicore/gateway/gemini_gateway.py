"""
Gemini gateway for Google's Gemini API (google-genai SDK).

Supports:
- Implicit caching (automatic on Gemini 2.5+ models)
- Explicit caching via `create_cache()` method
- Streaming with proper async iteration
"""

from typing import Any, Dict, List, Optional
import json
import asyncio

from .base import (
    ProviderGateway,
    NormalizedMessage,
    _gateway_debug,
    _dispatch_stream_text,
    _dispatch_stream_reasoning,
    _dispatch_event,
    _queue_stream,
    _async_iter_stream,
    ProviderEndpointError,
    StreamIdleTimeout,
    _to_endpoint_error,
)


class GeminiGateway(ProviderGateway):
    """Gateway for Google Gemini API (google-genai SDK).
    
    Caching:
        Gemini 2.5+ models support implicit caching automatically.
        For explicit control, use `create_cache()` to create named caches
        that persist across requests.
    """

    # Gemini 3 / 2.5 "thinking" models attach a thought_signature to every
    # function-call part. That signature is cryptographically bound to the
    # model's hidden reasoning context, which is NOT exposed in the response
    # parts. Because this framework normalizes conversation history into an
    # OpenAI-style format, the exact original signature can never be replayed
    # faithfully (the API rejects any reconstruction as "corrupted"). The
    # official Gemini docs provide a documented escape hatch: a dummy signature
    # that tells the API to skip thought-signature validation.
    #   https://ai.google.dev/gemini-api/docs/generate-content/thought-signatures
    DUMMY_THOUGHT_SIGNATURE = b"skip_thought_signature_validator"

    # Cache name for explicit caching (set via create_cache())
    _cached_content_name: Optional[str] = None

    # -----------------------------------------------------------------------
    # Caching methods
    # -----------------------------------------------------------------------

    def create_cache(
        self,
        contents: List[Dict[str, Any]],
        system_instruction: Optional[str] = None,
        display_name: Optional[str] = None,
        ttl_seconds: int = 3600,
    ) -> str:
        """Create an explicit cache for repeated content.
        
        Args:
            contents: Content to cache (list of Content dicts).
            system_instruction: Optional system instruction to cache.
            display_name: Optional display name for the cache.
            ttl_seconds: Time-to-live in seconds (default: 1 hour).
            
        Returns:
            Cache name to use with set_cache().
        """
        from google.genai import types
        
        config = types.CreateCachedContentConfig(
            display_name=display_name or f"logicore-cache-{id(self)}",
            ttl=f"{ttl_seconds}s",
        )
        
        if system_instruction:
            config.system_instruction = system_instruction
            
        cache = self.provider.client.caches.create(
            model=self.model_name,
            config=config,
            contents=contents,
        )
        
        _gateway_debug(self, f"Created cache: {cache.name} ({cache.usage_metadata.total_token_count} tokens)")
        return cache.name

    def set_cache(self, cache_name: str) -> None:
        """Set the active cache for subsequent requests.
        
        Args:
            cache_name: Cache name from create_cache().
        """
        self._cached_content_name = cache_name
        _gateway_debug(self, f"Set active cache: {cache_name}")

    def get_cache(self) -> Optional[str]:
        """Get the current active cache name."""
        return self._cached_content_name

    def clear_cache(self) -> None:
        """Clear the active cache (stops using cached content)."""
        self._cached_content_name = None

    def delete_cache(self, cache_name: str) -> None:
        """Delete a cache from the server.
        
        Args:
            cache_name: Cache name to delete.
        """
        self.provider.client.caches.delete(name=cache_name)
        if self._cached_content_name == cache_name:
            self._cached_content_name = None
        _gateway_debug(self, f"Deleted cache: {cache_name}")

    def list_caches(self) -> List[Dict[str, Any]]:
        """List all active caches.
        
        Returns:
            List of cache metadata dicts.
        """
        caches = self.provider.client.caches.list()
        return [
            {
                "name": c.name,
                "display_name": c.display_name,
                "token_count": c.usage_metadata.total_token_count,
                "create_time": c.create_time,
                "expire_time": c.expire_time,
            }
            for c in caches
        ]

    def _sanitize_schema_for_gemini(self, schema: Any) -> Dict[str, Any]:
        """Normalize JSON schema to Gemini-compatible subset."""
        if not isinstance(schema, dict):
            return {"type": "object", "properties": {}}

        for comb_key in ("anyOf", "any_of", "oneOf", "one_of", "allOf", "all_of"):
            branches = schema.get(comb_key)
            if isinstance(branches, list) and branches:
                preferred = None
                for branch in branches:
                    if isinstance(branch, dict):
                        btype = branch.get("type")
                        if btype != "null":
                            preferred = branch
                            break
                preferred = preferred or (branches[0] if isinstance(branches[0], dict) else {})
                merged = dict(preferred)
                for key in ("description", "enum"):
                    if key in schema and key not in merged:
                        merged[key] = schema[key]
                return self._sanitize_schema_for_gemini(merged)

        sanitized: Dict[str, Any] = {}

        raw_type = schema.get("type")
        if isinstance(raw_type, list):
            non_null = [t for t in raw_type if t != "null"]
            raw_type = non_null[0] if non_null else raw_type[0]

        if isinstance(raw_type, str):
            sanitized["type"] = raw_type

        if isinstance(schema.get("description"), str):
            sanitized["description"] = schema["description"]

        if isinstance(schema.get("enum"), list):
            sanitized["enum"] = schema["enum"]

        if "properties" in schema and isinstance(schema["properties"], dict):
            sanitized["type"] = "object"
            sanitized["properties"] = {
                key: self._sanitize_schema_for_gemini(value)
                for key, value in schema["properties"].items()
                if isinstance(value, dict)
            }

        if "required" in schema and isinstance(schema["required"], list):
            sanitized["required"] = [r for r in schema["required"] if isinstance(r, str)]

        if "items" in schema:
            sanitized["type"] = "array"
            sanitized["items"] = self._sanitize_schema_for_gemini(schema.get("items", {}))

        if not sanitized:
            return {"type": "object", "properties": {}}

        sanitized.pop("additionalProperties", None)
        sanitized.pop("additional_properties", None)
        return sanitized

    def _build_contents(self, messages):
        """Convert OpenAI-style messages → Gemini Contents + system_instruction."""
        from logicore.providers.utils import extract_content
        from google.genai import types

        contents = []
        system_instruction = None
        deferred_tool_images: List[tuple] = []

        def _flush_deferred_gemini_images(target_parts: Optional[List[Any]] = None) -> None:
            if not deferred_tool_images:
                return
            total = len(deferred_tool_images)
            flush_parts: List[Any] = [
                types.Part.from_text(text="[Image(s) returned by the tool call(s) above, in call order]")
            ]
            for idx, (cid, img_name, mime_type, data) in enumerate(deferred_tool_images, 1):
                label = f"[Image {idx}/{total}"
                if cid:
                    label += f" — call_id={cid}"
                if img_name:
                    label += f" — {img_name}"
                label += "]"
                flush_parts.append(types.Part.from_text(text=label))
                flush_parts.append(types.Part.from_bytes(data=data, mime_type=mime_type))
            deferred_tool_images.clear()
            if target_parts is not None:
                target_parts[:0] = flush_parts
            else:
                contents.append(types.Content(role="user", parts=flush_parts))

        for msg in messages:
            role = msg.get("role")
            raw_content = msg.get("content", "")
            tool_calls = msg.get("tool_calls")

            if role == "system":
                part_text = ""
                if isinstance(raw_content, str):
                    part_text = raw_content
                elif isinstance(raw_content, list):
                    texts = [p.get("text", "") for p in raw_content if p.get("type") == "text"]
                    part_text = " ".join(texts)
                if part_text:
                    system_instruction = f"{system_instruction}\n\n{part_text}" if system_instruction else part_text
                continue

            if role != "tool" and deferred_tool_images:
                if role != "user":
                    _flush_deferred_gemini_images(None)

            # Replay assistant messages with preserved real thought signature (or
            # Gemini's documented skip sentinel only when no signature exists).
            parts = []

            if role != "tool" and raw_content:
                text_content, images = extract_content(raw_content)
                if text_content:
                    parts.append(types.Part.from_text(text=text_content))
                for img in images:
                    if img["data"] and img["mime_type"]:
                        parts.append(types.Part.from_bytes(data=img["data"], mime_type=img["mime_type"]))

            if role == "user" and deferred_tool_images:
                _flush_deferred_gemini_images(parts)

            if role == "assistant" and tool_calls:
                msg_sig = msg.get("thought_signature")
                for idx, tc in enumerate(tool_calls):
                    func_data = tc.get("function", {})
                    name = func_data.get("name")
                    args_raw = func_data.get("arguments")
                    if isinstance(args_raw, str):
                        try:
                            args = json.loads(args_raw)
                        except Exception:
                            args = {}
                    else:
                        args = args_raw or {}
                    part = types.Part(function_call=types.FunctionCall(name=name, args=args))
                    tc_sig = tc.get("thought_signature") or (msg_sig if idx == 0 else None)
                    if isinstance(tc_sig, str):
                        import base64 as _b64
                        try:
                            tc_sig = _b64.b64decode(tc_sig)
                        except Exception:
                            tc_sig = tc_sig.encode("utf-8", errors="ignore")
                    if tc_sig:
                        part.thought_signature = tc_sig
                    elif idx == 0:
                        part.thought_signature = self.DUMMY_THOUGHT_SIGNATURE
                    parts.append(part)

            if role == "tool":
                name = msg.get("name")
                call_id = str(msg.get("tool_call_id") or "")
                if not name and call_id.startswith("call_"):
                    name = call_id[5:]

                tool_content = msg.get("content")
                if isinstance(tool_content, list):
                    text_chunks: List[str] = []
                    for part in tool_content:
                        if isinstance(part, dict) and (
                            part.get("type") in ("image_url", "image") or "image_url" in part
                        ):
                            _txt, parsed_imgs = extract_content([part])
                            img_name = str(part.get("_image_name") or "").strip()
                            for img in parsed_imgs:
                                if img.get("data") and img.get("mime_type"):
                                    deferred_tool_images.append(
                                        (call_id, img_name, img["mime_type"], img["data"])
                                    )
                        elif isinstance(part, dict) and isinstance(part.get("text"), str):
                            text_chunks.append(part["text"])
                        elif isinstance(part, str):
                            text_chunks.append(part)
                    resp_dict = {"result": "\n".join(text_chunks).strip() or "(image attached below)"}
                elif isinstance(tool_content, str):
                    try:
                        resp_dict = json.loads(tool_content)
                        if not isinstance(resp_dict, dict):
                            resp_dict = {"result": resp_dict}
                    except Exception:
                        resp_dict = {"result": tool_content}
                else:
                    resp_dict = tool_content if isinstance(tool_content, dict) else {"result": str(tool_content or "")}

                fn_part = types.Part.from_function_response(
                    name=name or "unknown_function",
                    response=resp_dict,
                )
                # Gemini requires function_response parts to use role="user" (not "tool").
                # Merge consecutive function responses into one user Content turn for parallel tool calls.
                if (
                    contents
                    and getattr(contents[-1], "role", None) == "user"
                    and contents[-1].parts
                    and all(getattr(p, "function_response", None) is not None for p in contents[-1].parts)
                ):
                    contents[-1].parts.append(fn_part)
                else:
                    contents.append(types.Content(role="user", parts=[fn_part]))
                continue

            if role == "user" and parts:
                contents.append(types.Content(role="user", parts=parts))
            elif role == "assistant" and parts:
                contents.append(types.Content(role="model", parts=parts))

        if deferred_tool_images:
            _flush_deferred_gemini_images(None)

        return contents, system_instruction

    def _build_tools(self, tools):
        """Convert OpenAI-style tool schemas → Gemini FunctionDeclarations."""
        if not tools:
            return None
        from google.genai import types

        decls = []
        for t in tools:
            if t.get("type") == "function":
                func = t["function"]
                raw_parameters = func.get("parameters") or {"type": "object", "properties": {}}
                safe_parameters = self._sanitize_schema_for_gemini(raw_parameters)
                decls.append(types.FunctionDeclaration(
                    name=func["name"],
                    description=func.get("description", ""),
                    parameters=safe_parameters,
                ))
        return [types.Tool(function_declarations=decls)] if decls else None

    def _parse_response(self, response) -> NormalizedMessage:
        import base64 as _b64
        content = ""
        reasoning = ""
        tool_calls = []
        first_sig: Optional[bytes] = None
        finish_reason = None

        if response.candidates:
            cand = response.candidates[0]
            if getattr(cand, "finish_reason", None):
                finish_reason = str(cand.finish_reason)
            if cand.content:
                for part_idx, part in enumerate(cand.content.parts or ()):
                    if getattr(part, "thought", False) and getattr(part, "text", None):
                        reasoning += part.text
                        continue
                    if part.text:
                        content += part.text
                    if part.function_call:
                        fc = part.function_call
                        sig = getattr(part, "thought_signature", None)
                        if sig is not None and first_sig is None:
                            first_sig = sig if isinstance(sig, bytes) else bytes(sig)
                        tc_entry = {
                            "id": getattr(fc, "id", None) or f"call_{fc.name}_{part_idx}",
                            "type": "function",
                            "function": {
                                "name": fc.name,
                                "arguments": json.dumps(fc.args) if fc.args else "{}",
                            },
                        }
                        if sig is not None:
                            sig_bytes = sig if isinstance(sig, bytes) else bytes(sig)
                            tc_entry["thought_signature"] = _b64.b64encode(sig_bytes).decode("ascii")
                        tool_calls.append(tc_entry)

        if not content and not tool_calls and not reasoning:
            sdk_text = getattr(response, "text", None)
            if sdk_text:
                content = sdk_text
            else:
                raise ValueError("Gemini returned an empty response")

        usage = None
        if hasattr(response, 'usage_metadata') and response.usage_metadata:
            um = response.usage_metadata
            prompt = getattr(um, "prompt_token_count", None) or 0
            candidates = getattr(um, "candidates_token_count", None) or 0
            cached = getattr(um, "cached_content_token_count", None) or 0
            total = getattr(um, "total_token_count", None) or 0
            thoughts = getattr(um, "thoughts_token_count", None) or 0
            usage = {"prompt_tokens": prompt, "completion_tokens": candidates + thoughts, "total_tokens": total}
            if cached:
                usage["prompt_tokens_details"] = {"cached_tokens": cached}
            if thoughts:
                usage["output_tokens_details"] = {"reasoning_tokens": thoughts}

        return NormalizedMessage(
            role="assistant",
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=finish_reason or ("tool_calls" if tool_calls else "stop"),
            reasoning=reasoning or None,
            thought_signature=first_sig,
        )

    async def chat(
        self, messages, tools=None, max_tokens=None,
        temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        from google.genai import types

        contents, system_instruction = await asyncio.to_thread(self._build_contents, messages)
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=self._build_tools(tools),
        )
        if max_tokens:
            config.max_output_tokens = max_tokens
        if temperature is not None:
            config.temperature = temperature
        if stop:
            config.stop_sequences = stop

        # Add cached content if available
        if self._cached_content_name:
            config.cached_content = self._cached_content_name

        _gateway_debug(self, f"chat request: messages={len(messages)}, tools={len(tools) if tools else 0}, cached_content={self._cached_content_name}")

        try:
            response = await asyncio.to_thread(
                self.provider.client.models.generate_content,
                model=self.model_name, contents=contents, config=config,
            )
            
            return self._parse_response(response)
        except ProviderEndpointError:
            raise
        except Exception as e:
            error_msg = str(e)
            if "image" in error_msg.lower() and ("support" in error_msg.lower() or "type" in error_msg.lower()):
                if "tool" not in error_msg.lower():
                    raise ValueError(f"Gemini model '{self.model_name}' does not support this image/data type.") from e
            if "empty" in error_msg.lower() or "must contain" in error_msg.lower():
                raise ValueError(f"Gemini returned empty response. Original: {error_msg}")
            raise _to_endpoint_error(e, self.provider, self.model_name) from e

    async def chat_stream(
        self, messages, tools=None, on_token=None, on_event=None, max_tokens=None,
        temperature=None, reasoning_effort=None, stop=None,
    ) -> NormalizedMessage:
        from google.genai import types
        import base64 as _b64
        import queue
        import threading

        contents, system_instruction = await asyncio.to_thread(self._build_contents, messages)
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=self._build_tools(tools),
        )
        if max_tokens:
            config.max_output_tokens = max_tokens
        if temperature is not None:
            config.temperature = temperature
        if stop:
            config.stop_sequences = stop

        # Add cached content if available
        if self._cached_content_name:
            config.cached_content = self._cached_content_name

        _gateway_debug(self, f"chat_stream request: messages={len(messages)}, tools={len(tools) if tools else 0}, cached_content={self._cached_content_name}")

        # Use async streaming directly for proper token-by-token delivery
        _gateway_debug(self, "Starting async generate_content_stream")
        
        try:
            # Use the async client for proper streaming
            stream = await self.provider.client.aio.models.generate_content_stream(
                model=self.model_name, contents=contents, config=config,
            )
            _gateway_debug(self, f"Got async stream: {type(stream)}")
        except Exception as e:
            _gateway_debug(self, f"Failed to get async stream: {e}")
            # Fallback to sync with thread if async fails
            import concurrent.futures
            q = queue.Queue()
            
            def worker():
                try:
                    _gateway_debug(self, "Fallback: Starting sync generate_content_stream in worker thread")
                    sync_stream = self.provider.client.models.generate_content_stream(
                        model=self.model_name, contents=contents, config=config,
                    )
                    for chunk in sync_stream:
                        q.put(("chunk", chunk))
                    q.put(("done", None))
                except Exception as e:
                    _gateway_debug(self, f"Fallback stream error: {e}")
                    q.put(("error", e))
            
            threading.Thread(target=worker, daemon=True).start()
            stream = None

        content = ""
        reasoning = ""
        first_sig: Optional[bytes] = None
        tool_calls = []
        fc_index = {}
        last_usage_metadata = None
        finish_reason = None

        async def _process_chunk(chunk):
            nonlocal content, reasoning, first_sig, tool_calls, fc_index, last_usage_metadata, finish_reason

            # Track usage from the last chunk (Gemini puts it on the final chunk)
            if hasattr(chunk, "usage_metadata") and chunk.usage_metadata:
                last_usage_metadata = chunk.usage_metadata
            if chunk.candidates and getattr(chunk.candidates[0], "finish_reason", None):
                finish_reason = str(chunk.candidates[0].finish_reason)
            
            # Process parts (thinking, text, function calls)
            chunk_parts = (
                chunk.candidates[0].content.parts
                if (chunk.candidates and chunk.candidates[0].content and chunk.candidates[0].content.parts)
                else []
            )
            saw_part_text = False
            for part in chunk_parts:
                # Extended thinking / reasoning blocks (Gemini).
                if getattr(part, "thought", False) and getattr(part, "text", None):
                    reasoning += part.text
                    await _dispatch_stream_reasoning(on_token, on_event, part.text)
                    continue
                if getattr(part, "text", None):
                    saw_part_text = True
                    content += part.text
                    await _dispatch_stream_text(on_token, part.text)
                    await _dispatch_event(on_event, "token", {"delta": part.text})
                if part.function_call:
                    fc = part.function_call
                    cid = fc.id or f"call_{fc.name}_{len(tool_calls)}"
                    sig = getattr(part, "thought_signature", None)
                    sig_b64 = None
                    if sig is not None:
                        sig_bytes = sig if isinstance(sig, bytes) else bytes(sig)
                        if first_sig is None:
                            first_sig = sig_bytes
                        sig_b64 = _b64.b64encode(sig_bytes).decode("ascii")
                    if cid not in fc_index:
                        fc_index[cid] = len(tool_calls)
                        tc_entry = {
                            "id": cid,
                            "type": "function",
                            "function": {
                                "name": fc.name,
                                "arguments": json.dumps(fc.args) if fc.args else "{}",
                            },
                        }
                        if sig_b64:
                            tc_entry["thought_signature"] = sig_b64
                        tool_calls.append(tc_entry)
                        await _dispatch_event(
                            on_event, "tool_call_chunk",
                            {"call_id": cid, "name": fc.name, "args_delta": json.dumps(fc.args) if fc.args else "{}"},
                        )
                    else:
                        idx = fc_index[cid]
                        if sig_b64 and "thought_signature" not in tool_calls[idx]:
                            tool_calls[idx]["thought_signature"] = sig_b64
                        try:
                            existing = json.loads(tool_calls[idx]["function"]["arguments"] or "{}")
                        except Exception:
                            existing = {}
                        if fc.args:
                            existing.update(fc.args)
                        tool_calls[idx]["function"]["arguments"] = json.dumps(existing)
            if not saw_part_text and getattr(chunk, "text", None):
                content += chunk.text
                await _dispatch_stream_text(on_token, chunk.text)
                await _dispatch_event(on_event, "token", {"delta": chunk.text})

        if stream is not None:
            # Async streaming path (heartbeat + idle timeout via shared helper;
            # previously a bare `async for` that could hang forever).
            _gateway_debug(self, "Using async streaming path")
            try:
                async for chunk in _async_iter_stream(stream, on_event):
                    await _process_chunk(chunk)
            except (StreamIdleTimeout, ProviderEndpointError):
                raise
            except Exception as e:
                raise _to_endpoint_error(e, self.provider, self.model_name) from e
        else:
            # Sync fallback with queue
            _gateway_debug(self, "Using sync fallback with queue")
            try:
                async for _msg_type, data in _queue_stream(q, on_event):
                    await _process_chunk(data)
            except (StreamIdleTimeout, ProviderEndpointError):
                raise
            except Exception as e:
                raise _to_endpoint_error(e, self.provider, self.model_name) from e

        usage = None
        if last_usage_metadata:
            prompt = getattr(last_usage_metadata, "prompt_token_count", None) or 0
            candidates = getattr(last_usage_metadata, "candidates_token_count", None) or 0
            cached = getattr(last_usage_metadata, "cached_content_token_count", None) or 0
            total = getattr(last_usage_metadata, "total_token_count", None) or 0
            thoughts = getattr(last_usage_metadata, "thoughts_token_count", None) or 0
            usage = {"prompt_tokens": prompt, "completion_tokens": candidates + thoughts, "total_tokens": total}
            if cached:
                usage["prompt_tokens_details"] = {"cached_tokens": cached}
            if thoughts:
                usage["output_tokens_details"] = {"reasoning_tokens": thoughts}
            if usage:
                _gateway_debug(self, f"chat_stream usage: {usage}")

        return NormalizedMessage(
            role="assistant", content=content, tool_calls=tool_calls, usage=usage,
            finish_reason=finish_reason or ("tool_calls" if tool_calls else "stop"),
            reasoning=reasoning or None,
            thought_signature=first_sig,
        )
