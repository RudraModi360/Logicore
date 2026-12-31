import logging
logger = logging.getLogger(__name__)
import subprocess
import os
import sys
import platform
import re
import signal
import tempfile
import threading
import time
import queue
from typing import Literal, Optional, Dict, List, Any
from pydantic import BaseModel, Field
from .base import BaseTool, ToolResult, child_process_env
from .bash import validate_command
from logicore.stream.events import StreamEvent, StreamEventType, get_current_emitter


DEFAULT_BASH_TIMEOUT = max(1, int(os.environ.get("LOGICORE_BASH_TIMEOUT", "30") or 30))
MAX_BASH_TIMEOUT = max(DEFAULT_BASH_TIMEOUT, int(os.environ.get("LOGICORE_BASH_TIMEOUT_MAX", "300") or 300))
MAX_BASH_OUTPUT_BYTES = max(1024, int(os.environ.get("LOGICORE_BASH_MAX_OUTPUT_BYTES", "1000000") or 1000000))


def _terminate_process_tree(process: subprocess.Popen, grace_seconds: float = 0.5) -> None:
    """Terminate a process AND all its descendants cleanly on Windows, macOS, and Linux."""
    if process is None or process.poll() is not None:
        return
    if platform.system().lower() == "windows":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except Exception:
            try:
                process.kill()
            except Exception:
                logger.debug("Ignored exception in logicore/tools/execution.py:%d", 39, exc_info=True)
        return
    # POSIX: kill the entire process group created via start_new_session=True
    try:
        pgid = os.getpgid(process.pid)
        os.killpg(pgid, signal.SIGTERM)
        deadline = time.monotonic() + grace_seconds
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return
            time.sleep(0.05)
        os.killpg(pgid, signal.SIGKILL)
    except Exception:
        try:
            process.kill()
        except Exception:
            logger.debug("Ignored exception in logicore/tools/execution.py:%d", 55, exc_info=True)


def _trim_incomplete_utf8(data: bytes) -> bytes:
    """Drop an incomplete trailing UTF-8 sequence created by byte-cap truncation."""
    if not data:
        return data
    tail = data[-4:]
    for drop in range(1, min(4, len(tail) + 1)):
        byte = tail[-drop]
        if (byte & 0xC0) == 0xC0:
            expected = 4 if (byte & 0xF8) == 0xF0 else (3 if (byte & 0xF0) == 0xE0 else 2)
            if drop < expected:
                return data[:-drop]
            return data
        if (byte & 0x80) == 0:
            return data
    return data


# --- Background Process Manager ---

