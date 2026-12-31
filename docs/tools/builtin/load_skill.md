# `load_skill` (`LoadSkillTool`)

Load a skill's full instructions and artifact manifest into context. Call this when a task matches a skill in the available skills index.

- **Source Module**: `logicore/tools/skill_loader.py`
- **Schema Class**: `LoadSkillParams`
- **Category**: `skill`
- **Included in Presets**: `smart`, `copilot`, `chatbot`, `full`
- **Always-On Structural Tool**: `Yes`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `True` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `True` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `skill_name` | `str` | Yes | — | Name or ID of the skill to load from the available skill index. |

## How It Works

- Validates a clean single-segment `skill_name` via `safe_relpath()` (no `/`, `..`, or null bytes) and searches `_effective_roots()` (workspace `.agents/skills` variants, custom `skill_roots`, and built-in defaults).
- Strips YAML frontmatter, returns full `SKILL.md` instructions plus up to 40 safe non-symlink artifact paths in `content` and `meta`—without mutating the system prompt (KV-cache safe).
- Read-only, concurrency-safe, listed in both `SAFE_TOOLS` and `ALWAYS_ON_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("load_skill", {"skill_name": "<skill_name>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Skill not found** | Skill directory missing `SKILL.md`, is a symlink, or root is not registered. | Verify `SKILL.md` exists in a non-symlink folder under `.agents/skills/` or `configure_skills(skill_roots=[...])`. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
