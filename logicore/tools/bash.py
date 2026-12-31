import re
from typing import Optional, List, Tuple
from pydantic import BaseModel, Field
from .base import BaseTool, ToolResult


# Command blocklist: patterns that should be blocked for safety
# Each entry is (pattern, description) where pattern is a regex
BLOCKED_COMMAND_PATTERNS: List[Tuple[str, str]] = [
    # Destructive filesystem operations
    (r'rm\s+-[a-z]*r[a-z]*f[a-z]*\s+/', 'Recursive force delete from root'),
    (r'rm\s+-[a-z]*f[a-z]*r[a-z]*\s+/', 'Recursive force delete from root'),
    (r'rm\s+-rf\s+/\*', 'Recursive force delete all from root'),
    (r'rm\s+-fr\s+/\*', 'Recursive force delete all from root'),
    (r'rmdir\s+/[a-zA-Z]', 'Remove system directory'),
    
    # Fork bombs and resource exhaustion
    (r':\(\)\s*\{\s*:\|:\s*&\s*\}\s*;:', 'Fork bomb'),
    (r'while\s+true\s*;', 'Infinite loop'),
    
    # Pipe to shell (remote code execution)
    (r'curl\s+.*\|\s*(ba)?sh', 'Pipe remote content to shell'),
    (r'wget\s+.*\|\s*(ba)?sh', 'Pipe remote content to shell'),
    (r'curl\s+.*\|\s*bash', 'Pipe remote content to bash'),
    (r'wget\s+.*\|\s*bash', 'Pipe remote content to bash'),
    
    # Encoded/obfuscated commands
    (r'powershell\s+-[eE][nN][cC]', 'Encoded PowerShell command'),
    (r'powershell\s+-[eE]\s+', 'Encoded PowerShell command'),
    (r'bash\s+-c\s+["\'].*\\x', 'Obfuscated bash command'),
    
    # Disk wipe operations
    (r'dd\s+.*of=/dev/', 'Direct disk write'),
    (r'mkfs\.', 'Format filesystem'),
    (r'fdisk\s+/dev/', 'Disk partitioning'),
    
    # Dangerous permission changes
    (r'chmod\s+777\s+/', 'Set world-writable permissions on root'),
    (r'chmod\s+-R\s+777\s+/', 'Recursive world-writable permissions'),
    (r'chown\s+.*\s+/', 'Change ownership of system files'),
    
    # Network attacks
    (r'nc\s+-[a-z]*l', 'Netcat listener'),
    (r'nmap\s+', 'Network scanning'),
    
    # Credential/access operations
    (r'cat\s+/etc/shadow', 'Read password hashes'),
    (r'cat\s+/etc/passwd.*\|', 'Read and pipe system user data'),
    
    # Process manipulation
    (r'kill\s+-9\s+1\b', 'Kill init/systemd process'),
    (r'killall\s+', 'Kill all processes'),
    (r'pkill\s+-9\s+', 'Force kill processes'),
    
    # System modification
    (r'rm\s+/etc/', 'Remove system configuration'),
    (r'rm\s+/boot/', 'Remove boot files'),
    (r'rm\s+/bin/', 'Remove system binaries'),
    (r'rm\s+/sbin/', 'Remove system binaries'),
    (r'rm\s+/usr/', 'Remove user programs'),
    (r'rm\s+/var/', 'Remove variable data'),
    (r'rm\s+/sys/', 'Remove sysfs'),
    (r'rm\s+/proc/', 'Remove procfs'),
    
    # Scheduled task manipulation
    (r'crontab\s+-r', 'Remove all cron jobs'),
    (r'(?:^|[;&|]\s*)at\s+', 'Schedule one-time command'),
]


def validate_command(command: str) -> Optional[str]:
    """
    Validate a command against the blocklist.
    
    Returns:
        Error message if command is blocked, None if safe.
    """
    cmd_lower = command.lower().strip()
    
    for pattern, description in BLOCKED_COMMAND_PATTERNS:
        if re.search(pattern, cmd_lower):
            return f"Command blocked: {description}. This command could cause irreversible damage."
    
    return None


class BashParams(BaseModel):
    command: str = Field(
        ...,
        description="The command to execute. Python code is auto-detected."
    )
    cwd: Optional[str] = Field(
        None,
        description="Working directory for command execution."
    )
    timeout: Optional[int] = Field(
        None,
        description="Timeout in seconds (default 30, hard cap 300)."
    )


class BashTool(BaseTool):
    """
    Cross-OS bash/shell command execution.
    
    Features:
    - Auto-detects host OS and uses appropriate shell
    - Auto-translates commands between OS syntaxes (Unix ↔ PowerShell)
    - Auto-detects Python code and handles via temp files
    - Command blocklist prevents destructive operations
    """
    
    name = "bash"
    description = (
        "Execute shell commands. Auto-detects OS and translates commands between "
        "Unix/PowerShell syntax. Python code is auto-detected and handled via temp files. "
        "Default timeout is 30s (hard cap 300s). Dangerous commands are blocked for safety."
    )
    args_schema = BashParams

    def is_read_only(self, args=None) -> bool:
        try:
            from logicore.agent.shell_classifier import is_read_only_bash
            cmd = (args or {}).get("command", "") if isinstance(args, dict) else ""
            return bool(cmd) and is_read_only_bash(cmd)
        except Exception:
            return False

    def is_concurrency_safe(self, args=None) -> bool:
        return self.is_read_only(args)
    
    def __init__(self):
        from .execution import _BashEngine
        self.exec_tool = _BashEngine()
    
    def run(self, command: str, cwd: str = None, timeout: Optional[int] = None) -> ToolResult:
        # Validate command against blocklist
        block_reason = validate_command(command)
        if block_reason:
            return ToolResult(success=False, error=block_reason)
        
        return self.exec_tool.run(
            command=command,
            working_directory=cwd,
            timeout=timeout,
        )