class BackgroundProcessManager:
    """
    Manages background processes spawned by the agent.
    
    Features:
    - Start processes in background mode
    - Capture stdout/stderr output in real-time
    - View logs/output for any background process
    - Kill processes by ID
    - List all running processes
    """
    
    def __init__(self):
        self._processes: Dict[str, subprocess.Popen] = {}
        self._process_info: Dict[str, Dict[str, Any]] = {}
        self._output_buffers: Dict[str, Dict[str, queue.Queue]] = {}
        self._output_logs: Dict[str, Dict[str, List[str]]] = {}
        self._reader_threads: Dict[str, Dict[str, threading.Thread]] = {}
        self._lock = threading.Lock()
        self._counter = 0
        self._max_log_lines = 1000  # Max lines to keep per stream (stdout/stderr)
    
    def _reader_thread(self, proc_id: str, stream_name: str, stream):
        """Background thread to read output from a process stream."""
        try:
            for line in iter(stream.readline, b''):
                if not line:
                    break
                decoded_line = line.decode('utf-8', errors='replace').rstrip('\n\r')
                
                with self._lock:
                    if proc_id in self._output_logs:
                        self._output_logs[proc_id][stream_name].append(decoded_line)
                        # Trim if too many lines
                        if len(self._output_logs[proc_id][stream_name]) > self._max_log_lines:
                            self._output_logs[proc_id][stream_name] = \
                                self._output_logs[proc_id][stream_name][-self._max_log_lines:]
                    
                    # Also put in queue for real-time consumers
                    if proc_id in self._output_buffers and stream_name in self._output_buffers[proc_id]:
                        try:
                            self._output_buffers[proc_id][stream_name].put_nowait(decoded_line)
                        except queue.Full:
                            logger.debug("Ignored exception in logicore/tools/execution.py:%d", 120, exc_info=True)
        except Exception:
            logger.debug("Ignored exception in logicore/tools/execution.py:%d", 122, exc_info=True)
        finally:
            try:
                stream.close()
            except Exception:
                logger.debug("Ignored exception in logicore/tools/execution.py:%d", 127, exc_info=True)
    
    def start_process(self, cmd_list: List[str], cwd: str = None, shell: str = "powershell") -> str:
        """
        Start a process in background and return its ID.
        
        Args:
            cmd_list: Command to execute
            cwd: Working directory
            shell: Shell type used
            
        Returns:
            Process ID string (e.g., "bg_1_1234567890")
        """
        with self._lock:
            self._counter += 1
            proc_id = f"bg_{self._counter}_{int(time.time())}"
        
        try:
            # Start process with CREATE_NEW_PROCESS_GROUP on Windows for proper background execution
            creation_flags = 0
            if platform.system().lower() == 'windows':
                creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            
            process = subprocess.Popen(
                cmd_list,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=child_process_env(),
                creationflags=creation_flags if platform.system().lower() == 'windows' else 0,
                start_new_session=platform.system().lower() != 'windows'
            )
            
            with self._lock:
                self._processes[proc_id] = process
                self._process_info[proc_id] = {
                    "pid": process.pid,
                    "command": " ".join(cmd_list) if isinstance(cmd_list, list) else cmd_list,
                    "cwd": cwd,
                    "shell": shell,
                    "started_at": time.time(),
                    "status": "running"
                }
                # Initialize output buffers
                self._output_buffers[proc_id] = {
                    "stdout": queue.Queue(maxsize=10000),
                    "stderr": queue.Queue(maxsize=10000)
                }
                self._output_logs[proc_id] = {
                    "stdout": [],
                    "stderr": []
                }
            
            # Start reader threads for stdout and stderr
            stdout_thread = threading.Thread(
                target=self._reader_thread,
                args=(proc_id, "stdout", process.stdout),
                daemon=True
            )
            stderr_thread = threading.Thread(
                target=self._reader_thread,
                args=(proc_id, "stderr", process.stderr),
                daemon=True
            )
            
            with self._lock:
                self._reader_threads[proc_id] = {
                    "stdout": stdout_thread,
                    "stderr": stderr_thread
                }
            
            stdout_thread.start()
            stderr_thread.start()
            
            return proc_id
            
        except Exception as e:
            return f"error: Failed to start process: {e}"
    
    def get_process(self, proc_id: str) -> subprocess.Popen:
        """Get a background process by ID."""
        with self._lock:
            return self._processes.get(proc_id)
    
    def get_process_info(self, proc_id: str) -> Dict[str, Any]:
        """Get process info by ID."""
        with self._lock:
            info = self._process_info.get(proc_id, {}).copy()
            if proc_id in self._processes:
                process = self._processes[proc_id]
                poll = process.poll()
                if poll is not None:
                    info["status"] = "stopped"
                    info["exit_code"] = poll
                else:
                    info["status"] = "running"
            return info
    
    def get_process_output(self, proc_id: str, stream: str = "both", last_n_lines: int = 50) -> Dict[str, Any]:
        """
        Get output from a background process.
        
        Args:
            proc_id: Process ID
            stream: Which stream to get - "stdout", "stderr", or "both"
            last_n_lines: Number of recent lines to return (0 = all)
            
        Returns:
            Dict with stdout/stderr lines and metadata
        """
        with self._lock:
            if proc_id not in self._output_logs:
                return {"error": f"Process {proc_id} not found"}
            
            info = self._process_info.get(proc_id, {}).copy()
            logs = self._output_logs.get(proc_id, {})
            
            result = {
                "process_id": proc_id,
                "command": info.get("command", "unknown"),
                "status": info.get("status", "unknown"),
                "pid": info.get("pid", "unknown")
            }
            
            if stream in ("stdout", "both"):
                stdout_lines = logs.get("stdout", [])
                if last_n_lines > 0:
                    stdout_lines = stdout_lines[-last_n_lines:]
                result["stdout"] = stdout_lines
                result["stdout_line_count"] = len(logs.get("stdout", []))
            
            if stream in ("stderr", "both"):
                stderr_lines = logs.get("stderr", [])
                if last_n_lines > 0:
                    stderr_lines = stderr_lines[-last_n_lines:]
                result["stderr"] = stderr_lines
                result["stderr_line_count"] = len(logs.get("stderr", []))
            
            return result
    
    def get_live_output(self, proc_id: str, stream: str = "stdout", timeout: float = 1.0) -> Optional[str]:
        """
        Get real-time output from a running process (non-blocking with timeout).
        
        Args:
            proc_id: Process ID
            stream: "stdout" or "stderr"
            timeout: Max seconds to wait for output
            
        Returns:
            Line of output or None if no output available
        """
        with self._lock:
            if proc_id not in self._output_buffers:
                return None
            
            buf = self._output_buffers[proc_id].get(stream)
            if buf is None:
                return None
        
        try:
            return buf.get(timeout=timeout)
        except queue.Empty:
            return None
    
    def tail_output(self, proc_id: str, lines: int = 20) -> str:
        """
        Get the last N lines of combined output (like Unix tail).
        
        Args:
            proc_id: Process ID
            lines: Number of lines to return
            
        Returns:
            Formatted string with recent output
        """
        output = self.get_process_output(proc_id, stream="both", last_n_lines=0)
        if "error" in output:
            return output["error"]
        
        stdout = output.get("stdout", [])
        stderr = output.get("stderr", [])
        
        # Interleave and take last N lines
        combined = []
        for s_line in stdout:
            combined.append(f"[stdout] {s_line}")
        for s_line in stderr:
            combined.append(f"[stderr] {s_line}")
        
        recent = combined[-lines:] if len(combined) > lines else combined
        
        status = output.get("status", "unknown")
        cmd = output.get("command", "unknown")
        
        header = f"=== Process {proc_id} | Status: {status} ==="
        cmd_line = f"Command: {cmd}"
        separator = "=" * 50
        
        if not recent:
            return f"{header}\n{cmd_line}\n{separator}\n(No output yet)"
        
        return f"{header}\n{cmd_line}\n{separator}\n" + "\n".join(recent)
    
    def list_processes(self) -> List[Dict[str, Any]]:
        """List all tracked background processes."""
        with self._lock:
            result = []
            for proc_id, info in self._process_info.items():
                process = self._processes.get(proc_id)
                if process:
                    poll = process.poll()
                    if poll is not None:
                        info["status"] = "stopped"
                        info["exit_code"] = poll
                    else:
                        info["status"] = "running"
                # Add output line counts
                logs = self._output_logs.get(proc_id, {})
                info_copy = info.copy()
                info_copy["stdout_lines"] = len(logs.get("stdout", []))
                info_copy["stderr_lines"] = len(logs.get("stderr", []))
                result.append({"id": proc_id, **info_copy})
            return result
    
    def kill_process(self, proc_id: str) -> bool:
        """Kill a background process (and its descendant tree) by ID."""
        with self._lock:
            process = self._processes.get(proc_id)
        if not process:
            return False
        try:
            _terminate_process_tree(process)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except Exception:
                    logger.debug("Ignored exception in logicore/tools/execution.py:%d", 367, exc_info=True)
            with self._lock:
                if proc_id in self._process_info:
                    self._process_info[proc_id]["status"] = "killed"
            return True
        except Exception:
            return False
    
    def kill_all(self) -> int:
        """Kill all background processes. Returns count of killed processes."""
        killed = 0
        with self._lock:
            proc_ids = list(self._processes.keys())
        for proc_id in proc_ids:
            if self.kill_process(proc_id):
                killed += 1
        return killed
    
    def cleanup(self):
        """Cleanup all processes."""
        self.kill_all()
        with self._lock:
            self._processes.clear()
            self._process_info.clear()
            self._output_buffers.clear()
            self._output_logs.clear()
            self._reader_threads.clear()


# Global process manager instance
background_manager = BackgroundProcessManager()


# --- Helpers ---

def _detect_host_os() -> str:
    """Detect the host operating system."""
    return platform.system().lower()  # 'windows', 'linux', 'darwin'


def _get_default_shell() -> str:
    """Get the default shell for the current OS."""
    os_name = _detect_host_os()
    if os_name == 'windows':
        return 'powershell'
    return 'bash'


# --- Command Translation for Cross-OS Compatibility ---

