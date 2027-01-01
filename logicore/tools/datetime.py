from typing import Optional, Literal
from datetime import datetime
from zoneinfo import ZoneInfo
from pydantic import BaseModel, Field
from .base import BaseTool, ToolResult
import json


class DateTimeParams(BaseModel):
    operation: Literal["now", "format"] = Field(
        "now",
        description="Operation to perform: 'now' (get current date/time) or 'format' (format current date/time with format_string)"
    )
    format_string: Optional[str] = Field(
        None,
        description="Format string for 'format' operation (e.g., '%Y-%m-%d %H:%M:%S')"
    )
    timezone: Optional[str] = Field(
        None,
        description="IANA timezone name (e.g., 'UTC', 'America/New_York'). Defaults to local."
    )


class DateTimeTool(BaseTool):
    """Get current date and time or format it."""

    name = "datetime"
    description = (
        "Get current date/time or format the current date/time. "
        "Use for: checking current time, formatting dates, scheduling information. "
        "Operations: 'now' (default) returns current date/time in multiple formats; "
        "'format' returns a strftime-formatted string."
    )
    args_schema = DateTimeParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(
        self,
        operation: str = "now",
        format_string: Optional[str] = None,
        timezone: Optional[str] = None,
        action: Optional[str] = None,
        **kwargs,
    ) -> ToolResult:
        if action:
            operation = action

        try:
            tz = ZoneInfo(timezone) if timezone else None
            now = datetime.now(tz)

            if operation in ("now", "get", "current"):
                result = {
                    "iso": now.isoformat(),
                    "date": now.strftime("%Y-%m-%d"),
                    "time": now.strftime("%H:%M:%S"),
                    "datetime": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "day_of_week": now.strftime("%A"),
                    "timezone": timezone or "local",
                    "timestamp": now.timestamp(),
                    "human_readable": now.strftime("%B %d, %Y at %I:%M %p"),
                }
                return ToolResult(success=True, content=json.dumps(result, indent=2))

            if operation == "format":
                fmt = format_string or "%Y-%m-%d %H:%M:%S"
                return ToolResult(success=True, content=now.strftime(fmt))

            return ToolResult(
                success=False,
                error=f"Unsupported operation '{operation}'. Use 'now' or 'format'.",
            )
        except Exception as e:
            return ToolResult(success=False, error=str(e))
