import subprocess
import os
import shlex
from typing import Optional
from pydantic import BaseModel, Field
from .base import BaseTool, ToolResult
from .filesystem import validate_path

# Block dangerous git operations that could cause data loss (lowercase for matching)
BLOCKED_GIT_PATTERNS = [
    'rm -rf', 'rm -r', 'clean -fd', 'clean -fda', 'clean -df',
    'push --force', 'push -f', 'push --force-with-lease',
    'reset --hard', 'branch -d', 'tag -d',
]
_BLOCKED_GIT_FLAGS = {
    '-c', '--exec-path', '--upload-pack', '--receive-pack', '--config-env',
}

class GitCommandParams(BaseModel):
    command: str = Field(..., description='Git command to execute (e.g., "status", "commit -m ...", "log"). Do not include "git" prefix.')
    working_directory: Optional[str] = Field(None, description='Absolute path to repository root.')

class GitCommandTool(BaseTool):
    name = "git_command"
    description = "Execute git commands to manage version control. Always check 'status' before committing."
    args_schema = GitCommandParams

    def _validate_command(self, command: str) -> Optional[str]:
        """Validate git command is safe. Returns error message if blocked, None if ok."""
        cmd_lower = " ".join(command.lower().split())
        for pattern in BLOCKED_GIT_PATTERNS:
            if pattern in cmd_lower:
                # Preserve exact destructive `-D` vs safe `-d` distinction via token check below
                if pattern == 'branch -d' and 'branch -D' not in command:
                    continue
                return f"Blocked: git command contains destructive pattern '{pattern}'. This requires manual execution."
        try:
            parts = shlex.split(command, posix=(os.name != "nt"))
        except ValueError:
            return None
        for part in parts:
            flag_name = part.split("=", 1)[0]
            if flag_name in _BLOCKED_GIT_FLAGS:
                return f"Blocked: git flag '{flag_name}' is disallowed for security."
        return None

    def run(self, command: str, working_directory: str = None) -> ToolResult:
        try:
            if working_directory:
                ok, err = validate_path(working_directory)
                if not ok:
                    return ToolResult(success=False, error=err)
                cwd = os.path.realpath(working_directory)
            else:
                cwd = os.getcwd()
            if not os.path.exists(cwd):
                 return ToolResult(success=False, error=f"Working directory does not exist: {cwd}")

            block_reason = self._validate_command(command)
            if block_reason:
                return ToolResult(success=False, error=block_reason)

            # Parse command safely with shell=False (OS-appropriate escaping)
            try:
                cmd_parts = shlex.split(command, posix=(os.name != "nt"))
            except ValueError:
                return ToolResult(success=False, error=f"Invalid command syntax: {command}")

            full_args = ["git"] + cmd_parts

            result = subprocess.run(
                full_args,
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=cwd,
                timeout=300
            )

            stdout = result.stdout.strip()
            stderr = result.stderr.strip()

            output_parts = []
            if stdout:
                output_parts.append(f"STDOUT:\n{stdout}")
            if stderr:
                output_parts.append(f"STDERR:\n{stderr}")

            output = "\n".join(output_parts) if output_parts else "(No output)"

            if result.returncode != 0:
                helpful_hint = ""
                if "fatal: not a git repository" in stderr:
                    helpful_hint = "\nHint: Initialize a repo with 'git init' or change directory."
                elif "nothing to commit" in stdout:
                    helpful_hint = "\nHint: Did you forget to 'git add' files?"

                return ToolResult(
                    success=False,
                    content=output,
                    error=f"Git command failed (Exit Code {result.returncode})\n{stderr}{helpful_hint}"
                )

            return ToolResult(success=True, content=output)

        except subprocess.TimeoutExpired:
            return ToolResult(success=False, error="Git command timed out.")
        except Exception as e:
            return ToolResult(success=False, error="Failed to execute git command.")