def _translate_command_to_powershell(command: str) -> str:
    """
    Translate common Unix/Linux commands to PowerShell equivalents.
    This helps when LLM models generate Unix-style commands on Windows.
    
    Args:
        command: The original command string
        
    Returns:
        Translated command for PowerShell, or original if no translation needed
    """
    cmd = command.strip()
    
    # Direct command translations (order matters - check longer patterns first)
    translations = [
        # mkdir -p <path> → New-Item -ItemType Directory -Force -Path <path>
        (r'^mkdir\s+-p\s+["\']?([^"\']+)["\']?\s*$', r'New-Item -ItemType Directory -Force -Path "\1"'),
        (r'^mkdir\s+["\']?([^"\']+)["\']?\s*$', r'New-Item -ItemType Directory -Force -Path "\1"'),
        
        # rm -rf <path> → Remove-Item -Recurse -Force -Path <path>
        (r'^rm\s+-rf\s+["\']?([^"\']+)["\']?\s*$', r'Remove-Item -Recurse -Force -Path "\1"'),
        (r'^rm\s+-r\s+["\']?([^"\']+)["\']?\s*$', r'Remove-Item -Recurse -Force -Path "\1"'),
        (r'^rm\s+["\']?([^"\']+)["\']?\s*$', r'Remove-Item -Force -Path "\1"'),
        
        # cp -r <src> <dst> → Copy-Item -Recurse -Path <src> -Destination <dst>
        (r'^cp\s+-r\s+["\']?([^"\']+)["\']?\s+["\']?([^"\']+)["\']?\s*$', r'Copy-Item -Recurse -Path "\1" -Destination "\2"'),
        (r'^cp\s+["\']?([^"\']+)["\']?\s+["\']?([^"\']+)["\']?\s*$', r'Copy-Item -Path "\1" -Destination "\2"'),
        
        # mv <src> <dst> → Move-Item -Path <src> -Destination <dst>
        (r'^mv\s+["\']?([^"\']+)["\']?\s+["\']?([^"\']+)["\']?\s*$', r'Move-Item -Path "\1" -Destination "\2"'),
        
        # ls → Get-ChildItem
        (r'^ls\s*$', 'Get-ChildItem'),
        (r'^ls\s+["\']?([^"\']+)["\']?\s*$', r'Get-ChildItem -Path "\1"'),
        
        # pwd → Get-Location
        (r'^pwd\s*$', 'Get-Location'),
        
        # cd <path> → Set-Location <path>
        (r'^cd\s+["\']?([^"\']+)["\']?\s*$', r'Set-Location "\1"'),
        (r'^cd\s*$', 'Set-Location ~'),
        
        # cat <file> → Get-Content <file>
        (r'^cat\s+["\']?([^"\']+)["\']?\s*$', r'Get-Content "\1"'),
        
        # touch <file> → New-Item -ItemType File -Path <file> -Force
        (r'^touch\s+["\']?([^"\']+)["\']?\s*$', r'New-Item -ItemType File -Path "\1" -Force'),
        
        # echo <text> > <file> → Set-Content -Path <file> -Value "<text>"
        # This is complex, skip for now
        
        # find <dir> -name <pattern> → Get-ChildItem -Path <dir> -Filter <pattern> -Recurse
        (r'^find\s+["\']?([^"\']+)["\']?\s+-name\s+["\']?([^"\']+)["\']?\s*$', 
         r'Get-ChildItem -Path "\1" -Filter "\2" -Recurse'),
        
        # which <cmd> → Get-Command <cmd>
        (r'^which\s+["\']?([^"\']+)["\']?\s*$', r'Get-Command "\1"'),
        
        # env | grep <pattern> → Get-ChildItem Env: | Where-Object { $_.Name -match "<pattern>" }
        (r'^env\s*\|\s*grep\s+["\']?([^"\']+)["\']?\s*$', 
         r'Get-ChildItem Env: | Where-Object { $_.Name -match "\1" }'),
        
        # df -h → Get-PSDrive | Select-Object Name, Used, Free
        (r'^df\s+-?h?\s*$', 'Get-PSDrive | Select-Object Name, Used, Free'),
        
        # du -sh <path> → (Get-ChildItem -Path <path> -Recurse | Measure-Object -Property Length -Sum).Sum / 1MB
        # Complex, skip
        
        # chmod <mode> <file> → (no direct equivalent, just inform)
        # skip
        
        # ps aux → Get-Process
        (r'^ps\s+aux\s*$', 'Get-Process'),
        (r'^ps\s*$', 'Get-Process'),
        
        # kill <pid> → Stop-Process -Id <pid> -Force
        (r'^kill\s+["\']?(\d+)["\']?\s*$', r'Stop-Process -Id \1 -Force'),
        
        # wget <url> → Invoke-WebRequest -Uri <url> -OutFile <filename>
        # Complex, skip for now
        
        # curl <url> → Invoke-WebRequest -Uri <url>
        (r'^curl\s+["\']?([^"\']+)["\']?\s*$', r'Invoke-WebRequest -Uri "\1"'),
        
        # uname -a → $PSVersionTable
        (r'^uname\s+-?a?\s*$', '$PSVersionTable'),
        
        # whoami → $env:USERNAME
        (r'^whoami\s*$', '$env:USERNAME'),
        
        # date → Get-Date
        (r'^date\s*$', 'Get-Date'),
        
        # clear / cls → Clear-Host
        (r'^clear\s*$', 'Clear-Host'),
        (r'^cls\s*$', 'Clear-Host'),
        
        # grep <pattern> → Select-String -Pattern <pattern>
        (r'^grep\s+["\']?([^"\']+)["\']?\s*$', r'Select-String -Pattern "\1"'),
        
        # wc -l → (Measure-Object -Line).Lines
        (r'^wc\s+-?l?\s*$', '(Measure-Object -Line).Lines'),
        
        # head -n <num> → Select-Object -First <num>
        (r'^head\s+-?n?\s*(\d+)?\s*$', lambda m: f'Select-Object -First {m.group(1) or "10"}'),
        
        # tail -n <num> → Select-Object -Last <num>
        (r'^tail\s+-?n?\s*(\d+)?\s*$', lambda m: f'Select-Object -Last {m.group(1) or "10"}'),
        
        # sort → Sort-Object
        (r'^sort\s*$', 'Sort-Object'),
        
        # uniq → Sort-Object -Unique
        (r'^uniq\s*$', 'Sort-Object -Unique'),
        
        # xargs → ForEach-Object
        # Complex, skip
        
        # awk → ForEach-Object { $_ -split " " | Select-Object <fields> }
        # Complex, skip
        
        # sed → ForEach-Object { $_ -replace "pattern", "replacement" }
        # Complex, skip
        
        # diff → Compare-Object
        (r'^diff\s+["\']?([^"\']+)["\']?\s+["\']?([^"\']+)["\']?\s*$', 
         r'Compare-Object (Get-Content "\1") (Get-Content "\2")'),
        
        # tar -xzf → Expand-Archive
        (r'^tar\s+-?xzf?\s+["\']?([^"\']+)["\']?\s*$', r'Expand-Archive -Path "\1" -DestinationPath "."'),
        
        # zip → Compress-Archive
        (r'^zip\s+-?r?\s+["\']?([^"\']+)["\']?\s+["\']?([^"\']+)["\']?\s*$', 
         r'Compress-Archive -Path "\2" -DestinationPath "\1"'),
        
        # unzip → Expand-Archive
        (r'^unzip\s+["\']?([^"\']+)["\']?\s*$', r'Expand-Archive -Path "\1" -DestinationPath "."'),
    ]
    
    # Handle chained commands with && (convert to PowerShell semicolon)
    if '&&' in cmd:
        parts = cmd.split('&&')
        translated_parts = [_translate_command_to_powershell(p.strip()) for p in parts]
        return '; '.join(translated_parts)
    
    # Handle pipes - translate each part separately
    if '|' in cmd and '||' not in cmd:
        parts = cmd.split('|')
        translated_parts = [_translate_command_to_powershell(p.strip()) for p in parts]
        return ' | '.join(translated_parts)
    
    # Try each translation pattern
    for pattern, replacement in translations:
        match = re.match(pattern, cmd, re.IGNORECASE)
        if match:
            result = re.sub(pattern, replacement, cmd, count=1, flags=re.IGNORECASE)
            return result
    
    # Handle output redirection > - keep as-is (PowerShell supports >)
    
    return cmd


