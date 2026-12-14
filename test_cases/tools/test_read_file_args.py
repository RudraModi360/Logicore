"""read_file argument handling: empty/string/None args must fail cleanly.

Regression for the user-visible crash:

    [tool] read_file({})
    [error] 'str' object has no attribute 'get'

Providers emit tool `arguments` as a JSON *string*; raw strings reaching
pre-execution consumers (guardrails/hooks) crashed the turn, and string
args reaching the tool died on pydantic `**` unpacking. Both layers now
normalize to a dict and surface a clean, model-readable error.
"""

import json

import pytest

from logicore.tools import execute_tool
from logicore.tools.filesystem import ReadFileTool, set_workspace_root


def _ok(result):
    return result.get("success") if isinstance(result, dict) else getattr(result, "success", None)


def _err(result):
    if isinstance(result, dict):
        return str(result.get("error") or result.get("content") or "")
    return str(getattr(result, "error", None) or getattr(result, "content", "") or "")


@pytest.mark.parametrize("args", [{}, "{}", "", None])
def test_read_file_empty_args_fail_cleanly(args):
    result = execute_tool("read_file", args)
    assert _ok(result) is False
    assert "file_path" in _err(result)


def test_read_file_bad_json_args_fail_cleanly():
    result = execute_tool("read_file", "{oops")
    assert _ok(result) is False
    assert "invalid JSON" in _err(result)


def test_read_file_non_object_json_args_fail_cleanly():
    result = execute_tool("read_file", "[1, 2]")
    assert _ok(result) is False
    assert "must be a JSON object" in _err(result)


def test_read_file_tool_run_guards_empty_path():
    tool = ReadFileTool()
    for bad in ("", "   ", None, 123):
        result = tool.run(file_path=bad)
        assert _ok(result) is False
        assert "file_path" in _err(result)


def test_read_file_accepts_json_string_args(tmp_path):
    target = tmp_path / "hello.py"
    target.write_text("print('hello-read')\n")
    set_workspace_root(str(tmp_path))
    try:
        result = execute_tool("read_file", json.dumps({"file_path": str(target)}))
    finally:
        set_workspace_root(None)
    assert _ok(result) is True
    content = result.get("content") if isinstance(result, dict) else getattr(result, "content", "")
    assert "hello-read" in str(content)
