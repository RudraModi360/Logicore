# `get_crons` (`GetCronsTool`)

Get structured cron metadata and last five executions for each active cron job.

- **Source Module**: `logicore/tools/cron.py`
- **Schema Class**: `GetCronsParams`
- **Category**: `cron`
- **Included in Presets**: `smart`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `SAFE_TOOLS (safe)` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `include_disabled` | `bool` | No | `False` | Include disabled jobs in the JSON payload |

## How It Works

- Manages scheduled cron jobs in the agent's cron store (`add_cron_job`, `list_cron_jobs`, `remove_cron_job`, `get_crons`).
- Read-only queries (`list_cron_jobs`, `get_crons`) are in `SAFE_TOOLS`; mutating operations (`add_cron_job`, `remove_cron_job`) are in `APPROVAL_REQUIRED_TOOLS`.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("get_crons", {"include_disabled": False})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Invalid cron expression** | Schedule string does not match expected cron syntax. | Use standard 5-field cron syntax (e.g., `'0 9 * * 1-5'`). |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