def _translate_command_to_bash(command: str) -> str:
    """
    Translate common PowerShell commands to bash equivalents.
    This helps when LLM models generate PowerShell-style commands on Linux/Mac.
    
    Args:
        command: The original command string
        
    Returns:
        Translated command for bash, or original if no translation needed
    """
    cmd = command.strip()
    
    # PowerShell to bash translations
    translations = [
        # Get-ChildItem → ls
        (r'^Get-ChildItem\s+-Path\s+["\']?([^"\']+)["\']?\s*$', r'ls "\1"'),
        (r'^Get-ChildItem\s*$', 'ls'),
        
        # Get-Content → cat
        (r'^Get-Content\s+["\']?([^"\']+)["\']?\s*$', r'cat "\1"'),
        
        # Set-Location → cd
        (r'^Set-Location\s+["\']?([^"\']+)["\']?\s*$', r'cd "\1"'),
        (r'^Set-Location\s*$', 'cd ~'),
        
        # Get-Location → pwd
        (r'^Get-Location\s*$', 'pwd'),
        
        # New-Item -ItemType Directory → mkdir
        (r'^New-Item\s+-ItemType\s+Directory\s+-Force\s+-Path\s+["\']?([^"\']+)["\']?\s*$', r'mkdir -p "\1"'),
        
        # New-Item -ItemType File → touch
        (r'^New-Item\s+-ItemType\s+File\s+-Path\s+["\']?([^"\']+)["\']?\s*-Force\s*$', r'touch "\1"'),
        
        # Remove-Item → rm
        (r'^Remove-Item\s+-Recurse\s+-Force\s+-Path\s+["\']?([^"\']+)["\']?\s*$', r'rm -rf "\1"'),
        (r'^Remove-Item\s+-Force\s+-Path\s+["\']?([^"\']+)["\']?\s*$', r'rm -f "\1"'),
        
        # Copy-Item → cp
        (r'^Copy-Item\s+-Recurse\s+-Path\s+["\']?([^"\']+)["\']?\s+-Destination\s+["\']?([^"\']+)["\']?\s*$', 
         r'cp -r "\1" "\2"'),
        (r'^Copy-Item\s+-Path\s+["\']?([^"\']+)["\']?\s+-Destination\s+["\']?([^"\']+)["\']?\s*$', 
         r'cp "\1" "\2"'),
        
        # Move-Item → mv
        (r'^Move-Item\s+-Path\s+["\']?([^"\']+)["\']?\s+-Destination\s+["\']?([^"\']+)["\']?\s*$', 
         r'mv "\1" "\2"'),
        
        # Get-Command → which
        (r'^Get-Command\s+["\']?([^"\']+)["\']?\s*$', r'which "\1"'),
        
        # Get-Process → ps
        (r'^Get-Process\s*$', 'ps aux'),
        
        # Stop-Process → kill
        (r'^Stop-Process\s+-Id\s+(\d+)\s*-Force\s*$', r'kill -9 \1'),
        
        # Invoke-WebRequest → curl
        (r'^Invoke-WebRequest\s+-Uri\s+["\']?([^"\']+)["\']?\s*$', r'curl "\1"'),
        
        # Clear-Host → clear
        (r'^Clear-Host\s*$', 'clear'),
        
        # $env:USERNAME → whoami
        (r'^\$env:USERNAME\s*$', 'whoami'),
        
        # $PSVersionTable → uname -a
        (r'^\$PSVersionTable\s*$', 'uname -a'),
        
        # Get-Date → date
        (r'^Get-Date\s*$', 'date'),
        
        # Select-String -Pattern <pattern> → grep <pattern>
        (r'^Select-String\s+-Pattern\s+["\']?([^"\']+)["\']?\s*$', r'grep "\1"'),
        
        # (Measure-Object -Line).Lines → wc -l
        (r'^\(Measure-Object\s+-Line\)\.Lines\s*$', 'wc -l'),
        
        # Select-Object -First <num> → head -n <num>
        (r'^Select-Object\s+-First\s+(\d+)\s*$', r'head -n \1'),
        
        # Select-Object -Last <num> → tail -n <num>
        (r'^Select-Object\s+-Last\s+(\d+)\s*$', r'tail -n \1'),
        
        # Sort-Object → sort
        (r'^Sort-Object\s*$', 'sort'),
        
        # Sort-Object -Unique → sort | uniq
        (r'^Sort-Object\s+-Unique\s*$', 'sort | uniq'),
        
        # Compare-Object → diff
        # Complex, skip
        
        # Expand-Archive → unzip
        (r'^Expand-Archive\s+-Path\s+["\']?([^"\']+)["\']?\s*-DestinationPath\s+["\']?([^"\']+)["\']?\s*$', 
         r'unzip "\1" -d "\2"'),
        
        # Compress-Archive → zip
        (r'^Compress-Archive\s+-Path\s+["\']?([^"\']+)["\']?\s*-DestinationPath\s+["\']?([^"\']+)["\']?\s*$', 
         r'zip "\2" "\1"'),
    ]
    
    # Try each translation pattern
    for pattern, replacement in translations:
        match = re.match(pattern, cmd, re.IGNORECASE)
        if match:
            result = re.sub(pattern, replacement, cmd, count=1, flags=re.IGNORECASE)
            return result
    
    return cmd


def _auto_translate_command(command: str, target_shell: str) -> str:
    """
    Automatically translate a command to the target shell's syntax.
    
    Args:
        command: The original command
        target_shell: 'powershell' or 'bash'
        
    Returns:
        Translated command appropriate for the target shell
    """
    os_name = _detect_host_os()
    
    if target_shell == 'powershell' and os_name != 'windows':
        # On non-Windows, translating to PowerShell doesn't make sense
        return command
    elif target_shell == 'bash' and os_name == 'windows':
        # On Windows, translating to bash doesn't make sense
        return command
    
    # Check if command looks like it's for a different shell
    unix_indicators = ['mkdir -p', 'rm -rf', 'cp -r', 'ls ', 'cat ', 'chmod ', 'chown ']
    powershell_indicators = ['Get-ChildItem', 'Get-Content', 'Set-Location', 'New-Item', 'Remove-Item']
    
    has_unix_syntax = any(ind in command for ind in unix_indicators)
    has_powershell_syntax = any(ind in command for ind in powershell_indicators)
    
    if target_shell == 'powershell' and has_unix_syntax and not has_powershell_syntax:
        # Command looks like Unix but we're targeting PowerShell
        return _translate_command_to_powershell(command)
    elif target_shell == 'bash' and has_powershell_syntax and not has_unix_syntax:
        # Command looks like PowerShell but we're targeting bash
        return _translate_command_to_bash(command)
    
    return command


def _is_likely_python_code(command: str) -> bool:
    """
    Heuristic to detect if a command string is actually Python code.
    This avoids the agent having to specify command_type='python'.
    """
    stripped = command.strip()
    
    # Exclude shell commands that invoke Python (e.g., python -c "...", python3 script.py)
    python_invocation_patterns = [
        r'^python\s+',
        r'^python3\s+',
        r'^py\s+',
        r'^python\s+-c\s+',
        r'^python3\s+-c\s+',
        r'^py\s+-c\s+',
        r'^\S*python\s+',
        r'^\S*python3\s+',
    ]
    for pattern in python_invocation_patterns:
        if re.match(pattern, stripped, re.IGNORECASE):
            return False
    
    # Strong Python indicators
    python_indicators = [
        'import ', 'from ', 'def ', 'class ', 'print(', 
        'if __name__', 'with open(', 'for ', 'while ',
        'try:', 'except:', 'raise ', 'lambda ',
        'pandas', 'sqlite3', 'numpy', 'os.path',
    ]
    
    # Count indicators
    matches = sum(1 for ind in python_indicators if ind in command)
    
    # If 2+ Python indicators, likely Python code
    if matches >= 2:
        return True
    
    # If starts with common Python patterns
    if stripped.startswith(('import ', 'from ', 'def ', 'class ', 'print(')):
        return True
    
    return False


