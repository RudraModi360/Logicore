# `think` (`ThinkTool`)

Advanced reasoning and planning tool with configurable depth. Use this for deep analysis, decomposing complex queries into actionable sub-tasks, and formulating a robust execution strategy before taking action. Set depth='deep' for exhaustive analysis, depth='minimal' for quick assessments.

- **Source Module**: `logicore/tools/think.py`
- **Schema Class**: `ThinkParams`
- **Category**: `smart`
- **Included in Presets**: `smart`, `full`
- **Always-On Structural Tool**: `No`

## Safety & Execution Profile

| Property | Value |
| :--- | :--- |
| **Risk Tier** | `Heuristic / BaseTool hooks` |
| **`is_read_only()`** | `False (default)` |
| **`is_destructive()`** | `False (default)` |
| **`is_concurrency_safe()`** | `False (default)` |
| **`interrupt_behavior()`** | `'block' (default)` |
| **Cache Policy** | Eligible for session+workspace-scoped `ResultCache` |

## Arguments

| Argument | Type | Required | Default | Description |
| :--- | :--- | :---: | :--- | :--- |
| `thought` | `str` | Yes | — | Your reasoning, analysis, or thought process |
| `conclusion` | `Optional[str]` | No | `None` | The conclusion reached after thinking |
| `depth` | `Optional[Literal['minimal', 'low', 'medium', 'high', 'deep']]` | No | `'medium'` | Reasoning depth level: 'minimal' (quick), 'low' (brief), 'medium' (standard), 'high' (thorough), 'deep' (exhaustive) |
| `analysis_type` | `Optional[Literal['problem', 'solution', 'tradeoff', 'risk', 'plan']]` | No | `None` | Type of analysis: 'problem' (root cause), 'solution' (approaches), 'tradeoff' (pros/cons), 'risk' (identify risks), 'plan' (execution plan) |

## How It Works

- Provides a dedicated structured scratchpad tool call so the model can record intermediate reasoning steps without external side effects.
- Included in the `smart` preset and `smart` category.

## Usage Example

```python
from logicore.tools.registry import execute_tool

result = execute_tool("think", {"thought": "<thought>"})
print("OK:", result.ok)
print("Output:", result.text)
```

## Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| **Validation error on arguments** | Passed arguments did not satisfy `ThinkParams`. | Check required parameter names and types in the Arguments table above. |

## Related

- [All Built-In Tools Index](./README.md)
- [Built-In Tools, Presets & Schema Budget](../builtin-tools-and-presets.md)
- [Permissions, Approvals & Parallelism](../permissions-and-parallelism.md)
