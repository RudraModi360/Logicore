"""ExecutionSummary & runtime routing helpers extracted from ``Agent`` for modularity."""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from logicore.agent.session import AgentSession


def is_reminder_like_request(text: Any) -> bool:
    request = str(text or "").lower()
    return bool(
        re.search(
            r"\b(remind|reminder|notify|notification|ping me|in next \d+\s*(sec|second|seconds|min|minute|minutes))\b",
            request,
        )
    )


def has_unverified_reminder_claim(content: str) -> bool:
    response = (content or "").lower()
    claim_patterns = [
        r"\b(i('| wi)?ll|i can|got it)\b.*\b(remind|reminder|ping|notify)\b",
        r"\b(pop|ping)\b.*\b(in\s+\d+\s*(sec|second|seconds|min|minute|minutes))\b",
        r"\bi('| wi)?ll\s+.*\b(in\s+\d+\s*(sec|second|seconds|min|minute|minutes))\b",
    ]
    return any(re.search(pattern, response) for pattern in claim_patterns)


def extract_reminder_window_seconds(text: Any) -> Optional[int]:
    request = str(text or "").lower()
    m = re.search(r"(\d+)\s*(sec|second|seconds|min|minute|minutes|hr|hour|hours)", request)
    if not m:
        return None
    value = int(m.group(1))
    unit = m.group(2)
    if unit.startswith("sec"):
        return value
    if unit.startswith("min"):
        return value * 60
    if unit.startswith("hr") or unit.startswith("hour"):
        return value * 3600
    return None


def build_reminder_routing_hint(text: Any, tool_names: List[str]) -> Optional[str]:
    if not is_reminder_like_request(text):
        return None
    seconds = extract_reminder_window_seconds(text)
    has_cron = "add_cron_job" in tool_names
    if seconds is not None and seconds < 60:
        return (
            "<reminder_routing_hint>\n"
            "User requested a sub-minute reminder. Cron tools are minute-granularity and cannot satisfy seconds-level reminders. "
            "Do not call add_cron_job for this request.\n"
            "</reminder_routing_hint>"
        )
    if has_cron:
        return (
            "<reminder_routing_hint>\n"
            "For reminder/scheduling requests that are minute-level or greater, prefer cron tools first.\n"
            "</reminder_routing_hint>"
        )
    return None


def normalize_tool_paths(session: AgentSession, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(args, dict):
        return args
    if tool_name not in {"read_file", "edit_file", "write_file", "delete_file"}:
        return args
    file_path = args.get("file_path")
    if not isinstance(file_path, str) or not file_path.strip():
        return args
    path_str = file_path.strip()
    if os.path.isabs(path_str) or any(sep in path_str for sep in ("/", "\\")):
        return args
    last_dir = session.metadata.get("last_tool_directory")
    if not isinstance(last_dir, str) or not last_dir:
        return args
    candidate = os.path.join(last_dir, path_str)
    if tool_name == "write_file" or os.path.exists(candidate):
        normalized = args.copy()
        normalized["file_path"] = candidate
        return normalized
    return args


def update_tool_directory_context(
    session: AgentSession,
    tool_name: str,
    args: Dict[str, Any],
    result: Dict[str, Any],
) -> None:
    if not isinstance(result, dict) or not bool(result.get("success")):
        return
    if tool_name == "list_files":
        directory = args.get("directory") if isinstance(args, dict) else None
        if isinstance(directory, str) and directory.strip() and directory.strip() != ".":
            session.metadata["last_tool_directory"] = os.path.normpath(directory.strip())
        return
    if tool_name in {"write_file", "read_file", "edit_file", "delete_file"} and isinstance(args, dict):
        file_path = args.get("file_path")
        if not isinstance(file_path, str) or not file_path.strip():
            return
        normalized = os.path.normpath(file_path.strip())
        if os.path.isdir(normalized):
            session.metadata["last_tool_directory"] = normalized
        else:
            parent = os.path.dirname(normalized)
            if parent:
                session.metadata["last_tool_directory"] = parent


def format_execution_summary(entries: List[str]) -> str:
    if not entries:
        return "No execution steps were recorded."
    summary_parts = ["## Execution Summary", "", f"I completed **{len(entries)} execution steps**.", ""]

    tool_calls = [log for log in entries if "SUCCEEDED" in log or "FAILED" in log]
    if tool_calls:
        summary_parts.append("### Tools Used")
        summary_parts.append("```")
        for entry in tool_calls[-20:]:
            summary_parts.append(entry)
        summary_parts.append("```")

    files_created = set()
    files_modified = set()
    for log in entries:
        log_lower = log.lower()
        if "write_file" in log_lower or "created file" in log_lower:
            for part in log.split():
                if part.endswith((".py", ".js", ".ts", ".txt", ".md", ".json", ".html", ".css")):
                    files_created.add(part.rstrip(","))
        elif "edit_file" in log_lower or "edited file" in log_lower or "modified" in log_lower:
            for part in log.split():
                if part.endswith((".py", ".js", ".ts", ".txt", ".md", ".json", ".html", ".css")):
                    files_modified.add(part.rstrip(","))

    if files_created or files_modified:
        summary_parts.append("### Files Affected")
        if files_created:
            summary_parts.append("**Created:**")
            for f in sorted(files_created):
                summary_parts.append(f"- `{f}`")
        if files_modified:
            summary_parts.append("**Modified:**")
            for f in sorted(files_modified):
                summary_parts.append(f"- `{f}`")
        summary_parts.append("")

    test_results = [
        log for log in entries
        if "test" in log.lower() and ("pass" in log.lower() or "fail" in log.lower() or "error" in log.lower())
    ]
    if test_results:
        summary_parts.append("### Test Results")
        summary_parts.append("```")
        for entry in test_results[-10:]:
            summary_parts.append(entry)
        summary_parts.append("```")

    return "\n".join(summary_parts)
