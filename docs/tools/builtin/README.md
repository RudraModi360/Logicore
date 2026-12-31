# Built-In Tools Reference (46 Tools)

Individual specification sheets for every built-in tool in Logicore V3—covering exact Pydantic arguments, safety flags, risk tiers, internal behavior, usage examples, and troubleshooting.

- Back to [Tools, Approvals & Parallelism](../README.md) · [Built-In Tools & Presets](../builtin-tools-and-presets.md)

## Category: `cron`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `add_cron_job` | `AddCronJobTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | No | [add_cron_job.md](./add_cron_job.md) |
| `list_cron_jobs` | `ListCronJobsTool` | `SAFE_TOOLS (safe)` | No | [list_cron_jobs.md](./list_cron_jobs.md) |
| `remove_cron_job` | `RemoveCronJobTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | No | [remove_cron_job.md](./remove_cron_job.md) |
| `get_crons` | `GetCronsTool` | `SAFE_TOOLS (safe)` | No | [get_crons.md](./get_crons.md) |

## Category: `document`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `read_document` | `ReadDocumentTool` | `SAFE_TOOLS (safe)` | Yes | [read_document.md](./read_document.md) |
| `convert_document` | `ConvertDocumentTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | No | [convert_document.md](./convert_document.md) |

## Category: `execution`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `bash` | `BashTool` | `DANGEROUS_TOOLS (critical)` | Dynamic | [bash.md](./bash.md) |

## Category: `filesystem`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `read_file` | `ReadFileTool` | `SAFE_TOOLS (safe)` | Yes | [read_file.md](./read_file.md) |
| `write_file` | `WriteFileTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | No | [write_file.md](./write_file.md) |
| `write_file_chunked` | `WriteFileChunkedTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | No | [write_file_chunked.md](./write_file_chunked.md) |
| `edit_file` | `EditFileTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | No | [edit_file.md](./edit_file.md) |
| `delete_file` | `DeleteFileTool` | `DANGEROUS_TOOLS (critical)` | No | [delete_file.md](./delete_file.md) |
| `list_files` | `ListFilesTool` | `SAFE_TOOLS (safe)` | Yes | [list_files.md](./list_files.md) |
| `search_files` | `SearchFilesTool` | `SAFE_TOOLS (safe)` | Yes | [search_files.md](./search_files.md) |
| `search_text` | `SearchTextTool` | `SAFE_TOOLS (safe)` | Yes | [search_text.md](./search_text.md) |

## Category: `git`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `git_command` | `GitCommandTool` | `DANGEROUS_TOOLS (critical)` | No | [git_command.md](./git_command.md) |

## Category: `media`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `media_search` | `MediaSearchTool` | `SAFE_TOOLS (safe)` | Yes | [media_search.md](./media_search.md) |

## Category: `memory`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `update_plan` | `UpdatePlanTool` | `SAFE_TOOLS (safe)` | No | [update_plan.md](./update_plan.md) |
| `mark_milestone` | `MarkMilestoneTool` | `SAFE_TOOLS (safe)` | No | [mark_milestone.md](./mark_milestone.md) |
| `save_note` | `SaveNoteTool` | `SAFE_TOOLS (safe)` | No | [save_note.md](./save_note.md) |
| `search_history` | `SearchHistoryTool` | `SAFE_TOOLS (safe)` | Yes | [search_history.md](./search_history.md) |
| `read_history` | `ReadHistoryTool` | `SAFE_TOOLS (safe)` | Yes | [read_history.md](./read_history.md) |

## Category: `plan`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `enter_plan_mode` | `EnterPlanModeTool` | `Heuristic / BaseTool hooks` | Dynamic | [enter_plan_mode.md](./enter_plan_mode.md) |
| `submit_plan` | `SubmitPlanTool` | `Heuristic / BaseTool hooks` | Dynamic | [submit_plan.md](./submit_plan.md) |
| `exit_plan_mode` | `ExitPlanModeTool` | `Heuristic / BaseTool hooks` | Dynamic | [exit_plan_mode.md](./exit_plan_mode.md) |
| `update_plan_progress` | `UpdatePlanProgressTool` | `Heuristic / BaseTool hooks` | Dynamic | [update_plan_progress.md](./update_plan_progress.md) |
| `view_plan` | `ViewPlanTool` | `Heuristic / BaseTool hooks` | Dynamic | [view_plan.md](./view_plan.md) |

## Category: `process`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `list_processes` | `ListProcessesTool` | `Heuristic / BaseTool hooks` | Yes | [list_processes.md](./list_processes.md) |
| `kill_process` | `KillProcessTool` | `Heuristic / BaseTool hooks` | No | [kill_process.md](./kill_process.md) |
| `get_process_info` | `GetProcessInfoTool` | `Heuristic / BaseTool hooks` | Yes | [get_process_info.md](./get_process_info.md) |
| `get_process_output` | `GetProcessOutputTool` | `Heuristic / BaseTool hooks` | Yes | [get_process_output.md](./get_process_output.md) |
| `tail_process_output` | `TailProcessOutputTool` | `Heuristic / BaseTool hooks` | Yes | [tail_process_output.md](./tail_process_output.md) |
| `watch_process` | `WatchProcessTool` | `Heuristic / BaseTool hooks` | No | [watch_process.md](./watch_process.md) |

## Category: `skill`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `load_skill` | `LoadSkillTool` | `SAFE_TOOLS (safe)` | Yes | [load_skill.md](./load_skill.md) |

## Category: `smart`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `bash` | `BashTool` | `DANGEROUS_TOOLS (critical)` | Dynamic | [bash.md](./bash.md) |
| `datetime` | `DateTimeTool` | `Heuristic / BaseTool hooks` | Yes | [datetime.md](./datetime.md) |
| `notes` | `NotesTool` | `Heuristic / BaseTool hooks` | No | [notes.md](./notes.md) |
| `think` | `ThinkTool` | `Heuristic / BaseTool hooks` | No | [think.md](./think.md) |

## Category: `task`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `task_create` | `TaskCreateTool` | `SAFE_TOOLS (safe)` | Dynamic | [task_create.md](./task_create.md) |
| `task_get` | `TaskGetTool` | `SAFE_TOOLS (safe)` | Dynamic | [task_get.md](./task_get.md) |
| `task_update` | `TaskUpdateTool` | `SAFE_TOOLS (safe)` | Dynamic | [task_update.md](./task_update.md) |
| `task_list` | `TaskListTool` | `SAFE_TOOLS (safe)` | Dynamic | [task_list.md](./task_list.md) |
| `task_next` | `TaskNextTool` | `SAFE_TOOLS (safe)` | Dynamic | [task_next.md](./task_next.md) |

## Category: `vision`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `view_image` | `ViewImageTool` | `SAFE_TOOLS (safe)` | Yes | [view_image.md](./view_image.md) |

## Category: `web`

| Tool | Class | Risk Tier | Read-Only | Spec |
| :--- | :--- | :--- | :---: | :--- |
| `web_search` | `WebSearchTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | Yes | [web_search.md](./web_search.md) |
| `image_search` | `ImageSearchTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | Yes | [image_search.md](./image_search.md) |
| `url_fetch` | `UrlFetchTool` | `APPROVAL_REQUIRED_TOOLS (approval)` | Yes | [url_fetch.md](./url_fetch.md) |
