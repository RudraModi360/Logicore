"""Reusable console stream handler for CLI scripts and examples.

Replaces duplicated ``make_stream_handler()`` helpers across ``scripts/`` and
``examples/`` with a single configurable callback compatible with
:meth:`Agent.stream_sync`, :meth:`Agent.astream`, and :meth:`Agent.stream_run`.
"""

from __future__ import annotations

import json
from typing import Callable, Optional

from logicore.stream.events import StreamEvent, StreamEventType
from logicore.utils.colors import DIM, GRAY, RESET, error, tool_call, tool_result


def make_console_stream_handler(
    *,
    color: bool = True,
    preview_chars: int = 120,
    args_chars: int = 100,
    thinking_tags: bool = False,
    show_tool_output: bool = True,
    show_reasoning: bool = True,
    show_tool_call_chunks: bool = False,
    debug: bool = False,
    text_transform: Optional[Callable[[str], str]] = None,
) -> Callable[[StreamEvent], None]:
    """Return an ``on_event(ev: StreamEvent)`` callback that prints stream events.

    Args:
        color: Emit ANSI colors via ``logicore.utils.colors`` when True.
        preview_chars: Maximum length of tool-result previews.
        args_chars: Maximum length of JSON-serialized tool arguments.
        thinking_tags: Wrap reasoning blocks in ``<THINKING>`` / ``</THINKING>`` tags.
        show_tool_output: Print ``TOOL_OUTPUT`` stdout/stderr lines.
        show_reasoning: Print ``REASONING`` deltas.
        show_tool_call_chunks: Print ``TOOL_CALL_CHUNK`` headers when streaming args.
        debug: Print all other event types in dimmed debug format.
        text_transform: Optional filter applied to output strings (e.g. cp1252 sanitizer).
    """
    in_thinking = [False]

    def _out(text: str) -> str:
        return text_transform(text) if text_transform else text

    def _close_thinking() -> None:
        if in_thinking[0]:
            if thinking_tags:
                tag = f"{RESET}</THINKING>{RESET}" if color else "</THINKING>"
                print(_out(tag), flush=True)
            elif color:
                print(_out(RESET), end="", flush=True)
            in_thinking[0] = False

    def on_event(ev: StreamEvent) -> None:
        if ev.type == StreamEventType.TOKEN:
            _close_thinking()
            print(_out(ev.data.get("delta", "")), end="", flush=True)
        elif ev.type == StreamEventType.REASONING:
            if not show_reasoning:
                return
            if not in_thinking[0]:
                if thinking_tags:
                    tag = f"{GRAY}<THINKING>{RESET}" if color else "<THINKING>"
                    print(_out(tag), end="", flush=True)
                elif color:
                    print(_out(GRAY), end="", flush=True)
                in_thinking[0] = True
            print(_out(ev.data.get("delta", "")), end="", flush=True)
        elif ev.type == StreamEventType.TOOL_CALL_CHUNK:
            if not show_tool_call_chunks:
                return
            _close_thinking()
            if ev.data.get("args_delta") == "":
                name = ev.data.get("name", "?")
                label = tool_call(name) if color else f"[tool] {name}"
                print(_out(f"\n{label}()"), flush=True)
        elif ev.type == StreamEventType.TOOL_CALL_START:
            _close_thinking()
            name = ev.data.get("name", "?")
            args = ev.data.get("args", {})
            args_str = json.dumps(args, default=str)[:args_chars]
            if color:
                print(_out(f"\n{tool_call(name)}({args_str})"), flush=True)
            else:
                print(_out(f"\n[tool] {name}({args_str})"), flush=True)
        elif ev.type == StreamEventType.TOOL_CALL_END:
            ok = ev.data.get("success")
            preview = str(ev.data.get("preview", ""))[:preview_chars]
            if color:
                print(_out(f" {tool_result(ok, preview)}"), flush=True)
            else:
                print(_out(f"[tool -> {'ok' if ok else 'fail'}] {preview}"), flush=True)
        elif ev.type == StreamEventType.TOOL_OUTPUT:
            if not show_tool_output:
                return
            stream = ev.data.get("stream", "stdout")
            line = ev.data.get("line", "")
            if stream == "stderr":
                prefix = f"{DIM}[stderr]{RESET}" if color else "[stderr]"
                print(_out(f"{prefix} {line}"), flush=True)
            else:
                print(_out(line), flush=True)
        elif ev.type == StreamEventType.ERROR:
            _close_thinking()
            msg = ev.data.get("message")
            if color:
                print(_out(f"\n{error('[error]')} {msg}"), flush=True)
            else:
                print(_out(f"\n[error] {msg}"), flush=True)
        elif ev.type == StreamEventType.DONE:
            _close_thinking()
        elif debug:
            tag = f"{DIM}[{ev.type}]{RESET}" if color else f"[{ev.type}]"
            print(_out(f"\n{tag} {ev.data}"), flush=True)

    return on_event


__all__ = ["make_console_stream_handler"]
