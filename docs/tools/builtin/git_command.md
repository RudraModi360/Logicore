# `git_command` (`GitCommandTool`)

Execute git commands to manage version control. Always check 'status' before committing.

- **Source Module**: `logicore/tools/git.py`
- **Schema Class**: `GitCommandParams`
- **Category**: `git`
- **Included in Presets**: `lightweight`, `smart`, `copilot`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `DANGEROUS_TOOLS (critical)` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Never cached (`_NON_CACHABLE_TOOLS`) |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `command` | `str` | Yes | — | Git command to execute (e.g., "status", "commit -m ...", "log"). Do not include "git" prefix. |
| `working_directory` | `Optional[str]` | No | `None` | Absolute path to repository root. |

## How It Works

- Runs git subcommands inside `workspace_root` after validating against `BLOCKED_GIT_PATTERNS` and `_BLOCKED_GIT_FLAGS` (`_validate_command()`).
- Listed in `DANGEROUS_TOOLS` (`critical` risk) and `_NON_CACHABLE_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("git_command", {"command": "echo hello"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Command blocked by git safety filter** | Command matched `BLOCKED_GIT_PATTERNS` or `_BLOCKED_GIT_FLAGS` (e.g., destructive force push/reset). | Use safe non-destructive git subcommands or run history-rewriting operations manually. |
| **Not a git repository** | `cwd` / `workspace_root` is outside a `.git` repo. | Set `workspace_root` to the repository root. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
