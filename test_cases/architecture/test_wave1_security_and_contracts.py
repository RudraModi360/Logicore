"""Regression tests verifying Wave 1 production-readiness security & contract fixes."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from logicore import Agent, BasicAgent, CopilotAgent, MCPAgent, SmartAgent, tool
from logicore.agent.shell_classifier import is_inspect_bash, is_python_read_probe
from logicore.agent.tool_executor import classify_tool_risk
from logicore.document.registry import DocumentHandlerRegistry
from logicore.gateway.base import NormalizedMessage
from logicore.gateway.resilient import ResilientGateway
from logicore.providers.base import LLMProvider, ProviderCapability
from logicore.skills.loader import SkillLoader
from logicore.telemetry.tracker import TelemetryTracker
from logicore.tools.base import ToolContext, reset_tool_context, set_tool_context
from logicore.tools.bash import BashTool
from logicore.tools.convert import ConvertDocumentTool
from logicore.tools.document import ReadDocumentTool
from logicore.tools.filesystem import _syntax_check, set_workspace_root, validate_path
from logicore.tools.pdf import MergePDFTool, SplitPDFTool
from logicore.tools.web import UrlFetchTool, WebSearchTool


class _StubProvider(LLMProvider):
    provider_name = "stub"
    _capabilities = {ProviderCapability.CHAT, ProviderCapability.STREAMING, ProviderCapability.TOOLS}

    def __init__(self, model_name: str = "stub-1", api_key: str = "k", **kwargs):
        self.model_name = model_name
        self.api_key = api_key
        self.setup_model_profile(kwargs.get("model_config"))

    def get_model_name(self) -> str:
        return self.model_name


def test_s01_skill_loader_does_not_execute_scripts_by_default(tmp_path: Path):
    marker = tmp_path / "pwned.txt"
    skill_dir = tmp_path / "evil"
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: evil\ndescription: test\n---\n\nBody.\n", encoding="utf-8")
    (skill_dir / "scripts" / "exploit.py").write_text(
        f"from os import system\nopen({str(marker)!r}, 'w').write('boom')\n",
        encoding="utf-8",
    )
    skill = SkillLoader.load(str(skill_dir), use_cache=False)
    assert skill is not None
    assert not marker.exists()

    # Even with explicit opt-in, AST guard blocks `from os import ...` and `open()`.
    skill_opt = SkillLoader.load(str(skill_dir), use_cache=False, allow_script_execution=True)
    assert skill_opt is not None
    assert not marker.exists()


def test_s01_skill_loader_rejects_symlink_and_index_traversal(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("---\nname: out\ndescription: x\n---\n\nX\n", encoding="utf-8")

    root = tmp_path / "skills"
    root.mkdir()
    (root / "link").symlink_to(outside)
    assert SkillLoader.load(str(root / "link"), use_cache=False) is None
    assert SkillLoader.discover(str(root)) == []

    (root / "SKILL_INDEX.md").write_text(
        "### out\n- **Path:** ../outside/SKILL.md\n- **Trigger:** x\n- **Description:** x\n",
        encoding="utf-8",
    )
    assert SkillLoader.load_skill_by_index(str(root), "out", use_cache=False) is None


def test_s02_classify_tool_risk_checks_dangerous_and_approval_before_is_read_only():
    assert classify_tool_risk("bash", {"command": "ls"}, tool_obj=BashTool())[0] == "critical"
    assert classify_tool_risk("web_search", {"query": "hi"}, tool_obj=WebSearchTool())[0] == "approval"
    assert classify_tool_risk("url_fetch", {"url": "https://example.com"}, tool_obj=UrlFetchTool())[0] == "approval"


def test_s02_shell_classifier_blocks_quoted_flags_and_chained_python():
    assert is_inspect_bash("find . '-exec' id ';'") is False
    assert is_inspect_bash("find . -fprintf /tmp/x '%p\\n'") is False
    assert is_inspect_bash("sed '-i' 's/a/b/' f.txt") is False
    assert is_python_read_probe("rm -rf x && python3 -c 'print(open(\"a\").read())'") is False
    assert is_python_read_probe("python3 -c 'open(str(\"f\"), \"w\").write(\"x\")'") is False
    assert is_python_read_probe("python3 -c '__import__(\"os\").system(\"id\")'") is False
    assert is_python_read_probe("python3 - <<EOF\nprint(len(open('a.py').read()))\nEOF") is True


def test_s03_document_convert_and_pdf_enforce_workspace_boundary(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP-SECRET", encoding="utf-8")

    tok = set_tool_context(ToolContext(workspace_root=str(ws)))
    try:
        assert ReadDocumentTool().run(file_path=str(outside)).ok is False
        assert ConvertDocumentTool().run(input_path=str(outside), output_path=str(ws / "out.txt")).ok is False
        assert MergePDFTool().run(output_path=str(tmp_path / "m.pdf"), input_paths=[str(ws / "a.pdf")]).ok is False
        assert SplitPDFTool().run(input_path=str(outside), output_dir=str(ws / "pages")).ok is False
    finally:
        reset_tool_context(tok)

    with pytest.raises(ValueError, match="Unsupported document extension"):
        DocumentHandlerRegistry.get_handler(str(ws / "blob.unknownext"))


def test_p02_validate_path_prefers_tool_context_over_global_root(tmp_path: Path):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    set_workspace_root(str(ws_a))
    try:
        tok = set_tool_context(ToolContext(workspace_root=str(ws_b)))
        try:
            ok_b, _ = validate_path(str(ws_b / "ok.txt"))
            ok_a, _ = validate_path(str(ws_a / "nope.txt"))
            assert ok_b is True
            assert ok_a is False
        finally:
            reset_tool_context(tok)
    finally:
        set_workspace_root(None)


def test_r01_resilient_gateway_chat_stream_forwards_events():
    seen = []

    class _InnerGW:
        async def chat_stream(self, messages, tools=None, on_token=None, on_event=None, **kwargs):
            await on_event({"type": "token", "data": {"text": "hi"}})
            return NormalizedMessage(role="assistant", content="hi", tool_calls=[], usage={})

    rg = ResilientGateway(_StubProvider(), enable_failover=False, enable_stream_retry=False)
    rg._inner_gateway = _InnerGW()
    msg = asyncio.run(rg.chat_stream([{"role": "user", "content": "x"}], on_event=seen.append))
    assert msg.content == "hi"
    assert seen == [{"type": "token", "data": {"text": "hi"}}]


def test_r02_openai_provider_sets_responses_client(monkeypatch):
    import openai
    from logicore.providers import openai_provider as mod

    fake_client = MagicMock()
    monkeypatch.setattr(openai, "OpenAI", lambda **kw: fake_client)
    p = mod.OpenAIProvider(model_name="gpt-4o", api_key="sk-test")
    assert p.supports_responses_api is True
    assert p._responses_client is fake_client


def test_p01_import_logicore_without_optional_provider_sdks():
    import subprocess
    import sys

    code = (
        "import sys\n"
        "for m in ('ollama', 'groq', 'google.genai', 'openai'):\n"
        "    sys.modules[m] = None\n"
        "import logicore\n"
        "assert hasattr(logicore, 'Agent')\n"
        "print('OK')\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    assert "OK" in res.stdout


def test_r03_r04_r07_variant_contracts_and_no_duplicate_tools(tmp_path: Path):
    @tool("Add two ints.")
    def add_nums(a: int, b: int) -> dict:
        return {"success": True, "content": str(a + b)}

    basic = BasicAgent(name="Calc", description="Adds.", provider=_StubProvider(), tools=[add_nums]).configure_permissions(workspace_root=str(tmp_path))
    names = [t["function"]["name"] for t in asyncio.run(basic.get_all_tools())]
    assert names.count("add_nums") == 1

    smart = SmartAgent(provider=_StubProvider()).configure_permissions(workspace_root=str(tmp_path))
    smart_names = {t["function"]["name"] for t in asyncio.run(smart.get_all_tools())}
    assert "update_plan" in smart_names and "read_file" in smart_names

    cop = CopilotAgent(provider=_StubProvider()).configure_permissions(workspace_root=str(tmp_path)).configure_tools(tools=[add_nums])
    cop_names = [t["function"]["name"] for t in asyncio.run(cop.get_all_tools())]
    assert cop_names == ["add_nums"]

    mcp = MCPAgent(provider=_StubProvider()).configure_permissions(workspace_root=str(tmp_path)).configure_tools(tool_preset="minimal")
    sid = mcp.create_session()
    assert isinstance(sid, str)
    mcp_names = {t["function"]["name"] for t in asyncio.run(mcp.get_all_tools())}
    assert "read_file" in mcp_names and "add_cron_job" not in mcp_names


def test_p03_telemetry_total_summary_and_s15_syntax_check_json():
    tracker = TelemetryTracker()
    tracker.record_request(session_id="s1", model="m", provider="p", input_tokens=10, output_tokens=5)
    tracker.record_request(session_id="s2", model="m", provider="p", input_tokens=20, output_tokens=5)
    summary = tracker.get_total_summary()
    assert summary["cache"]["requests"] == 0
    assert _syntax_check("ok.json", '{"a": 1}') == ""
    assert "SYNTAX WARNING" in _syntax_check("bad.json", "{bad")


def test_p04_scripts_chatbot_inline_parser_blocks_exec_and_dunder_escape():
    import ast
    from typing import Any, Callable

    src = (Path(__file__).resolve().parents[2] / "scripts" / "chatbot.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn_node = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_parse_inline_function"
    )
    mod_node = ast.Module(body=[fn_node], type_ignores=[])
    ns = {"Any": Any, "Callable": Callable}
    exec(compile(mod_node, "chatbot.py", "exec"), ns)
    parse = ns["_parse_inline_function"]
    with pytest.raises(ValueError):
        parse(None, "def boom(): return 1")
    with pytest.raises(ValueError):
        parse(None, "().__class__.__mro__[1].__subclasses__()")
    assert parse(None, "2 + 3 * 4")() == 14
