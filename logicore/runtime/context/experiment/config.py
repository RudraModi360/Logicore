"""Runtime configuration for the agent and its context budget policy."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Optional, Set, Tuple, Union


def parse_ctx_size(value: Union[int, str]) -> int:
    """Parse context window sizes like 131072, '32k', '128K', '1m', or '1M'."""
    if isinstance(value, int):
        return max(4096, value)
    raw = str(value).strip().lower().replace("_", "").replace(",", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km])?", raw)
    if not m:
        raise ValueError(f"invalid context size: {value!r} (expected e.g. 32k, 128k, 256k, 1m, or integer)")
    num = float(m.group(1))
    unit = m.group(2)
    if unit == "k":
        num *= 1024
    elif unit == "m":
        num *= 1024 * 1024
    return max(4096, int(num))


def _env_int(name: str) -> Optional[int]:
    val = os.environ.get(name, "").strip()
    return parse_ctx_size(val) if val else None


def _env_plain_int(name: str, default: int) -> int:
    val = os.environ.get(name, "").strip()
    try:
        return int(val) if val else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    val = os.environ.get(name, "").strip()
    try:
        return float(val) if val else default
    except ValueError:
        return default


def _env_str(name: str, default: str) -> str:
    return (os.environ.get(name) or "").strip().lower() or default


def _env_bool(name: str, default: bool = False) -> bool:
    val = (os.environ.get(name) or "").strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on")


def _default_home() -> str:
    """Where session state/transcripts live by default.

    Visible in the current workspace as ``./intelligent_agent/`` (transcripts
    at ``./intelligent_agent/sessions/<id>/transcript.jsonl``) instead of a
    hidden home-directory folder, so sessions are right in front of the user.
    ``AGENT_HOME`` still overrides.
    """
    env = os.environ.get("AGENT_HOME", "").strip()
    if env:
        return env
    return os.path.join(os.getcwd(), "intelligent_agent")


@dataclass
class Config:
    model: str = (
        (os.environ.get("AGENT_MODEL") or "").strip()
        or (os.environ.get("AZURE_OPENAI_MODEL") or os.environ.get("AZURE_MODEL")
            or os.environ.get("AZURE_DEPLOYMENT") or "").strip()
        or "default"
    )
    host: Optional[str] = os.environ.get("OLLAMA_HOST") or None
    provider: str = (
        os.environ.get("AGENT_PROVIDER")
        or ("llama-cpp" if (os.environ.get("AGENT_BASE_URL") or os.environ.get("LLAMA_CPP_BASE_URL")) else "logicore")
    ).strip().lower()
    base_url: Optional[str] = os.environ.get("AGENT_BASE_URL") or os.environ.get("LLAMA_CPP_BASE_URL") or None
    api_key: Optional[str] = os.environ.get("AGENT_API_KEY") or os.environ.get("LLAMA_CPP_API_KEY") or None
    num_ctx: int = parse_ctx_size(os.environ.get("AGENT_NUM_CTX") or "131072")  # 256k window default
    num_predict: Optional[int] = _env_int("AGENT_NUM_PREDICT")
    temperature: float = 0.2
    system_prompt: str = ""
    custom_instructions: str = ""
    request_timeout: float = 300.0

    # --- budget policy (fractions of the usable prompt space) ---
    safety_margin: float = 0.92       # token counting is approximate; keep 8% headroom
    trigger_ratio: float = 0.75       # start cleaning above this
    clear_target_ratio: float = 0.62  # step 3 aims for this
    keep_ratio: float = 0.35          # step 4 leaves roughly this much recent history
    keep_recent_units: Optional[int] = None  # newest tool exchanges never cleared (auto-scaled)

    # --- per-item caps (None = auto-derived from num_ctx in apply_context_scale) ---
    max_tool_chars: Optional[int] = None
    max_unit_ratio: float = 0.30      # all results of one model step share this much of the prompt
    max_user_ratio: float = 0.25      # a user message above this is spilled to a file
    max_summary_chars: Optional[int] = None
    max_episodic_chars: Optional[int] = None
    max_ledger_chars: Optional[int] = None
    max_notes_chars: Optional[int] = None
    max_note_chars: Optional[int] = None
    max_plan_chars: Optional[int] = None
    summary_tokens: Optional[int] = None
    read_default_lines: Optional[int] = None
    file_tracker_limit: Optional[int] = None
    workspace_snapshot_entries: Optional[int] = None
    clear_min_chars: Optional[int] = None
    clear_arg_chars: Optional[int] = None
    max_saved_items: Optional[int] = None
    max_urls_items: Optional[int] = None

    # --- loop & goal control ---
    max_steps_per_turn: int = 60
    soft_steps_per_turn: int = 25
    goal_checkpoint_interval: int = 8
    goal_stall_steps: int = 8
    parallel_read_workers: int = 4
    loop_warn: int = 3
    loop_stop: int = 5
    max_loop_pivots: int = 2
    loop_pivot_reflection: bool = True
    raise_on_llm_error: bool = False
    benign_exit1_commands: Tuple[str, ...] = ("grep", "egrep", "fgrep", "rg", "diff", "cmp", "test", "[")
    step_ledger_window: int = 8
    max_milestones: int = 12
    goal_followup_max_chars: int = 400
    step_health_window: int = 4
    step_failure_nudge_threshold: int = 2
    max_premature_finish_checks: int = 1
    enable_goal_loop: bool = True
    resume_step_ledger_carryover: int = 3

    # --- reasoning models (Qwen3.x via Splash / llama.cpp / vLLM) ---
    # How much chain-of-thought an assistant message echoes back on the next
    # request. Servers accept the reasoning text, which stops the model from
    # re-deriving the whole thought from scratch every turn.
    reasoning_echo_chars: int = 1200
    # A reply that is nothing but reasoning was truncated, not "empty". Retry it
    # with a larger budget and, after that, a capped thinking budget, instead of
    # aborting the run as an infrastructure failure.
    reasoning_retry_max: int = 2
    reasoning_retry_multiplier: int = 4
    reasoning_retry_effort: str = "minimal"   # Splash/llama.cpp reasoning_effort
    # User-selected reasoning effort for EVERY call ("", "low", "medium",
    # "high"). Empty = let the server decide. Sent as ``reasoning_effort``
    # (OpenAI-compatible field accepted by NVIDIA NIM, vLLM, llama.cpp/Splash
    # and Gemini's OpenAI-compat layer).
    reasoning_effort: str = ""

    # --- vision / images (only used when the active model accepts images) ---
    # "auto" = attempt when the adapter declares vision support, with a
    # strip-and-retry fallback if the endpoint rejects an image; "on"/"off"
    # force the attempt / never send pixels.
    vision: str = _env_str("AGENT_VISION", "auto")
    # Optional separate model id used ONLY for turns that carry images (e.g.
    # a vision-capable NIM model while the main chat model is text-only).
    # Empty = send images to the main model (with strip-and-retry fallback).
    vision_model: str = _env_str("AGENT_VISION_MODEL", "")
    image_detail: str = _env_str("AGENT_IMAGE_DETAIL", "auto")  # auto | high | low
    max_image_bytes: int = _env_plain_int("AGENT_MAX_IMAGE_BYTES", 10 * 1024 * 1024)
    max_image_edge_auto: int = _env_plain_int("AGENT_MAX_IMAGE_EDGE", 1568)
    max_image_edge_high: int = _env_plain_int("AGENT_MAX_IMAGE_EDGE_HIGH", 3072)
    max_images_per_message: int = _env_plain_int("AGENT_MAX_IMAGES", 4)
    max_image_ratio: float = 0.25   # share of prompt_limit one message's images may use
    image_jpeg_quality: int = _env_plain_int("AGENT_IMAGE_QUALITY", 82)

    # --- computer use (live desktop control; OFF unless opted in) ---
    # AGENT_COMPUTER=1 or the CLI --computer flag. When off, the computer
    # specs are not advertised to the model at all (token + safety).
    computer_enabled: bool = _env_bool("AGENT_COMPUTER", False)
    computer_screenshot_detail: str = _env_str("AGENT_COMPUTER_DETAIL", "auto")
    computer_max_actions: int = _env_plain_int("AGENT_COMPUTER_MAX_ACTIONS", 20)
    computer_batch_timeout: int = _env_plain_int("AGENT_COMPUTER_TIMEOUT", 60)
    computer_action_delay_ms: int = _env_plain_int("AGENT_COMPUTER_DELAY_MS", 120)
    computer_key_delay_ms: int = _env_plain_int("AGENT_COMPUTER_KEY_DELAY_MS", 8)
    computer_paste_threshold: int = _env_plain_int("AGENT_COMPUTER_PASTE_THRESHOLD", 80)
    computer_focus_timeout_s: int = _env_plain_int("AGENT_COMPUTER_FOCUS_TIMEOUT_S", 5)
    computer_abort_on_focus_loss: bool = _env_bool("AGENT_COMPUTER_ABORT_ON_FOCUS_LOSS", True)
    computer_keep_recent_screenshots: int = _env_plain_int("AGENT_COMPUTER_KEEP_SCREENSHOTS", 3)
    computer_verify_click_crop: str = _env_str("AGENT_COMPUTER_VERIFY_CROP", "on_noop")  # off | on_noop | always
    computer_max_type_chars: int = _env_plain_int("AGENT_COMPUTER_MAX_TYPE_CHARS", 5000)

    # --- computer visual overlay (macOS click-through HUD; active when computer_enabled=True) ---
    computer_overlay_enabled: bool = _env_bool("AGENT_COMPUTER_OVERLAY", True)
    computer_overlay_border_width: int = _env_plain_int("AGENT_OVERLAY_BORDER_WIDTH", 5)
    computer_overlay_border_color: str = _env_str("AGENT_OVERLAY_BORDER_COLOR", "#ff2d2d")
    computer_overlay_blink_hz: float = _env_float("AGENT_OVERLAY_BLINK_HZ", 1.4)
    computer_overlay_dot_radius: int = _env_plain_int("AGENT_OVERLAY_DOT_RADIUS", 14)
    computer_overlay_dot_duration_s: float = _env_float("AGENT_OVERLAY_DOT_DURATION_S", 1.2)
    computer_overlay_toast_duration_s: float = _env_float("AGENT_OVERLAY_TOAST_DURATION_S", 2.0)
    computer_overlay_hint_duration_s: float = _env_float("AGENT_OVERLAY_HINT_DURATION_S", 2.8)
    computer_overlay_position: str = _env_str("AGENT_OVERLAY_POSITION", "top-right")
    computer_overlay_hide_in_screenshots: bool = _env_bool("AGENT_OVERLAY_HIDE_IN_SCREENSHOTS", True)

    # --- computer sandbox & safety guardrails (config-driven) ---
    # Modes: "prompt" (allow safe, prompt with timeout on critical, hard-block credentials),
    # "strict" (auto-deny critical without prompting), "off" (disabled).
    computer_sandbox_enabled: bool = _env_bool("AGENT_COMPUTER_SANDBOX", True)
    computer_sandbox_mode: str = _env_str("AGENT_SANDBOX_MODE", "prompt")
    computer_approval_timeout_s: float = float(_env_plain_int("AGENT_SANDBOX_TIMEOUT_S", 30))
    computer_sandbox_gui_dialog: bool = _env_bool("AGENT_SANDBOX_GUI_DIALOG", True)
    computer_sandbox_allowlist_only: bool = _env_bool("AGENT_SANDBOX_ALLOWLIST_ONLY", False)
    computer_sandbox_workspace_only: bool = _env_bool("AGENT_SANDBOX_WORKSPACE_ONLY", False)
    computer_sandbox_policy_path: str = (os.environ.get("AGENT_SANDBOX_POLICY") or "").strip()
    computer_sandbox_allowed_apps: str = (os.environ.get("AGENT_SANDBOX_ALLOWED_APPS") or "").strip()
    computer_sandbox_comm_apps: str = (os.environ.get("AGENT_SANDBOX_COMM_APPS") or "").strip()
    computer_sandbox_gated_apps: str = (os.environ.get("AGENT_SANDBOX_GATED_APPS") or "").strip()
    computer_sandbox_blocked_apps: str = (os.environ.get("AGENT_SANDBOX_BLOCKED_APPS") or "").strip()
    computer_sandbox_gated_hotkeys: str = (os.environ.get("AGENT_SANDBOX_GATED_HOTKEYS") or "").strip()
    computer_sandbox_gated_url_patterns: str = (os.environ.get("AGENT_SANDBOX_GATED_URLS") or "").strip()
    computer_sandbox_gated_bash_patterns: str = (os.environ.get("AGENT_SANDBOX_GATED_BASH") or "").strip()

    # --- storage ---
    home: str = field(default_factory=_default_home)
    # 0 or negative keeps sessions indefinitely; positive values prune by age.
    retention_days: int = field(default_factory=lambda: _env_plain_int("AGENT_RETENTION_DAYS", 0))

    # --- tools ---
    bash_timeout: int = 30            # default seconds for one bash command
    bash_timeout_max: int = 300       # hard cap on a requested timeout
    bash_max_output_bytes: int = 1_000_000  # capture cap; larger output is truncated
    web_timeout: int = 10
    fetch_timeout: int = 20
    fetch_max_bytes: int = 3_000_000
    verbose: bool = False
    show_tools: bool = False         # Logicore renders tool calls via StreamEmitter
    show_context: bool = False       # Deviation #6: quiet unless opted in
    # Deviation (DEVIATIONS.md #6): transcripts/debug off unless opted in.
    save_transcripts: bool = False
    workspace_root: Optional[str] = None

    _explicit: Set[str] = field(default_factory=set, init=False, repr=False, compare=False)

    _DERIVED_FIELDS = (
        "num_predict", "keep_recent_units", "max_tool_chars", "max_summary_chars",
        "max_episodic_chars", "max_ledger_chars", "max_notes_chars", "max_note_chars",
        "max_plan_chars", "summary_tokens", "read_default_lines", "file_tracker_limit",
        "workspace_snapshot_entries", "clear_min_chars", "clear_arg_chars",
        "max_saved_items", "max_urls_items",
    )

    def __post_init__(self) -> None:
        self.num_ctx = parse_ctx_size(self.num_ctx)
        for name in self._DERIVED_FIELDS:
            if getattr(self, name) is not None:
                self._explicit.add(name)
        # ``model`` is not a derived field, but a provider that carries its own
        # default model (NVIDIA NIM, Azure deployments) needs to know the
        # difference between "nobody said" and "the caller asked for this one".
        if os.environ.get("AGENT_MODEL"):
            self._explicit.add("model")
        self.apply_context_scale()

    def apply_context_scale(self, num_ctx: Optional[Union[int, str]] = None) -> None:
        """Recompute all non-explicit budgets proportionally from ``num_ctx``."""
        if num_ctx is not None:
            self.num_ctx = parse_ctx_size(num_ctx)
        ctx = max(4096, int(self.num_ctx))

        def _set(name: str, value: int) -> None:
            if name not in self._explicit:
                setattr(self, name, value)

        # Output reserve: <= 25% of small windows, 8k at 32k-128k, 16k at 256k+
        if ctx >= 262_144:
            pred = 16_384
        elif ctx >= 32_768:
            pred = 8_192
        else:
            pred = max(1024, min(8_192, int(ctx * 0.25)))
        _set("num_predict", pred)

        usable_prompt = max(2000, int((ctx - int(self.num_predict or pred)) * self.safety_margin) - 2000)
        _set("max_tool_chars", max(4_000, min(48_000, int(usable_prompt * 0.10 * 3.2))))

        if ctx >= 262_144:
            _set("keep_recent_units", 16)
            _set("max_summary_chars", 12_000)
            _set("max_episodic_chars", 10_000)
            _set("summary_tokens", 4_000)
            _set("max_ledger_chars", 14_000)
            _set("max_notes_chars", 16_000)
            _set("max_note_chars", 1_500)
            _set("max_plan_chars", 3_000)
            _set("read_default_lines", 800)
            _set("file_tracker_limit", 40)
            _set("workspace_snapshot_entries", 120)
            _set("clear_min_chars", 3_000)
            _set("clear_arg_chars", 3_000)
            _set("max_saved_items", 20)
            _set("max_urls_items", 24)
        elif ctx >= 98_304:
            _set("keep_recent_units", 8)
            _set("max_summary_chars", 8_000)
            _set("max_episodic_chars", 6_000)
            _set("summary_tokens", 2_800)
            _set("max_ledger_chars", 10_000)
            _set("max_notes_chars", 10_000)
            _set("max_note_chars", 1_200)
            _set("max_plan_chars", 2_400)
            _set("read_default_lines", 450)
            _set("file_tracker_limit", 24)
            _set("workspace_snapshot_entries", 80)
            _set("clear_min_chars", 1_500)
            _set("clear_arg_chars", 1_500)
            _set("max_saved_items", 16)
            _set("max_urls_items", 20)
        elif ctx >= 24_576:
            _set("keep_recent_units", 4)
            _set("max_summary_chars", 4_000)
            _set("max_episodic_chars", 3_500)
            _set("summary_tokens", 1_800)
            _set("max_ledger_chars", 4_500)
            _set("max_notes_chars", 3_000)
            _set("max_note_chars", 500)
            _set("max_plan_chars", 1_500)
            _set("read_default_lines", 250)
            _set("file_tracker_limit", 12)
            _set("workspace_snapshot_entries", 40)
            _set("clear_min_chars", 500)
            _set("clear_arg_chars", 600)
            _set("max_saved_items", 8)
            _set("max_urls_items", 10)
        else:
            _set("keep_recent_units", 3)
            _set("max_summary_chars", 3_000)
            _set("max_episodic_chars", 2_500)
            _set("summary_tokens", 1_500)
            _set("max_ledger_chars", 3_500)
            _set("max_notes_chars", 2_500)
            _set("max_note_chars", 500)
            _set("max_plan_chars", 1_200)
            _set("read_default_lines", 150)
            _set("file_tracker_limit", 10)
            _set("workspace_snapshot_entries", 30)
            _set("clear_min_chars", 500)
            _set("clear_arg_chars", 600)
            _set("max_saved_items", 6)
            _set("max_urls_items", 8)
