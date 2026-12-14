# Import deviations from /Users/rudram/Desktop/Experiments/context_agent

Source copied 2026-12-13 into `logicore/runtime/context/experiment/`
(subtree: `context/`, `state/`, `storage/`, `utilities/`, plus
`config.py`, `llm/{errors,reply}.py`, `tools/{result,constants}.py` —
the minimum the context subsystem imports).

Every deviation from the source tree is listed here; all other files are
byte-identical to the source at copy time.

1. **Location/import prefix.** Files live under
   `logicore.runtime.context.experiment.*`; internal relative imports
   (`..config`, `..state`, …) are unchanged because the subtree layout
   is preserved.
2. **`experiment/__init__.py` is new and minimal.** The source package
   `__init__` loads `.env` before importing `Config` and eagerly
   re-exports the agent/tools/LLM stack (hard-importing `requests`).
   Logicore integration must not do either on import.
3. **`llm/__init__.py` / `tools/__init__.py` are empty.** Source
   `tools/__init__` was docstring-only; source `llm/__init__` re-exported
   adapters that Logicore deliberately does not use.
4. **Workspace root injectable (`context/view.py`).** `_workspace_snapshot`
   used `os.getcwd()` unconditionally. It now accepts
   `ContextView(..., workspace_root=<cfg.workspace_root or cwd>)`.
   Default behavior unchanged when unset.
5. **Multimodal/passthrough keys in ` clean_message` (`context/message.py`).**
   If a history message carries `_meta["parts"]` (original content-parts
   list, set by the Logicore adapter) or a top-level `gemini_content` /
   `tool_call_ids`, `clean_message` emits them instead of dropping them.
   Text-only messages are unaffected. This is the Phase-1 vision guard;
   full multimodal strategy support is backlog B1.
6. **`save_transcripts` config field (`config.py`).** Added
   `save_transcripts: bool = False`. The Logicore adapter
   (`experiment_adapter.py`) sets it from `Agent(save_transcripts=...)`
   or the `LOGICORE_SAVE_TRANSCRIPTS` env var (env wins when set). When
   false (default), the adapter suppresses SessionStore transcript /
   episodic-archive / context-event file writes (sequence counters still
   advance in memory) and writes no debug dumps. When true, additionally
   per-prepare wire dumps and summarizer-call captures are written under
   the session's `debug/` directory. Spill files are always written —
   clear/emergency stubs reference them mid-session.
