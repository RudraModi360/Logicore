"""P4 Beginner tests: prompt diet, modular templates, runtime OS block, filesystem fidelity, bash hardening & tool flags."""

from __future__ import annotations

import json
import os
import platform
from unittest.mock import patch

import pytest

from logicore.config.prompts import (
    PROMPT_TEMPLATES,
    build_modular_prompt,
    build_runtime_env_block,
    get_copilot_prompt,
    get_engineer_prompt,
    get_mcp_prompt,
    get_smart_agent_solo_prompt,
    get_system_prompt,
)
from logicore.config.prompt_builder import build_system_prompt
from logicore.tools.bash import BashTool, validate_command
from logicore.tools.datetime import DateTimeTool
from logicore.tools.document import ReadDocumentTool
from logicore.tools.execution import _BashEngine, _is_benign_exit1, _validate_host_safety
from logicore.tools.filesystem import (
    DeleteFileTool,
    EditFileTool,
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
    SearchTextTool,
    WriteFileTool,
    set_workspace_root,
)
from logicore.tools.media import MediaSearchTool
from logicore.tools.memory import ReadHistoryTool, SearchHistoryTool
from logicore.tools.registry import ToolRegistry
from logicore.tools.skill_loader import LoadSkillTool
from logicore.tools.web import ImageSearchTool, UrlFetchTool, WebSearchTool


class TestPromptDietAndTemplates:
    def test_default_prompts_are_lean_and_keep_all_roles(self):
        prompts = {
            "general": get_system_prompt("test-model", role="general"),
            "engineer": get_engineer_prompt("test-model"),
            "copilot": get_copilot_prompt("test-model"),
            "mcp": get_mcp_prompt("test-model"),
            "minimal": get_system_prompt("test-model", role="minimal"),
            "smart_solo": get_smart_agent_solo_prompt("test-model"),
        }
        for name, text in prompts.items():
            assert isinstance(text, str) and len(text) > 100, f"{name} unexpectedly short"
            # Budget target: << 1.5k tokens (~6000 chars); pre-P4 was ~6,500-7,300 tokens!
            assert len(text) < 4500, f"{name} too bloated: {len(text)} chars"
        # Minimal prompt stays ultra compact
        assert len(prompts["minimal"]) < 1500

    def test_modular_templates_support_specialized_agents(self):
        for tmpl in ("minimal", "default", "general", "engineer", "copilot", "research", "coder", "mcp"):
            assert tmpl in PROMPT_TEMPLATES
            out = build_modular_prompt(tmpl, model_name="gpt-oss-20b")
            assert "gpt-oss-20b" in out
            assert "## Runtime Environment" in out

        rag_prompt = build_modular_prompt(
            "research",
            model_name="gemini-3.1-flash-lite",
            custom_instructions="Cite exact chunk IDs; say 'Not found' if absent.",
        )
        assert "Cite exact chunk IDs" in rag_prompt
        assert len(rag_prompt) < 4000

        sb_prompt = build_system_prompt(
            model_name="m",
            role="coder",
            tools=[{"function": {"name": "edit_file"}}, {"function": {"name": "write_file_chunked"}}],
            custom_instructions="Prefer small typed diffs.",
        )
        assert "edit_file" in sb_prompt
        assert "write_file_chunked" in sb_prompt
        assert "Prefer small typed diffs." in sb_prompt
        assert "file_edit" not in sb_prompt and "file_write" not in sb_prompt

    @pytest.mark.parametrize(
        "sys_name,expected_marker",
        [
            ("Windows", "PowerShell"),
            ("Darwin", "BSD userland"),
            ("Linux", "GNU/POSIX userland"),
        ],
    )
    def test_runtime_env_block_adapts_dynamically(self, sys_name, expected_marker):
        with patch.object(platform, "system", return_value=sys_name):
            block = build_runtime_env_block(workspace_root="/ws")
        assert expected_marker in block
        assert "/ws" in block

    def test_static_core_rules_have_no_os_hardcoding(self):
        from logicore.config.prompts import CORE_BEHAVIOR_RULES
        for forbidden in ("On Windows, use PowerShell", "BSD awk", "/home/user", "inspect_preview"):
            assert forbidden not in CORE_BEHAVIOR_RULES


