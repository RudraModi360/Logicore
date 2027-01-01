"""Lightweight JSONL session tracer for interactive chat scripts.

Records turn boundaries, streamed events, and final responses/usage to a
JSONL file under ``.logicore/traces/`` (or a caller-supplied path).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _default_trace_path(agent: Any) -> Path:
    root = Path(getattr(agent, "workspace_root", None) or os.getcwd())
    trace_dir = root / ".logicore" / "traces"
    trace_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return trace_dir / f"session_{ts}.jsonl"


def _json_default(obj: Any) -> Any:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "__dict__"):
        return obj.__dict__
    return str(obj)


class SessionTracer:
    """Writes structured JSONL trace records for a single agent session."""

    def __init__(
        self,
        agent: Any,
        *,
        enabled: bool = True,
        path: Optional[str | Path] = None,
    ) -> None:
        self.agent = agent
        self.enabled = bool(enabled)
        self.path: Optional[Path] = None
        self._fh = None
        if self.enabled:
            self.path = Path(path) if path else _default_trace_path(agent)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a", encoding="utf-8")
            self._write(
                {
                    "type": "session_start",
                    "model": getattr(agent, "model_name", None),
                    "provider": getattr(getattr(agent, "provider", None), "__class__", type(None)).__name__,
                }
            )

    def _write(self, record: dict[str, Any]) -> None:
        if not self.enabled or self._fh is None:
            return
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            **record,
        }
        self._fh.write(json.dumps(payload, default=_json_default, ensure_ascii=False) + "\n")
        self._fh.flush()

    def begin_turn(self, user_input: Any, session_id: str = "default") -> None:
        self._write({"type": "turn_start", "session_id": session_id, "input": user_input})

    def trace_event(self, event: Any) -> None:
        if not self.enabled:
            return
        event_type = getattr(event, "type", None)
        data = getattr(event, "data", None)
        self._write(
            {
                "type": "event",
                "event_type": getattr(event_type, "value", str(event_type)),
                "data": data,
            }
        )

    def end_turn(self, final_output: Any = None, session_id: str = "default") -> None:
        self._write(
            {
                "type": "turn_end",
                "session_id": session_id,
                "output": final_output,
                "usage": getattr(self.agent, "usage", None),
            }
        )

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._write({"type": "session_end", "usage": getattr(self.agent, "usage", None)})
                self._fh.close()
            finally:
                self._fh = None