def _get_shell_command(shell: str, command: str, cwd: str = None) -> list:
    """
    Build the subprocess command list for the given shell.
    Returns a list suitable for subprocess.run().
    
    Auto-translates commands if they appear to be for a different shell.
    """
    os_name = _detect_host_os()
    
    # Auto-translate command to target shell syntax, then re-validate so
    # translations (e.g. PowerShell Remove-Item -> rm -rf) cannot bypass guards.
    translated_command = _auto_translate_command(command, shell)
    post_block = validate_command(translated_command)
    if post_block:
        raise ValueError(post_block)
    post_host_err = _validate_host_safety(translated_command)
    if post_host_err:
        raise ValueError(post_host_err)
    
    if shell == 'powershell':
        return ['powershell', '-NoProfile', '-Command', translated_command]
    
    elif shell == 'cmd':
        return ['cmd', '/c', translated_command]
    
    else:
        return ['bash', '-c', translated_command]


# --- Schemas ---

class _BashEngineParams(BaseModel):
    command: str = Field(
        ..., 
        description='Shell command to execute. Python code is auto-detected and handled via temp files.'
    )
    shell: Optional[str] = Field(
        None, 
        description='Shell to use: "powershell", "cmd", "bash". Auto-detected from OS if not specified.'
    )
    working_directory: Optional[str] = Field(
        None, 
        description='Directory where command should run. Defaults to current working directory.'
    )
    workdir: Optional[str] = Field(
        None, 
        description='Alias for working_directory. Directory where command should run.'
    )
    timeout: Optional[int] = Field(
        None, 
        description=(
            f'Max execution time in seconds (default {DEFAULT_BASH_TIMEOUT}, '
            f'hard cap {MAX_BASH_TIMEOUT}).'
        ),
    )
    ignore_error: bool = Field(
        False, 
        description='If True, non-zero exit codes will not be treated as failure.'
    )
    background: bool = Field(
        False,
        description='If True, run command in background and return immediately with process ID. Use list_processes/kill_process to manage.'
    )

_HOST_SCAN_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:find|ls|dir|get-childitem|gci)\b[^|;&\n]*?"
    r"(?:\s/(?:\s|$|[|;&])|\s/(?:System|etc|boot|sys|proc|dev|usr/sbin|sbin|root|Volumes)(?:/|\s|$|[|;&])"
    r"|\s[A-Za-z]:\\(?:Windows|Program Files|Boot|Recovery)(?:\\|\s|$|[|;&]))",
    re.IGNORECASE,
)
_BAD_CD_RE = re.compile(r"^\s*(?:cd|set-location|sl)\s+(?:/home/user\b|/(?:\s|$|[;&|]))", re.IGNORECASE)
_EARLY_PIPE_RE = re.compile(r"\|\s*(?:head|sed\s+-n|grep\s+-[^\s]*m|select-object\s+-first|select\s+-first)\b", re.IGNORECASE)
_BASH_HARD_ERROR_RE = re.compile(
    r"(?:No such file or directory|Permission denied|command not found|not found|"
    r"invalid option|unrecognized option|illegal option|syntax error|Traceback \(most recent call last\)|"
    r"Is a directory|Cannot open|binary file matches)",
    re.IGNORECASE,
)
_BENIGN_EXIT1_COMMANDS = frozenset({
    "grep", "egrep", "fgrep", "rg", "diff", "cmp", "test", "[",
    "select-string", "sls", "compare-object", "findstr", "fc",
})


def _is_benign_exit1(command: str, returncode: int, timed_out: bool, truncated: bool, output: str) -> bool:
    """Whether exit code 1 is a valid negative result (e.g. grep 0 matches, diff differs).

    Examines ONLY the final sequential clause so an earlier grep never masks a later failure.
    """
    if returncode != 1 or timed_out or truncated:
        return False
    if output and _BASH_HARD_ERROR_RE.search(output):
        return False
    clauses = [c.strip() for c in re.split(r"\s*(?:&&|\|\||;|\n)\s*", command or "") if c.strip()]
    if not clauses:
        return False
    pipe_segments = [s.strip() for s in re.split(r"\s*\|\s*", clauses[-1]) if s.strip()]
    for seg in pipe_segments:
        cleaned = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)+", "", seg).strip()
        tok = cleaned.split(None, 1)[0] if cleaned else ""
        base = os.path.basename(tok).lower().removesuffix(".exe")
        if base in _BENIGN_EXIT1_COMMANDS:
            return True
    return False


def _short_cwd(cwd: str) -> str:
    try:
        from .filesystem import get_workspace_root
        ws = get_workspace_root()
        if ws:
            real_cwd = os.path.realpath(cwd)
            if os.path.commonpath([real_cwd, ws]) == ws:
                rel = os.path.relpath(real_cwd, ws)
                return "." if rel == "." else rel
    except Exception:
        logger.debug("Ignored exception in logicore/tools/execution.py:%d", 890, exc_info=True)
    return os.path.basename(cwd) or cwd


def _format_bash_header(
    label: str,
    returncode: Optional[int],
    elapsed: float,
    cwd: str,
    timeout: int,
    *,
    timed_out: bool = False,
    pipe_closed: bool = False,
    benign_exit1: bool = False,
) -> str:
    disp = _short_cwd(cwd)
    if timed_out:
        return f"[{label} timeout after {timeout}s | {elapsed:.2f}s | cwd {disp}]"
    if pipe_closed:
        return f"[{label} exit 0 (pipe closed early) | {elapsed:.2f}s | cwd {disp}]"
    if benign_exit1:
        return f"[{label} exit 1 (no matches/diff) | {elapsed:.2f}s | cwd {disp}]"
    return f"[{label} exit {returncode} | {elapsed:.2f}s | cwd {disp}]"


def _validate_host_safety(command: str) -> Optional[str]:
    stripped = (command or "").strip()
    if not stripped:
        return "bash needs a non-empty command"
    if _HOST_SCAN_RE.search(stripped):
        return (
            "Searching outside the workspace (e.g. 'find /' or host system directories) "
            "is not allowed; stay inside the current workspace ('.')."
        )
    if _BAD_CD_RE.search(stripped):
        return (
            "Never cd to '/home/user' or '/'; bash already runs in the workspace root ('.'). "
            "Run your command directly with relative paths."
        )
    return None


