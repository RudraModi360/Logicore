"""Real-world complex/hard user scenarios for Logicore Phase P0.

Exercises server-script hangs (child process tree termination), output-flood
byte-cap termination, BackgroundProcessManager.kill_all deadlock freedom,
model timeout bypass clamping, ToolExecutor hung custom tool hard-cap timeout,
non-blocking async OpenAIGateway.chat(), and mixed-risk unannotated tool suites.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
import time
from types import SimpleNamespace as NS

from logicore.agent.tool_executor import ApprovalDecision, ToolExecutor, classify_tool_risk
from logicore.gateway.openai_gateway import OpenAIGateway
from logicore.tools.execution import (
    BackgroundProcessManager,
    MAX_BASH_TIMEOUT,
    _BashEngine,
    _stream_subprocess,
)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def test_complex_server_script_timeout_kills_entire_process_tree():
    """A script that spawns a child HTTP/sleep server must terminate both parent and child."""
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as tf:
        pid_file = tf.name
    try:
        script = (
            "import subprocess, sys, time; "
            f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"open({pid_file!r}, 'w').write(str(p.pid)); "
            "time.sleep(60)"
        )
        t0 = time.monotonic()
        _rc, _out, _err, timed_out, _trunc = _stream_subprocess(
            [sys.executable, "-u", "-c", script],
            cwd=tempfile.gettempdir(),
            timeout=2,
        )
        elapsed = time.monotonic() - t0
        assert timed_out is True
        assert elapsed < 8.0, f"timeout took too long: {elapsed:.2f}s"

        child_pid = int(open(pid_file).read().strip())
        # Give OS a moment to reap
        for _ in range(20):
            if not _pid_alive(child_pid):
                break
            time.sleep(0.1)
        assert not _pid_alive(child_pid), f"descendant server PID {child_pid} leaked after timeout!"
    finally:
        try:
            if os.path.exists(pid_file):
                raw = open(pid_file).read().strip()
                if raw.isdigit() and _pid_alive(int(raw)):
                    os.kill(int(raw), signal.SIGKILL)
                os.remove(pid_file)
        except Exception:
            pass


def test_complex_bash_output_flood_hits_byte_cap_and_terminates():
    flood = [sys.executable, "-u", "-c", "print('A' * 4096, flush=True)\n" * 500]
    _rc, out, _err, timed_out, truncated = _stream_subprocess(
        flood, cwd=tempfile.gettempdir(), timeout=10, max_output_bytes=32768
    )
    assert timed_out is False
    assert truncated is True
    assert len(out.encode("utf-8")) <= 32768


def test_complex_bash_engine_clamps_timeout_and_suggests_background():
    engine = _BashEngine()
    res = engine.run(
        f"{sys.executable} -c \"import time; time.sleep(30)\"",
        timeout=2,
    )
    assert res["success"] is False
    assert res.meta["timed_out"] is True
    assert "background=True" in res["error"]

    # Hard cap clamp check (no actual hang — quick exit verifying metadata)
    fast = engine.run("echo clamped", timeout=999999)
    assert fast["success"] is True
    assert fast.meta["timeout"] == MAX_BASH_TIMEOUT


def test_complex_background_manager_kill_all_does_not_deadlock():
    mgr = BackgroundProcessManager()
    proc_id = mgr.start_process(
        [sys.executable, "-u", "-c", "import time; time.sleep(60)"],
        cwd=tempfile.gettempdir(),
        shell="bash",
    )
    assert not proc_id.startswith("error:")
    info = mgr.get_process_info(proc_id)
    assert info["status"] == "running"
    killed = mgr.kill_all()
    assert killed == 1
    assert mgr.get_process_info(proc_id)["status"] in ("killed", "stopped")


def test_complex_tool_executor_times_out_hung_custom_sync_and_async_tools():
    executor = ToolExecutor(default_tool_timeout=1.0, max_tool_timeout=2.0)
    executor.set_auto_approve(True)

    async def hung_async():
        await asyncio.sleep(10)
        return {"success": True, "content": "late"}

    def hung_sync():
        time.sleep(10)
        return {"success": True, "content": "late"}

    executor.register_custom_tool("hung_async", hung_async)
    executor.register_custom_tool("hung_sync", hung_sync)

    t0 = time.monotonic()
    r_async = asyncio.run(executor.execute("hung_async", {}, session_id="t1"))
    assert r_async["success"] is False
    assert r_async["meta"]["timed_out"] is True
    assert (time.monotonic() - t0) < 4.0

    t1 = time.monotonic()
    r_sync = asyncio.run(executor.execute("hung_sync", {}, session_id="t2"))
    assert r_sync["success"] is False
    assert r_sync["meta"]["timed_out"] is True
    assert (time.monotonic() - t1) < 4.0


def test_complex_openai_chat_does_not_block_event_loop():
    class SlowCompletions:
        def create(self, **kw):
            time.sleep(0.3)
            msg = NS(role="assistant", content="done", tool_calls=None, reasoning_content=None)
            return NS(choices=[NS(message=msg, finish_reason="stop")], usage=None)

    provider = NS(
        provider_name="custom",
        model_name="m",
        endpoint="http://localhost:8000/v1",
        client=NS(chat=NS(completions=SlowCompletions())),
        _is_ollama=False,
        debug=False,
    )
    gw = OpenAIGateway(provider)

    async def run_concurrent():
        ticks = 0

        async def ticker():
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.04)
                ticks += 1

        resp, _ = await asyncio.gather(
            gw.chat([{"role": "user", "content": "hi"}]),
            ticker(),
        )
        assert resp.content == "done"
        assert ticks >= 3, f"event loop appeared blocked (ticks={ticks})"

    asyncio.run(run_concurrent())


def test_complex_risk_classifier_matrix():
    assert classify_tool_risk("fetch_invoice_summary", description="Read invoice totals")[0] == "approval"
    assert classify_tool_risk("get_invoice_summary", description="Read invoice totals")[0] == "safe"
    assert classify_tool_risk("mystery_widget")[0] == "approval"  # ambiguous fails closed
    assert classify_tool_risk("deploy_production", description="Push release")[0] == "critical"
    assert classify_tool_risk("send_slack_message", description="Post to channel")[0] == "approval"
    assert classify_tool_risk("run_sql_migration", description="Execute SQL")[0] == "critical"
    # Explicit override always wins over heuristic name
    assert classify_tool_risk("get_anything", explicit_is_destructive=True)[0] == "critical"
    assert classify_tool_risk("custom_action", explicit_is_read_only=True)[0] == "safe"


def test_complex_single_quote_cwd_does_not_break_bash_engine():
    with tempfile.TemporaryDirectory(prefix="logicore'quote_") as d:
        engine = _BashEngine()
        res = engine.run("echo ok_in_quoted_cwd", working_directory=d, timeout=10)
        assert res["success"] is True
        assert "ok_in_quoted_cwd" in res["content"]