class TestFilesystemFidelity:
    def test_read_write_append_and_meta(self, tmp_path):
        set_workspace_root(str(tmp_path))
        try:
            target = str(tmp_path / "notes.txt")
            wf = WriteFileTool()
            rf = ReadFileTool()
            res1 = wf.run(file_path=target, content="line1\nline2\n")
            assert res1.ok and res1.meta["version"] and not res1.meta["appended"]

            # Negative: write without overwrite/append fails cleanly
            res_dup = wf.run(file_path=target, content="nope\n")
            assert not res_dup.ok and "overwrite" in res_dup.text.lower()

            # Append works atomically and preserves metadata
            res_app = wf.run(file_path=target, content="line3\n", append=True)
            assert res_app.ok and res_app.meta["appended"]

            # Read with offset/limit aliases and start_char
            res_read = rf.run(file_path=target, offset=2, limit=2, start_char=1)
            assert res_read.ok
            assert res_read.text == "ine2\nine3"
            assert res_read.meta["range"] == [2, 3]
            assert res_read.meta["total_lines"] == 3
        finally:
            set_workspace_root(None)

    def test_edit_file_preserves_crlf_bom_and_handles_prefixes_and_relaxed_ws(self, tmp_path):
        set_workspace_root(str(tmp_path))
        try:
            p = tmp_path / "win.py"
            raw = b"\xef\xbb\xbfdef greet():   \r\n    return 'hi'\r\n"
            p.write_bytes(raw)
            ef = EditFileTool()

            # Negative: edit before read is rejected
            from logicore.tools.filesystem import global_read_files_tracker
            global_read_files_tracker.discard(os.path.abspath(str(p)))
            res_no_read = ef.run(file_path=str(p), old_text="return 'hi'", new_text="return 'hello'")
            assert not res_no_read.ok and "read" in res_no_read.text.lower()

            assert ReadFileTool().run(file_path=str(p)).ok

            # Line-number prefix + trailing whitespace relaxed match
            res_ok = ef.run(
                file_path=str(p),
                old_text="1| def greet():\n2|     return 'hi'",
                new_text="def greet():\n    return 'hello'",
            )
            assert res_ok.ok, res_ok.text
            assert res_ok.meta["edit_span"][0] == 1
            out_bytes = p.read_bytes()
            assert out_bytes.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM lost"
            assert b"\r\n" in out_bytes, "CRLF lost"
            assert b"hello" in out_bytes

            # Negative: unmatched text includes closest-line hint
            res_miss = ef.run(file_path=str(p), old_text="return 'hellx'", new_text="return 'bye'")
            assert not res_miss.ok and "Closest line" in res_miss.text

            # Negative: binary file refused
            bp = tmp_path / "blob.bin"
            bp.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            assert not ReadFileTool().run(file_path=str(bp)).ok
        finally:
            set_workspace_root(None)

    def test_edit_file_rejects_ambiguous_match(self, tmp_path):
        set_workspace_root(str(tmp_path))
        try:
            p = tmp_path / "dup.txt"
            p.write_text("item = 1\nother = 2\nitem = 1\n", encoding="utf-8")
            assert ReadFileTool().run(file_path=str(p)).ok
            res = EditFileTool().run(file_path=str(p), old_text="item = 1", new_text="item = 9")
            assert not res.ok and "matches 2 places" in res.text
            res_all = EditFileTool().run(
                file_path=str(p), old_text="item = 1", new_text="item = 9", replace_all=True
            )
            assert res_all.ok and p.read_text(encoding="utf-8").count("item = 9") == 2
        finally:
            set_workspace_root(None)


class TestBashHardeningAndToolFlags:
    def test_bash_clean_header_and_benign_exit1(self, tmp_path):
        eng = _BashEngine()
        res_ok = eng.run(command="echo hello-p4", working_directory=str(tmp_path))
        assert res_ok.ok and res_ok.text.startswith("[bash exit 0 |") and "hello-p4" in res_ok.text

        # Benign exit 1: grep with zero matches
        res_grep = eng.run(command="echo abc | grep zzz_no_match", working_directory=str(tmp_path))
        assert res_grep.ok
        assert res_grep.meta["benign_exit1"] is True
        assert res_grep.meta["outcome"] == "done-negative"
        assert "no matches/diff" in res_grep.text

        # Negative: earlier benign grep MUST NOT mask later script failure
        assert not _is_benign_exit1("grep foo bar && python3 fail.py", 1, False, False, "boom")
        # Negative: hard error NOT benign
        assert not _is_benign_exit1("grep foo missing.txt", 1, False, False, "grep: missing.txt: No such file or directory")
        # PowerShell / cmd benign exit 1 equivalents
        assert _is_benign_exit1("Select-String -Pattern foo notes.txt", 1, False, False, "")
        assert _is_benign_exit1("findstr foo notes.txt", 1, False, False, "")

    def test_bash_host_scan_bad_cd_and_at_guard(self):
        assert _validate_host_safety("find / -name secret") is not None
        assert _validate_host_safety("ls /System") is not None
        assert _validate_host_safety("cd /home/user && ls") is not None
        assert _validate_host_safety("cd /") is not None
        assert _validate_host_safety("echo safe") is None
        # `at` blocked at command position, NOT inside words like "cat" or "format"
        assert validate_command("at now + 1 minute") is not None
        assert validate_command("echo foo; at 12:00") is not None
        assert validate_command("cat README.md") is None

    def test_registry_has_p4_tools_and_accurate_safety_flags(self):
        reg = ToolRegistry(preset="smart")
        for name in ("write_file_chunked", "update_plan", "mark_milestone", "save_note", "search_history", "read_history"):
            assert reg.has_tool(name), f"Missing {name} in smart preset"

        for ro_tool in (
            ReadFileTool(), ListFilesTool(), SearchFilesTool(), SearchTextTool(),
            WebSearchTool(), UrlFetchTool(), ImageSearchTool(), ReadDocumentTool(),
            MediaSearchTool(), DateTimeTool(), SearchHistoryTool(), ReadHistoryTool(),
            LoadSkillTool(),
        ):
            assert ro_tool.is_read_only() is True, ro_tool.name
            assert ro_tool.is_concurrency_safe() is True, ro_tool.name

        assert DeleteFileTool().is_destructive() is True
        bt = BashTool()
        assert bt.is_read_only({"command": "ls -la"}) is True
        assert bt.is_concurrency_safe({"command": "ls -la"}) is True
        assert bt.is_read_only({"command": "rm foo.txt"}) is False
        assert bt.is_concurrency_safe({"command": "rm foo.txt"}) is False