def _run_bash_code_result(
    label: str,
    command: str,
    cwd: str,
    timeout: int,
    elapsed: float,
    returncode: int,
    stdout: str,
    stderr: str,
    timed_out: bool,
    truncated: bool,
    ignore_error: bool,
    *,
    allow_benign_and_pipe: bool = True,
) -> ToolResult:
    stdout = stdout.strip()
    stderr = stderr.strip()
    body_parts = []
    if stdout:
        body_parts.append(stdout)
    if stderr:
        body_parts.append(f"STDERR:\n{stderr}" if stdout else f"STDERR:\n{stderr}")
    combined = "\n".join(body_parts)
    pipe_closed = (
        allow_benign_and_pipe
        and not timed_out
        and not truncated
        and returncode == 141
        and bool(combined)
        and bool(_EARLY_PIPE_RE.search(command))
    )
    benign_exit1 = (
        allow_benign_and_pipe
        and _is_benign_exit1(command, returncode, timed_out, truncated, combined)
    )
    header = _format_bash_header(
        label, returncode, elapsed, cwd, timeout,
        timed_out=timed_out, pipe_closed=pipe_closed, benign_exit1=benign_exit1,
    )
    if timed_out:
        body = combined or "(no output before timeout)"
    elif benign_exit1:
        body = combined or "(no matches)"
    else:
        body = combined or "(no output)"
    notes = [f"[{label} output truncated at {MAX_BASH_OUTPUT_BYTES} bytes]"] if truncated else []
    text = header + "\n" + body + ("\n" + "\n".join(notes) if notes else "")
    eff_exit = None if timed_out else (0 if pipe_closed else returncode)
    meta: Dict[str, Any] = {
        "cwd": cwd,
        "timeout": timeout,
        "timed_out": timed_out,
        "truncated": truncated,
        "duration": round(elapsed, 3),
        "exit_code": eff_exit,
        "benign_exit1": benign_exit1,
    }
    if benign_exit1:
        meta["outcome"] = "done-negative"
    if timed_out:
        return ToolResult(
            success=False,
            content=text,
            error=(
                f"{label.capitalize()} timed out after {timeout}s and the process tree was terminated. "
                "For long-running servers or watchers, run with background=True."
            ),
            meta=meta,
        )
    if truncated:
        return ToolResult(
            success=False,
            content=text,
            error=f"{label.capitalize()} output exceeded {MAX_BASH_OUTPUT_BYTES} bytes and was terminated.",
            meta=meta,
        )
    ok = (returncode == 0 or pipe_closed or benign_exit1 or ignore_error)
    if ok:
        return ToolResult(success=True, content=text, meta=meta)
    return ToolResult(
        success=False,
        content=text,
        error=f"Command failed (Exit Code {returncode})",
        meta=meta,
    )


def _stream_subprocess(
    cmd_list: list,
    cwd: str,
    timeout: int,
    emitter=None,
    max_output_bytes: int = MAX_BASH_OUTPUT_BYTES,
) -> tuple:
    """
    Execute a subprocess with real-time streaming, dual-layer timeout, output
    byte cap, and cross-OS process-tree termination.

    Replicates context_agent's monotonic deadline + byte-cap kill pattern using
    threaded readers (works identically on Windows, macOS, and Linux — unlike
    ``select.select`` on pipes, which fails on Windows).

    Returns ``(returncode, stdout_text, stderr_text, timed_out, truncated)``.
    """
    stdout_chunks: List[bytes] = []
    stderr_chunks: List[bytes] = []
    out_q: queue.Queue = queue.Queue()
    total_bytes = 0
    timed_out = False
    truncated = False

    def _reader(stream, stream_name):
        try:
            while True:
                chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.readline()
                if not chunk:
                    break
                out_q.put((stream_name, chunk))
        except Exception:
            logger.debug("Ignored exception in logicore/tools/execution.py:%d", 1051, exc_info=True)
        finally:
            out_q.put((stream_name, None))
            try:
                stream.close()
            except Exception:
                logger.debug("Ignored exception in logicore/tools/execution.py:%d", 1057, exc_info=True)

    is_windows = platform.system().lower() == "windows"
    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": cwd,
        # Subprocess-scoped env (S-07): parent agent's approval timeout /
        # allow-list from the active ToolContext, never via os.environ.
        "env": child_process_env(),
    }
    if is_windows:
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    process = subprocess.Popen(cmd_list, **popen_kwargs)

    t_out = threading.Thread(target=_reader, args=(process.stdout, "stdout"), daemon=True)
    t_err = threading.Thread(target=_reader, args=(process.stderr, "stderr"), daemon=True)
    t_out.start()
    t_err.start()

    started = time.monotonic()
    deadline = started + max(1, int(timeout))
    open_streams = 2
    partial_lines = {"stdout": b"", "stderr": b""}

    try:
        while open_streams > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _terminate_process_tree(process)
                break
            try:
                stream_name, chunk = out_q.get(timeout=min(0.05, remaining))
            except queue.Empty:
                if process.poll() is not None and not t_out.is_alive() and not t_err.is_alive():
                    break
                continue
            if chunk is None:
                open_streams -= 1
                continue
            dest = stdout_chunks if stream_name == "stdout" else stderr_chunks
            if total_bytes + len(chunk) > max_output_bytes:
                room = max(0, max_output_bytes - total_bytes)
                if room:
                    dest.append(chunk[:room])
                    total_bytes += room
                truncated = True
                _terminate_process_tree(process)
                break
            dest.append(chunk)
            total_bytes += len(chunk)
            if emitter:
                buf = partial_lines[stream_name] + chunk
                lines = buf.split(b"\n")
                partial_lines[stream_name] = lines.pop()
                for raw_line in lines:
                    try:
                        emitter.emit(StreamEvent.create(
                            StreamEventType.TOOL_OUTPUT,
                            {"stream": stream_name, "line": raw_line.decode("utf-8", errors="replace").rstrip("\r")},
                        ))
                    except Exception:
                        logger.debug("Ignored exception in logicore/tools/execution.py:%d", 1124, exc_info=True)
    finally:
        if process.poll() is None:
            remaining = deadline - time.monotonic()
            try:
                process.wait(timeout=max(0.0, min(remaining, 1.0)))
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate_process_tree(process)
                try:
                    process.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    logger.debug("Ignored exception in logicore/tools/execution.py:%d", 1136, exc_info=True)
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)

    raw_out = b"".join(stdout_chunks)
    raw_err = b"".join(stderr_chunks)
    if truncated:
        raw_out = _trim_incomplete_utf8(raw_out)
        raw_err = _trim_incomplete_utf8(raw_err)
    return (
        process.returncode,
        raw_out.decode("utf-8", errors="replace"),
        raw_err.decode("utf-8", errors="replace"),
        timed_out,
        truncated,
    )


# --- Tools ---

