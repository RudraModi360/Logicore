"""Real-world beginner user scenarios for Logicore Phase P3.

Covers:
  - OS-agnostic shell_classifier (POSIX, PowerShell, cmd read/mutation/noop/ranges/output norm).
  - tool_call_parser (XML/Hermes <tool_call>, JSON <tool_call>, fenced JSON, whitelist,
    strip_stray_tool_markup, normalize_tool_calls, __invalid_json__ diagnostics).
  - ResilientGateway + availability HTTP 413 / context-length fail-fast & IncompleteOutput
    non-transport stream retry guards.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from logicore.agent.shell_classifier import (
    bash_modifies_files,
    bash_reads_file,
    candidate_files,
    canonical_path,
    extract_shell_read_ranges,
    is_noop_env_probe,
    is_python_read_probe,
    is_read_only_bash,
    normalize_bash_output,
    single_file_candidate,
)
from logicore.agent.tool_call_parser import (
    format_invalid_json_error,
    invalid_json_args,
    is_invalid_json_args,
    normalize_tool_calls,
    parse_text_tool_calls,
    recover_text_tool_calls,
    strip_stray_tool_markup,
    strip_truncated_tool_call_tail,
)
from logicore.gateway.resilient import ResilientGateway
from logicore.providers.availability import FailureCategory, ModelAvailabilityService
from logicore.providers.policies import RetryPolicy


# ---------------------------------------------------------------------------
# 1. OS-agnostic shell classifier (POSIX, PowerShell, cmd)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    "ls -la src",
    "cat README.md | head -n 40",
    "grep -rn 'foo' src/ 2>/dev/null",
    "rg TODO logicore/ 2>&1",
    "find . -name '*.py'",
    "awk '{print $1}' data.txt",
    "sed -n '1,20p' app.py",
    "git status",  # Wait: git isn't in inspect allowlist — checked below
])
def test_posix_read_only_classification(cmd):
    if cmd.startswith("git "):
        assert is_read_only_bash(cmd) is False
    else:
        assert is_read_only_bash(cmd) is True


@pytest.mark.parametrize("cmd", [
    "Get-Content app.py -TotalCount 30",
    "gci src/ | Select-Object Name",
    "Select-String -Path app.py -Pattern 'def main'",
    "Test-Path C:\\repo\\config.json",
    "Get-Location",
    "Get-Command python 2>$null",
    "dir /s",
    "type notes.txt",
    "findstr /n TODO src\\main.py",
])
def test_windows_powershell_and_cmd_read_only_classification(cmd):
    assert is_read_only_bash(cmd) is True


@pytest.mark.parametrize("cmd", [
    "rm -rf build/",
    "sed -i 's/a/b/' file.py",
    "echo hi > out.txt",
    "cat a.txt | tee b.txt",
    "find . -name '*.tmp' -delete",
    "awk '{system(\"id\")}' file.txt",
    "git commit -m 'msg'",
    "pip install requests",
    "cat $(whoami)",
    "echo `id`",
    "ls & echo bg",
    "Set-Content out.txt 'hello'",
    "Get-Content a.txt | Out-File b.txt",
    "Remove-Item old.log",
    "Invoke-Expression $script",
    "del /q temp.txt",
    "copy a.txt b.txt",
    "robocopy src dst",
    "winget install Git.Git",
])
def test_cross_os_mutations_not_read_only(cmd):
    assert is_read_only_bash(cmd) is False


def test_python_heredoc_read_vs_write_probe():
    assert is_python_read_probe("python3 - <<EOF\ntext = open('a.py').read()\nprint(len(text))\nEOF") is True
    assert is_python_read_probe("python3 - <<EOF\nopen('a.py', 'w').write('x')\nEOF") is False
    assert is_python_read_probe("python3 - <<EOF\nimport shutil\nshutil.rmtree('x')\nEOF") is False


def test_noop_env_probe_and_bash_modifies_files():
    assert is_noop_env_probe("pip list", "pytest 8.0") is True
    assert is_noop_env_probe("Get-Command pytest", "pytest.exe") is True
    assert is_noop_env_probe("py -3 --version", "Python 3.11") is True
    assert is_noop_env_probe("pip install foo", "Requirement already satisfied") is True
    assert is_noop_env_probe("pip install foo", "Successfully installed foo-1.0") is False
    assert bash_modifies_files("Set-Content a.txt 'hi'", "") is True
    assert bash_modifies_files("Get-Content a.txt", "hi") is False
    assert bash_modifies_files("grep -n 'a->b' file.py", "1:a->b") is False


def test_candidate_files_and_bash_reads_file_cross_os():
    assert candidate_files('grep "/api/chat" server.py') == [canonical_path("server.py")]
    assert single_file_candidate('grep "/api/chat" server.py') == canonical_path("server.py")
    assert bash_reads_file('grep "foo" server.py', "server.py") is True
    assert bash_reads_file('grep "server.py" ps.log', "server.py") is False
    assert bash_reads_file("Get-Content C:\\proj\\app.py", "C:\\proj\\app.py") is True
    assert candidate_files("dir /s src\\main.py") == [canonical_path("src\\main.py")]
    assert canonical_path("/tmp/sessions/s1/spill/out_001.txt") == "spill/out_001.txt"
    assert canonical_path("C:\\sessions\\s1\\spill\\out_001.txt") == "spill/out_001.txt"


def test_extract_shell_read_ranges_posix_and_powershell():
    totals = {canonical_path("a.py"): 100}
    get_tot = lambda p: totals.get(canonical_path(p))
    assert extract_shell_read_ranges("sed -n 10,30p a.py", get_tot) == [(canonical_path("a.py"), 10, 30)]
    assert extract_shell_read_ranges("head -n 25 a.py", get_tot) == [(canonical_path("a.py"), 1, 25)]
    assert extract_shell_read_ranges("tail -n 20 a.py", get_tot) == [(canonical_path("a.py"), 81, 100)]
    assert extract_shell_read_ranges("Get-Content a.py -TotalCount 15", get_tot) == [(canonical_path("a.py"), 1, 15)]
    assert extract_shell_read_ranges("Get-Content a.py -Tail 10", get_tot) == [(canonical_path("a.py"), 91, 100)]
    assert extract_shell_read_ranges("type a.py", get_tot) == [(canonical_path("a.py"), 1, 100)]


def test_normalize_bash_output_strips_volatile_noise():
    a = "2026-12-30T10:11:12Z | 1.25s | addr 0xdeadbeef pid=1234\n  PID CMD\n 4321 python"
    b = "2026-12-31T22:33:44Z | 9.99s | addr 0xcafebabe pid=5678\n  PID CMD\n 8765 python"
    assert normalize_bash_output(a) == normalize_bash_output(b)


# ---------------------------------------------------------------------------
# 2. Tool-call parser (XML/Hermes + fenced JSON + invalid JSON diagnostics)
# ---------------------------------------------------------------------------

def test_xml_hermes_tool_call_parsing_and_whitelist():
    raw = (
        "Checking file now.\n"
        "<tool_call>\n"
        "<function=read_file>\n"
        "<parameter=file_path>src/app.py</parameter>\n"
        "<parameter=start_line>10</parameter>\n"
        "<parameter=flag>true</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    cleaned, calls = recover_text_tool_calls(raw, allowed_tools=["read_file", "bash"])
    assert cleaned == "Checking file now."
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "read_file"
    assert calls[0]["function"]["arguments"] == {"file_path": "src/app.py", "start_line": 10, "flag": True}

    # Unregistered tool name is ignored when allowed_tools is provided
    _c2, ignored = parse_text_tool_calls(raw, allowed_tools=["bash"])
    assert ignored == []


def test_json_inside_tool_call_and_fenced_fallback():
    xml_json = '<tool_call>{"name": "bash", "arguments": {"command": "ls"}}</tool_call>'
    cleaned, calls = recover_text_tool_calls(xml_json, allowed_tools=["bash"])
    assert cleaned == ""
    assert calls[0]["function"] == {"name": "bash", "arguments": {"command": "ls"}}

    fenced = 'Sure:\n```json\n{"name": "read_file", "arguments": {"file_path": "a.py"}}\n```'
    _c, fcalls = recover_text_tool_calls(fenced, allowed_tools=["read_file"])
    assert len(fcalls) == 1
    assert fcalls[0]["function"]["name"] == "read_file"


def test_stray_markup_and_invalid_json_diagnostics():
    assert strip_stray_tool_markup("Done summary.<|message_end|>extra") == "Done summary."
    assert strip_stray_tool_markup("Ok <tool_call><function=bash>") == "Ok"
    assert strip_truncated_tool_call_tail("Intro <tool_call><function=write_file>...") == "Intro"

    collision = '{"file_path":"a.py"}{"file_path":"b.py"}'
    try:
        json.loads(collision)
        assert False, "expected JSONDecodeError"
    except json.JSONDecodeError as exc:
        payload = invalid_json_args(collision, exc)
    assert is_invalid_json_args(payload) is True
    assert payload["__invalid_json_collision__"] is True
    msg = format_invalid_json_error("read_file", payload)
    assert "}{" in msg and "separate entry" in msg

    truncated = '{"file_path": "big.py", "content": "abc'
    try:
        json.loads(truncated)
        assert False
    except json.JSONDecodeError as exc:
        t_payload = invalid_json_args(truncated, exc)
    assert t_payload["__invalid_json_truncated__"] is True
    assert "truncated" in format_invalid_json_error("write_file", t_payload).lower()


def test_normalize_tool_calls_handles_objects_and_invalid_json():
    class _Fn:
        name = "read_file"
        arguments = '{"file_path": "x.py"'  # truncated JSON

    class _TC:
        id = None
        function = _Fn()
        thought_signature = b"sig123"

    out = normalize_tool_calls([_TC()])
    assert len(out) == 1
    assert out[0]["id"] == "call_read_file_0"
    assert out[0]["thought_signature"] == b"sig123"
    assert is_invalid_json_args(out[0]["function"]["arguments"]) is True


# ---------------------------------------------------------------------------
# 3. HTTP 413 / context length fail-fast & IncompleteOutput stream retry guard
# ---------------------------------------------------------------------------

def test_availability_classifies_413_and_context_length_as_invalid_request():
    svc = ModelAvailabilityService()
    for err in (
        RuntimeError("Error code: 413 - Request too large for model"),
        RuntimeError("HTTP 413 Payload Too Large"),
        RuntimeError("Request entity too large"),
        RuntimeError("maximum context length exceeded"),
    ):
        assert svc._classify_failure(err) is FailureCategory.INVALID_REQUEST


def test_resilient_gateway_fails_fast_on_413_and_incomplete_output():
    class IncompleteOutput(RuntimeError):
        server_capped = True

    class _FakeProvider:
        provider_name = "openai"
        model_name = "fake"

        def get_provider_id(self):
            return "openai:fake"

    calls = {"chat": 0, "stream": 0}

    class _FakeInner:
        async def chat(self, *a, **kw):
            calls["chat"] += 1
            raise RuntimeError("Error code: 413 - Request too large")

        async def chat_stream(self, *a, **kw):
            calls["stream"] += 1
            raise IncompleteOutput("incomplete response: max_output_tokens")

    gw = ResilientGateway(
        _FakeProvider(),
        availability=ModelAvailabilityService(),
        retry_policy=RetryPolicy(max_attempts=5, base_delay=0.01, max_delay=0.02),
        enable_failover=False,
    )
    gw._inner_gateway = _FakeInner()

    with pytest.raises(RuntimeError, match="413"):
        asyncio.run(gw.chat([{"role": "user", "content": "huge"}]))
    assert calls["chat"] == 1  # fail fast — no 5x retry!

    with pytest.raises(IncompleteOutput):
        asyncio.run(gw.chat_stream([{"role": "user", "content": "big"}]))
    assert calls["stream"] == 1  # no mid-stream transport retry on IncompleteOutput!