class _BashEngine(BaseTool):
    """
    Execute shell commands on the host OS.
    
    Features:
    - Auto-detects OS and uses appropriate shell (PowerShell on Windows, bash on Linux/macOS)
    - Auto-translates commands between OS syntaxes (Unix ↔ PowerShell)
    - Auto-detects Python code and writes to temp files (avoids escaping issues)
    
    The agent can use either Unix or PowerShell commands - they will be
    automatically translated to the correct shell syntax for the current OS.
    
    The agent should:
    - Use native OS commands (dir on Windows, ls on Linux) OR
    - Use any OS commands - they will be auto-translated
    - For complex Python, this engine auto-detects and handles it

    Internal engine for BashTool (the registered `bash` tool);
    not exposed as a separate tool in the toolset.
    """
    # Internal engine backing BashTool (the registered `bash` tool).
    # Not registered/exposed as a separate tool.
    name = "bash"
    description = (
        "Execute shell commands on the host OS. "
        "Auto-detects OS and translates commands between Unix/PowerShell syntax. "
        "Python code is auto-detected and handled via temp files."
    )
    args_schema = _BashEngineParams

    def _run_python_code(self, code: str, cwd: str, timeout: int, ignore_error: bool) -> ToolResult:
        """Execute Python code by writing to a temp file."""
        emitter = get_current_emitter()
        try:
            t0 = time.monotonic()
            fd, tmp_path = tempfile.mkstemp(suffix='.py')
            try:
                os.chmod(tmp_path, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as tmp:
                    tmp.write(code)

                returncode, stdout, stderr, timed_out, truncated = _stream_subprocess(
                    [sys.executable, '-u', tmp_path], cwd, timeout, emitter,
                )
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)

            return _run_bash_code_result(
                "python", code, cwd, timeout, time.monotonic() - t0,
                returncode, stdout, stderr, timed_out, truncated, ignore_error,
                allow_benign_and_pipe=False,
            )

        except Exception as e:
            return ToolResult(success=False, error=f"Failed to execute Python code: {e}")

    def run(
        self, 
        command: str, 
        shell: str = None,
        working_directory: str = None, 
        workdir: str = None,
        timeout: Optional[int] = None, 
        ignore_error: bool = False,
        background: bool = False
    ) -> ToolResult:
        os_name = _detect_host_os()
        try:
            # Dual-layer timeout matching context_agent: default 30s, hard cap 300s.
            raw_timeout = DEFAULT_BASH_TIMEOUT if timeout is None else int(timeout)
            timeout = max(1, min(raw_timeout, MAX_BASH_TIMEOUT))
            
            # Validate command against blocklist & OS-agnostic host-scan/bad-cd guards
            block_reason = validate_command(command)
            if block_reason:
                return ToolResult(success=False, error=block_reason)
            safety_err = _validate_host_safety(command)
            if safety_err:
                return ToolResult(success=False, error=safety_err)

            # Support both working_directory and workdir
            cwd_path = working_directory or workdir
            if cwd_path:
                from logicore.tools.filesystem import validate_path
                cwd_ok, cwd_err = validate_path(cwd_path)
                if not cwd_ok:
                    return ToolResult(success=False, error=f"Invalid working directory: {cwd_err}")
                cwd = os.path.realpath(cwd_path)
            else:
                cwd = os.getcwd()
            if not os.path.exists(cwd):
                return ToolResult(success=False, error=f"Working directory does not exist: {cwd}")
            if not os.path.isdir(cwd):
                return ToolResult(success=False, error=f"Working directory is not a directory: {cwd}")

            # Strip redundant leading `cd <rel_cwd> &&` when cwd is already that subdirectory
            if cwd_path:
                rel_cwd = os.path.normpath(str(cwd_path).strip()).replace("\\", "/")
                if rel_cwd not in ("", ".") and not os.path.isabs(rel_cwd):
                    command = re.sub(
                        rf"^\s*cd\s+(?:\./)?{re.escape(rel_cwd)}/?\s*&&\s*",
                        "",
                        command,
                    )

            # Determine shell
            if shell is None:
                shell = _get_default_shell()

            # Auto-detect Python code before building shell command (incl. background)
            if background and _is_likely_python_code(command):
                py_exe = sys.executable or "python3"
                cmd_list = [py_exe, "-c", command]
            else:
                cmd_list = _get_shell_command(shell, command, cwd)

            # Handle background execution
            if background:
                proc_id = background_manager.start_process(cmd_list, cwd, shell)
                if proc_id.startswith("error:"):
                    return ToolResult(success=False, error=proc_id)
                
                return ToolResult(
                    success=True, 
                    content=f"Process started in background with ID: {proc_id}\n"
                            f"Use 'list_processes' to check status or 'kill_process' to stop.\n"
                            f"PID: {background_manager.get_process_info(proc_id).get('pid', 'unknown')}"
                )

            # Auto-detect Python code and handle via temp file
            if _is_likely_python_code(command):
                return self._run_python_code(command, cwd, timeout, ignore_error)

            # Execute with streaming output, dual-layer timeout & byte cap
            emitter = get_current_emitter()
            t0 = time.monotonic()
            returncode, stdout, stderr, timed_out, truncated = _stream_subprocess(
                cmd_list, cwd, timeout, emitter,
            )
            return _run_bash_code_result(
                "bash", command, cwd, timeout, time.monotonic() - t0,
                returncode, stdout, stderr, timed_out, truncated, ignore_error,
                allow_benign_and_pipe=True,
            )

        except FileNotFoundError:
            return ToolResult(
                success=False, 
                error=f"Shell '{shell}' not found on {os_name}. Ensure it is installed and in PATH."
            )
        except Exception as e:
            error_msg = "Failed to execute command. Check permissions and command syntax."
            
            # Provide helpful suggestions based on common errors
            error_str = str(e).lower()
            if 'no such file' in error_str or 'not found' in error_str:
                if os_name == 'windows':
                    error_msg += "\n\nTip: On Windows, use PowerShell commands like:"
                    error_msg += "\n  - New-Item -ItemType Directory -Force -Path 'path' (instead of mkdir -p)"
                    error_msg += "\n  - Get-ChildItem (instead of ls)"
                    error_msg += "\n  - Get-Content (instead of cat)"
                else:
                    error_msg += "\n\nTip: On Linux/Mac, use bash commands like:"
                    error_msg += "\n  - mkdir -p (instead of New-Item)"
                    error_msg += "\n  - ls (instead of Get-ChildItem)"
                    error_msg += "\n  - cat (instead of Get-Content)"
            
            return ToolResult(success=False, error=error_msg)


# --- Process Management Tools ---

class ListProcessesParams(BaseModel):
    pass

class ListProcessesTool(BaseTool):
    """
    List all background processes started by the agent.
    
    Shows process ID, command, status, and other info.
    Use with kill_process to manage background tasks.
    """
    name = "list_processes"
    description = (
        "List all background processes started by the agent. "
        "Shows process ID, command, status, and other info. "
        "Use with kill_process to manage background tasks."
    )
    args_schema = ListProcessesParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(self) -> ToolResult:
        processes = background_manager.list_processes()
        if not processes:
            return ToolResult(success=True, content="No background processes running.")
        
        lines = ["Background Processes:"]
        for proc in processes:
            status_icon = "🟢" if proc.get("status") == "running" else "🔴"
            lines.append(
                f"{status_icon} ID: {proc['id']} | PID: {proc.get('pid', 'N/A')} | "
                f"Status: {proc.get('status', 'unknown')} | "
                f"Command: {proc.get('command', 'N/A')[:80]}"
            )
        
        return ToolResult(success=True, content="\n".join(lines))


class KillProcessParams(BaseModel):
    process_id: str = Field(
        ..., 
        description='The background process ID to kill (e.g., "bg_1_1234567890")'
    )

class KillProcessTool(BaseTool):
    """
    Kill a background process by its ID.
    
    Use list_processes to get the process IDs first.
    """
    name = "kill_process"
    description = (
        "Kill a background process by its ID. "
        "Use list_processes to get the process IDs first."
    )
    args_schema = KillProcessParams

    def run(self, process_id: str) -> ToolResult:
        success = background_manager.kill_process(process_id)
        if success:
            return ToolResult(success=True, content=f"Process {process_id} killed successfully.")
        else:
            return ToolResult(
                success=False, 
                error=f"Failed to kill process {process_id}. It may not exist or already be stopped."
            )


class GetProcessInfoParams(BaseModel):
    process_id: str = Field(
        ..., 
        description='The background process ID to get info about'
    )

class GetProcessInfoTool(BaseTool):
    """
    Get detailed information about a specific background process.
    
    Use list_processes to get the process IDs first.
    """
    name = "get_process_info"
    description = (
        "Get detailed information about a specific background process. "
        "Use list_processes to get the process IDs first."
    )
    args_schema = GetProcessInfoParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(self, process_id: str) -> ToolResult:
        info = background_manager.get_process_info(process_id)
        if not info:
            return ToolResult(
                success=False, 
                error=f"Process {process_id} not found."
            )
        
        lines = [f"Process Info for {process_id}:"]
        for key, value in info.items():
            lines.append(f"  {key}: {value}")
        
        return ToolResult(success=True, content="\n".join(lines))


# --- Process Output Viewing Tools ---

class GetProcessOutputParams(BaseModel):
    process_id: str = Field(
        ..., 
        description='The background process ID to get output from'
    )
    stream: str = Field(
        "both",
        description='Which output stream to view: "stdout", "stderr", or "both" (default: "both")'
    )
    last_n_lines: int = Field(
        50,
        description='Number of recent lines to return (0 = all lines). Default: 50'
    )

class GetProcessOutputTool(BaseTool):
    """
    View output (stdout/stderr) from a background process.
    
    Use this to see what a background server or command has printed.
    By default shows the last 50 lines of combined output.
    
    Example use cases:
    - Check server logs after starting uvicorn/flask/fastapi
    - View test output from a background test runner
    - See error messages from a failed background process
    """
    name = "get_process_output"
    description = (
        "View output (stdout/stderr) from a background process. "
        "Use this to see what a background server or command has printed. "
        "By default shows the last 50 lines of combined output."
    )
    args_schema = GetProcessOutputParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(self, process_id: str, stream: str = "both", last_n_lines: int = 50) -> ToolResult:
        output = background_manager.get_process_output(process_id, stream=stream, last_n_lines=last_n_lines)
        
        if "error" in output:
            return ToolResult(success=False, error=output["error"])
        
        lines = [f"=== Process Output: {process_id} ==="]
        lines.append(f"Command: {output.get('command', 'N/A')}")
        lines.append(f"Status: {output.get('status', 'unknown')}")
        lines.append(f"PID: {output.get('pid', 'N/A')}")
        lines.append("=" * 50)
        
        if stream in ("stdout", "both"):
            stdout = output.get("stdout", [])
            stdout_total = output.get("stdout_line_count", 0)
            lines.append(f"\n--- STDOUT ({len(stdout)} of {stdout_total} lines) ---")
            if stdout:
                lines.extend(stdout)
            else:
                lines.append("(no stdout output)")
        
        if stream in ("stderr", "both"):
            stderr = output.get("stderr", [])
            stderr_total = output.get("stderr_line_count", 0)
            lines.append(f"\n--- STDERR ({len(stderr)} of {stderr_total} lines) ---")
            if stderr:
                lines.extend(stderr)
            else:
                lines.append("(no stderr output)")
        
        return ToolResult(success=True, content="\n".join(lines))


class TailProcessOutputParams(BaseModel):
    process_id: str = Field(
        ..., 
        description='The background process ID to tail output from'
    )
    lines: int = Field(
        20,
        description='Number of recent lines to show (default: 20)'
    )

class TailProcessOutputTool(BaseTool):
    """
    View the last N lines of a background process output (like Unix tail -f).
    
    Quick way to see recent activity of a background process.
    Shows interleaved stdout and stderr with timestamps.
    """
    name = "tail_process_output"
    description = (
        "View the last N lines of a background process output (like Unix tail). "
        "Quick way to see recent activity of a background process."
    )
    args_schema = TailProcessOutputParams

    def is_read_only(self, args=None) -> bool:
        return True

    def is_concurrency_safe(self, args=None) -> bool:
        return True

    def run(self, process_id: str, lines: int = 20) -> ToolResult:
        output = background_manager.tail_output(process_id, lines=lines)
        return ToolResult(success=True, content=output)


class WatchProcessParams(BaseModel):
    process_id: str = Field(
        ..., 
        description='The background process ID to watch'
    )
    duration: int = Field(
        5,
        description='Seconds to watch for new output (default: 5)'
    )

class WatchProcessTool(BaseTool):
    """
    Watch live output from a background process for a few seconds.
    
    Similar to 'tail -f' - captures new output as it happens.
    Useful for monitoring a server starting up or watching real-time logs.
    """
    name = "watch_process"
    description = (
        "Watch live output from a background process for a few seconds. "
        "Captures new output as it happens. Good for monitoring startup."
    )
    args_schema = WatchProcessParams

    def run(self, process_id: str, duration: int = 5) -> ToolResult:
        collected_output = []
        
        # Check if process exists
        info = background_manager.get_process_info(process_id)
        if not info:
            return ToolResult(success=False, error=f"Process {process_id} not found")
        
        start_time = time.time()
        lines_found = 0
        
        while time.time() - start_time < duration:
            # Check stdout
            line = background_manager.get_live_output(process_id, "stdout", timeout=0.5)
            if line:
                collected_output.append(f"[stdout] {line}")
                lines_found += 1
                continue
            
            # Check stderr
            line = background_manager.get_live_output(process_id, "stderr", timeout=0.5)
            if line:
                collected_output.append(f"[stderr] {line}")
                lines_found += 1
                continue
            
            # Check if process ended
            current_info = background_manager.get_process_info(process_id)
            if current_info.get("status") in ("stopped", "killed"):
                break
        
        # Also get any buffered output
        output = background_manager.get_process_output(process_id, stream="both", last_n_lines=10)
        
        lines = [f"=== Watching Process: {process_id} ==="]
        lines.append(f"Status: {info.get('status', 'unknown')}")
        lines.append(f"Duration: {duration}s | New lines captured: {lines_found}")
        lines.append("=" * 50)
        
        if collected_output:
            lines.append("\n--- Live Output ---")
            lines.extend(collected_output)
        else:
            lines.append("\n(No new output during watch period)")
        
        # Show last few lines of existing output
        if output.get("stdout") or output.get("stderr"):
            lines.append("\n--- Recent Buffered Output ---")
            for line in output.get("stdout", [])[-5:]:
                lines.append(f"[stdout] {line}")
            for line in output.get("stderr", [])[-5:]:
                lines.append(f"[stderr] {line}")
        
        return ToolResult(success=True, content="\n".join(lines))
