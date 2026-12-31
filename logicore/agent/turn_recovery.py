"""Turn recovery controller: reasoning echo, truncation/server-cap recovery, pivots, and goal guards.

Directly ported from ``context_agent/agent.py`` for clean orchestration inside
Logicore's ``ChatOrchestrator`` without duplicating the core logic.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from logicore.agent.tool_call_parser import strip_stray_tool_markup
from logicore.gateway.errors import is_truncated_reason
from logicore.runtime.context.experiment.utilities.text import clip

MAX_NARRATED_RETRIES = 2
MAX_FREE_BOOKKEEPING = 6
MAX_CONSECUTIVE_SAME_RESPONSE = 3

_FILE_WRITE_TOOLS = frozenset({
    "write_file", "write_file_chunked", "edit_file", "append_file", "patch_file",
})

# High-bar match for replies that announce an imminent tool action instead of
# calling the tool.
_NEXT_STEP_RE = re.compile(
    r"(?:^|[\n.!?]\s*)"
    r"(?:(?:now|next|first|then|also|just|briefly|quickly)\s*,?\s+){0,2}"
    r"(?:let\s+me|let's|let\s+us|i(?:['’]\s*ll|\s+will)|(?:i\s+am|we\s+are)\s+going\s+to)\s+"
    r"(?:(?:now|next|first|then|also|just|briefly|quickly)\s*,?\s+){0,2}"
    r"(?:write|create|check|run|read|install|build|scaffold|update|start|look|verify|"
    r"set\s+up|add|try|execute|generate|modify|delete|move|copy|fetch|search|inspect|"
    r"explore|open|save|edit|test|configure|implement|continue|pull|clean)\b",
    re.IGNORECASE,
)


def is_file_write_tool(name: str) -> bool:
    return str(name or "").strip().lower() in _FILE_WRITE_TOOLS


def announces_next_step(text: str) -> bool:
    """Whether a prose reply only announces (or ends by announcing) the next action."""
    stripped = (text or "").strip()
    if not stripped:
        return False
    if len(stripped) <= 400:
        return bool(_NEXT_STEP_RE.search(stripped))
    if len(stripped) > 2000:
        return False
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    tail = lines[-1] if lines else ""
    if len(tail) > 350:
        parts = re.split(r"(?<=[.!?])\s+", tail)
        tail = parts[-1].strip() if parts else ""
    if not tail or len(tail) > 350:
        return False
    return bool(_NEXT_STEP_RE.search(tail))


def is_incomplete_output_error(exc: BaseException) -> bool:
    return type(exc).__name__ == "IncompleteOutput"


def is_server_capped_error(exc: BaseException) -> bool:
    return bool(getattr(exc, "server_capped", False))


def is_reasoning_only_reply(content: str, tool_calls: Any, reasoning: Optional[str]) -> bool:
    return not (content or "").strip() and not tool_calls and bool((reasoning or "").strip())


def is_truncated_reply(finish_reason: Optional[str], server_capped: bool = False) -> bool:
    return bool(server_capped or is_truncated_reason(finish_reason))


def capped_retry_budget(
    thinking_retries: int,
    prompt_est: int,
    *,
    num_ctx: int = 128000,
    base_tokens: Optional[int] = None,
    default_num_predict: int = 8192,
    multiplier: int = 4,
) -> int:
    """Grow retry output budget without exceeding ``num_ctx - prompt_est - 256``."""
    base = max(int(default_num_predict or 8192), int(base_tokens or 0))
    desired = int(base * (int(multiplier or 4) ** max(1, int(thinking_retries))))
    ctx = max(1024, int(num_ctx or 128000))
    headroom = max(256, ctx - max(0, int(prompt_est)) - 256)
    return max(256, min(desired, ctx, headroom))


def server_cap_nudge(exc: Any, cap: int) -> str:
    """Actionable in-turn recovery prompt when a hard server output ceiling fires."""
    cap_label = f"~{cap}" if cap else "the provider's hard"
    rz_tokens = int(getattr(exc, "reasoning_tokens", None) or 0)
    tool_names = [str(n) for n in (getattr(exc, "partial_tool_names", None) or []) if n]
    partial_text = str(getattr(exc, "partial_text", "") or "").strip()
    is_write = any(is_file_write_tool(n) for n in tool_names)
    lines = [
        f"[OUTPUT LIMIT RECOVERY · hard per-request cap of {cap_label} output tokens]",
        "The provider stopped the previous response at its hard per-request output ceiling "
        "(this ceiling covers reasoning + text + tool-call arguments combined). "
        "Do NOT retry the same large single-shot request.",
    ]
    if tool_names:
        lines.append(f"Truncated tool call(s) (NOT executed): {', '.join(tool_names)}.")
    if cap and rz_tokens >= int(cap * 0.45):
        lines.append(
            f"Reasoning consumed {rz_tokens} of {cap} output tokens. "
            "Keep your next reasoning brief and emit the tool call directly."
        )
    if is_write or (not tool_names and len(partial_text) > 1500):
        lines.append(
            "Next action: for large files (>~200 lines or dense Indic/Unicode text), call "
            "`write_file_chunked(path=..., contract=..., sections=[...])` so 3-4+ smaller sections "
            "are generated in parallel across separate requests sharing one contract — or write "
            "sequentially with `write_file(overwrite=true)` for chunk 1 and `write_file(append=true)` "
            "for subsequent chunks."
        )
    else:
        lines.append(
            "Next action: keep reasoning concise and emit your next tool call or a tight, complete final answer directly."
        )
    if partial_text and not tool_names:
        lines.append(
            f"Your previous draft emitted {len(partial_text)} chars of prose before cutting off. "
            "Deliver a tighter, complete response (or write long deliverables to a file via `write_file_chunked`)."
        )
    return "\n".join(lines)


def incomplete_output_nudge(
    exc: Any,
    retry_budget: Optional[int],
    retry_effort: Optional[str],
) -> str:
    """Concise recovery nudge for budget-raisable ``IncompleteOutput`` errors."""
    tool_names = [str(n) for n in (getattr(exc, "partial_tool_names", None) or []) if n]
    out_tokens = int(getattr(exc, "output_tokens", None) or 0)
    rz_tokens = int(getattr(exc, "reasoning_tokens", None) or 0)
    budget_note = f" (budget raised to {retry_budget}" if retry_budget else " (retrying"
    budget_note += f", effort={retry_effort})" if retry_effort else ")"
    lines = [f"[OUTPUT LIMIT RECOVERY{budget_note}] Previous step hit max_output_tokens before finishing."]
    if tool_names:
        lines.append(f"Truncated tool call(s) (NOT executed): {', '.join(tool_names)}.")
    if out_tokens and rz_tokens >= int(out_tokens * 0.45):
        lines.append(
            f"Reasoning consumed {rz_tokens} of {out_tokens} output tokens. "
            "Keep reasoning minimal and act directly."
        )
    if any(is_file_write_tool(n) for n in tool_names):
        lines.append("Split large writes with `write_file_chunked` or sequential `write_file(append=true)`.")
    else:
        lines.append("Keep reasoning brief and emit your next tool call or complete final answer directly.")
    return "\n".join(lines)


def truncated_nudge(num_predict: int, effort: Optional[str]) -> str:
    """Nudge for a reasoning-only reply cut off mid-thought."""
    capped = " with a capped thinking effort" if effort else ""
    return (
        "Your previous turn was cut off while you were still reasoning: only "
        "your chain-of-thought came through, so no tool ran. "
        f"The output budget is now {num_predict} tokens{capped}. Do NOT keep thinking - "
        "decide with what you already know and emit the next tool call in your very first line. "
        "If the task is finished, give the final answer instead of a tool call."
    )


def truncated_content_nudge() -> str:
    return (
        "Your previous output was truncated before completing. "
        "Emit your next tool call directly in your first line, or "
        "give a concise complete final answer."
    )


def empty_reply_nudge() -> str:
    return "Your last reply was empty. Continue with a tool call, or give your final answer."


def narrated_next_step_nudge() -> str:
    return (
        "You described your next step instead of taking it: that reply contained no tool call. "
        "Emit the tool call now, in your first line. If the task really is finished, say so "
        "explicitly and give the final answer instead."
    )


def approach_pivot_blocked_nudge() -> str:
    return (
        "[APPROACH PIVOT] Your previous tool call was blocked for repeating without progress. "
        "Do NOT retry a cosmetic variation of that same call. "
        "Switch to a genuinely different approach (different tool, different parameters/scope, "
        "or smaller incremental step) to move the goal forward."
    )


def should_echo_reasoning(*, loop_triggered: bool = False, parrot_detected: bool = False) -> bool:
    """Keep latest-turn-only reasoning echo during normal progress; drop on loop/parrot."""
    return not loop_triggered and not parrot_detected


def unchecked_plan_items(state: Any) -> List[str]:
    if state is None:
        return []
    goal = getattr(state, "goal", None) or {}
    if goal.get("milestones"):
        pending = state.pending_milestones() if hasattr(state, "pending_milestones") else []
        return [f"[{m['id']}:{m['status']}] {m['text']}" for m in pending]
    plan = getattr(state, "plan", "") or ""
    if not plan:
        return []
    return [
        ln.strip()
        for ln in plan.splitlines()
        if re.match(r"^\s*(?:[-*]|\d+\.)\s+\[\s\]", ln)
    ]


def step_health_prompt(
    health: Dict[str, Any],
    state: Any = None,
    *,
    has_mark_milestone: bool = False,
) -> str:
    consec = int(health.get("consecutive_unproductive") or 0)
    blocker_clause = (
        "call mark_milestone(mark_id=..., mark_status='blocked', evidence='...') and explain clearly."
        if has_mark_milestone
        else "clearly explain the blocker and what you tried instead of repeating."
    )
    parts = [
        f"[STEP CHECK · {consec} consecutive unproductive step(s)]",
        "Your recent steps failed, were blocked, or made no progress. Do NOT repeat the same failing call or pattern.",
        f"Choose a different strategy now: try an alternative tool/method, inspect the root cause, or — if a milestone is genuinely unachievable — {blocker_clause}",
    ]
    recent = health.get("recent") or []
    if recent:
        lines = []
        for entry in recent[-4:]:
            delta = f" — {entry['delta']}" if entry.get("delta") else ""
            tgt = f"({entry['target']})" if entry.get("target") else ""
            lines.append(f"- S{entry['step']} {entry['tool']}{tgt}: [{entry['outcome']}]{delta}")
        parts.append("Recent step outcomes:\n" + "\n".join(lines))
    pending = unchecked_plan_items(state)
    if pending:
        parts.append("Pending milestones:\n" + "\n".join(pending[:5]))
    return "\n".join(parts)


def premature_finish_reason(
    state: Any,
    steps: int,
    soft_steps: int,
    last_newly_blocked: int,
    *,
    enable_goal_loop: bool = True,
    step_failure_nudge_threshold: int = 2,
    open_tasks_count: int = 0,
) -> Optional[str]:
    health = state.recent_step_health() if (state is not None and hasattr(state, "recent_step_health")) else {}
    if health.get("all_milestones_completed") and last_newly_blocked == 0 and not health.get("has_unresolved_failure"):
        return None
    pending = unchecked_plan_items(state)
    if pending:
        return f"{len(pending)} plan item(s) are still unchecked"
    if open_tasks_count > 0:
        return f"{open_tasks_count} tracked task(s) are still open"
    if last_newly_blocked > 0:
        return "the last step's tool call(s) were loop-blocked with no progress since"
    if (
        enable_goal_loop
        and health.get("has_unresolved_failure")
        and int(health.get("consecutive_unproductive") or 0) >= max(2, int(step_failure_nudge_threshold or 2))
    ):
        return "recent steps failed repeatedly without resolution or explicit blocker status"
    if soft_steps > 0 and steps >= soft_steps:
        return f"the turn is past the soft step budget ({steps}/{soft_steps})"
    return None


def premature_finish_prompt(
    state: Any,
    files: Any,
    steps: int,
    soft_steps: int,
    last_newly_blocked: int,
    *,
    enable_goal_loop: bool = True,
    step_failure_nudge_threshold: int = 2,
    open_tasks_count: int = 0,
) -> str:
    reason = premature_finish_reason(
        state,
        steps,
        soft_steps,
        last_newly_blocked,
        enable_goal_loop=enable_goal_loop,
        step_failure_nudge_threshold=step_failure_nudge_threshold,
        open_tasks_count=open_tasks_count,
    ) or "goal not verified"
    parts = [
        "[VERIFY BEFORE FINISHING]",
        f"You tried to give a final answer, but it is not acceptable yet: {reason}.",
        "Inspection or research alone is not completion when the request asks to build, create, fix, or edit something.",
        "If any deliverable is missing or unverified, continue NOW with the highest-value tool call toward it "
        "(or mark an unachievable milestone via mark_milestone with mark_status='blocked' and evidence). "
        "Only if every deliverable is complete and verified, repeat your final answer.",
    ]
    pending = unchecked_plan_items(state)
    if pending:
        parts.append("Pending milestones / plan items:\n" + "\n".join(pending[:5]))
    if files is not None and hasattr(files, "records"):
        touched = [rec for rec in files.records.values() if rec.created or rec.writes or rec.edits]
        if touched:
            names = ", ".join(files._short_path(r.path) for r in touched[:5])
            parts.append(f"Files created/modified so far: {names}")
        else:
            parts.append("No files have been created or modified yet in this session.")
    if state is not None and hasattr(state, "active_goal_text"):
        goal_txt = state.active_goal_text(280)
        if goal_txt:
            parts.append(f"Goal: {goal_txt}")
    return "\n".join(parts)


def goal_check_prompt(
    state: Any,
    step: int,
    max_steps: int,
    soft_steps: int,
    stalled: int,
    stall_limit: int,
    *,
    turn_mutations: int = 0,
    escalated: bool = False,
) -> str:
    health = state.recent_step_health() if (state is not None and hasattr(state, "recent_step_health")) else {}
    parts = [f"[GOAL CHECK · step {step}/{max_steps} (soft budget {soft_steps})]"]
    if health.get("all_milestones_completed"):
        parts.append(
            "All planned milestones are already marked completed. "
            "Stop taking extra tool calls and give your concise final answer now."
        )
    else:
        parts.extend([
            "Evaluate whether the user's goal is already complete and verified:",
            "- If DONE: only when you can name the verified deliverable/result. Reading or inspecting files does "
            "not by itself finish a request to build, create, fix, or edit something — then give your final answer.",
            "- If NOT DONE: take only the highest-value remaining action(s) (batch independent read-only inspections in parallel where helpful).",
        ])
    if state is not None and hasattr(state, "active_goal_text"):
        goal_txt = state.active_goal_text(280)
        if goal_txt:
            parts.append(f"Goal: {goal_txt}")
    pending = unchecked_plan_items(state)
    if pending:
        parts.append("Unchecked plan items:\n" + "\n".join(pending[:5]))
    if stalled > 0:
        parts.append(
            f"Notice: {stalled} recent step(s) surfaced nothing new (duplicates, errors, or empty results)."
        )
    if escalated:
        parts.append(
            "ESCALATED GOAL CHECK: recent steps keep surfacing nothing new. "
            "Stop inspecting files/targets you already have or that were just blocked. "
            "Your next call must create/edit the deliverable, verify a different target, "
            "or finish — repeated inspection of the same lines will be blocked."
        )
    if turn_mutations == 0 and not health.get("all_milestones_completed"):
        parts.append(
            "You have not created or modified any file yet in this turn. Inspection is not the "
            "deliverable: unless one specific unknown still blocks you, transition to building NOW — "
            "write/create the first deliverable file in your next step, then verify it."
        )
    return "\n".join(parts)


def build_pivot_summary_lines(
    reason: str,
    attempts: List[str],
    pivot_index: int,
    max_pivots: int,
    *,
    state: Any = None,
) -> List[str]:
    summary_lines = [
        f"[APPROACH PIVOT {pivot_index}/{max_pivots}]",
        f"You are stuck in a repeating loop ({reason}).",
    ]
    if attempts:
        summary_lines.append("Repeated attempts:\n" + "\n".join(f"- {a}" for a in attempts[:6]))
    elif state is not None and getattr(state, "step_ledger", None):
        recent_issues = [
            f"- S{e['step']} {e['tool']}({e.get('target', '')}): [{e['outcome']}] {e.get('delta', '')}".rstrip()
            for e in state.step_ledger[-5:]
            if e.get("outcome") in ("failed", "blocked", "no-op")
        ]
        if recent_issues:
            summary_lines.append("Recent unproductive steps:\n" + "\n".join(recent_issues))
    visual = getattr(state, "visual", None) if state is not None else None
    if visual is not None and hasattr(visual, "repeated_failures"):
        bad_ui = visual.repeated_failures(min_count=2)
        if bad_ui:
            ui_lines = [
                f"- {b.get('app') or '?'} {b.get('action')} rel({b.get('x')},{b.get('y')}): "
                f"{b['count']}x {b.get('last_effect')} (roi_diff={b.get('last_roi_diff')}%)"
                for b in bad_ui[:6]
            ]
            summary_lines.append("Unresponsive visual targets (do NOT retry blindly):\n" + "\n".join(ui_lines))
    return summary_lines


def build_reflection_prompt(summary_lines: List[str]) -> str:
    return "\n".join(summary_lines + [
        "Tools are temporarily paused for this single internal recovery step.",
        "Do NOT give the final answer to the user task yet (ignore any user output-format constraint for this internal note).",
        "In 3 concise bullets (no tool calls yet):",
        "1. Root cause: why did the repeated approach fail or stall?",
        "2. Different approach: what fundamentally different strategy avoids that failure "
        "(e.g., different tool, smaller incremental steps, verifying assumptions, or changing scope/parameters)?",
        "3. Immediate next action: what is the single smallest concrete step to execute next?",
    ])


def sanitize_reflection_text(raw_text: str) -> str:
    """Strip think blocks & tool markup; ignore leaked bare guesses (<15 chars)."""
    from logicore.runtime.context.experiment.utilities.text import strip_think

    candidate = strip_stray_tool_markup(strip_think(raw_text or "")).strip()
    return candidate if len(candidate) >= 15 else ""


def build_pivot_execute_prompt(
    summary_lines: List[str],
    pivot_index: int,
    max_pivots: int,
    pivot_plan: str,
) -> str:
    if pivot_plan:
        return (
            f"[APPROACH PIVOT {pivot_index}/{max_pivots} — EXECUTE NEW PLAN] "
            "Tools are re-enabled. Execute step (3) of your new approach above now. "
            "Do NOT repeat the previously failing/blocked pattern."
        )
    return "\n".join(summary_lines + [
        "Do NOT repeat the failing pattern above. Choose a fundamentally different strategy "
        "(different tool, smaller incremental steps, or different parameters/scope) and execute its first step now."
    ])


def build_wrap_up_prompt(
    reason: str,
    *,
    state: Any = None,
    attempts: Optional[List[str]] = None,
) -> str:
    note = f"Stop using tools now ({reason}). Reply briefly: what is done, what remains, and the best next step."
    pending = unchecked_plan_items(state)
    if pending:
        note += " Pending milestones:\n" + "\n".join(pending[:5])
    if attempts and ("recurring" in reason or "environment/tool failure" in reason):
        note += (
            " Attempts explored so far:\n"
            + "\n".join(f"- {a}" for a in attempts)
            + "\nBrief the issue, what you tried (paths explored), what remains, and the "
            "best next step. Do not claim success for work that is not verified."
        )
    return note


def mechanical_wrap_up(reason: str, *, files: Any = None, state: Any = None) -> str:
    parts = [f"Stopped early ({reason}). Current progress on disk:"]
    if files is not None and getattr(files, "records", None):
        touched = sorted(files.records.values(), key=lambda r: r.last_ts, reverse=True)
        if touched:
            items = []
            for rec in touched[:10]:
                actions = []
                if rec.created:
                    actions.append("created")
                if rec.writes:
                    actions.append(f"written x{rec.writes}")
                if rec.edits:
                    actions.append(f"edited x{rec.edits}")
                tag = ", ".join(actions) if actions else "read"
                items.append(f"- {files._short_path(rec.path)} ({tag})")
            parts.append("Files:\n" + "\n".join(items))
    if state is not None:
        milestones = ((getattr(state, "goal", None) or {}).get("milestones") or [])
        if milestones:
            m_lines = []
            for m in milestones:
                ev = f" ({m['evidence']})" if m.get("evidence") else ""
                m_lines.append(f"- [{m['id']}:{m['status']}] {m['text']}{ev}")
            parts.append("Milestones:\n" + "\n".join(m_lines))
        elif getattr(state, "plan", ""):
            parts.append("Plan:\n" + clip(state.plan, 800))
        ledger = getattr(state, "step_ledger", None) or []
        recent_issues = [e for e in ledger[-4:] if e.get("outcome") in ("failed", "blocked", "no-op")]
        if recent_issues:
            i_lines = [
                f"- S{e['step']} {e['tool']}: [{e['outcome']}] {e.get('delta', '')}".rstrip()
                for e in recent_issues
            ]
            parts.append("Recent step issues:\n" + "\n".join(i_lines))
        notes = getattr(state, "notes", None) or {}
        if notes:
            parts.append("Notes:\n" + "\n".join(f"- {k}: {clip(v, 200)}" for k, v in notes.items()))
    parts.append("Progress is saved in context; say 'continue' to keep going.")
    return "\n\n".join(parts)


def record_turn_outcome(state: Any, status: str, reason: str, steps: int) -> Dict[str, Any]:
    health = state.recent_step_health() if (state is not None and hasattr(state, "recent_step_health")) else {}
    outcome = {
        "status": status,
        "reason": reason,
        "steps": int(steps),
        "milestones": dict(health.get("milestone_summary") or {}),
        "unproductive_streak": int(health.get("consecutive_unproductive") or 0),
    }
    if state is not None:
        state.last_turn_outcome = outcome
    return outcome


@dataclass
class TurnRecoveryController:
    """Mutable per-turn recovery & goal-loop state matching ``context_agent/agent.py``."""

    max_steps: int = 25
    soft_steps: int = 25
    goal_checkpoint_interval: int = 8
    goal_stall_steps: int = 8
    enable_goal_loop: bool = True
    step_failure_nudge_threshold: int = 2
    max_premature_finish_checks: int = 1
    max_loop_pivots: int = 2
    loop_pivot_reflection: bool = True
    reasoning_retry_max: int = 2
    reasoning_retry_multiplier: int = 4
    reasoning_retry_effort: str = "minimal"
    default_num_predict: int = 8192
    num_ctx: int = 128000
    max_consecutive_same_response: int = MAX_CONSECUTIVE_SAME_RESPONSE

    # Counters
    steps: int = 0
    free_bookkeeping: int = 0
    empties: int = 0
    thinking_retries: int = 0
    server_cap_retries: int = 0
    stalled: int = 0
    narrated: int = 0
    premature_retries: int = 0
    pivots_used: int = 0
    last_newly_blocked: int = 0
    last_step_nudge_streak: int = 0
    turn_mutations: int = 0
    retry_budget: Optional[int] = None
    retry_effort: Optional[str] = None
    last_response_hash: Optional[str] = None
    consecutive_same_response: int = 0
    server_output_cap: Optional[int] = None
    partial_reply: Optional[Dict[str, Any]] = None
    last_outcome: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        raw_soft = int(self.soft_steps or 0)
        self.soft_steps = raw_soft if 0 < raw_soft < int(self.max_steps or 1) else 0
        self.goal_checkpoint_interval = max(1, int(self.goal_checkpoint_interval or 8))
        self.goal_stall_steps = max(2, int(self.goal_stall_steps or 8))
        self.step_failure_nudge_threshold = max(2, int(self.step_failure_nudge_threshold or 2))

    def maybe_pre_step_ephemeral(
        self,
        state: Any,
        *,
        available_tools: Optional[set[str]] = None,
    ) -> Optional[str]:
        """Compute step-health, goal-check, or step-4 plan nudge for the upcoming step."""
        ephemeral: Optional[str] = None
        has_mark_ms = bool(available_tools and "mark_milestone" in available_tools)
        has_update_plan = bool(available_tools and "update_plan" in available_tools)
        if self.enable_goal_loop and state is not None and hasattr(state, "recent_step_health"):
            health = state.recent_step_health()
            unprod = int(health.get("consecutive_unproductive") or 0)
            if unprod == 0:
                self.last_step_nudge_streak = 0
            elif unprod >= self.step_failure_nudge_threshold and unprod >= self.last_step_nudge_streak + self.step_failure_nudge_threshold:
                self.last_step_nudge_streak = unprod
                ephemeral = step_health_prompt(health, state, has_mark_milestone=has_mark_ms)
        if (
            ephemeral is None
            and self.soft_steps > 0
            and self.steps >= self.soft_steps
            and (
                self.steps == self.soft_steps
                or (self.steps - self.soft_steps) % self.goal_checkpoint_interval == 0
                or self.stalled == max(2, self.goal_stall_steps // 2)
                or self.stalled == self.goal_stall_steps
            )
        ):
            ephemeral = goal_check_prompt(
                state,
                self.steps,
                self.max_steps,
                self.soft_steps,
                self.stalled,
                self.goal_stall_steps,
                turn_mutations=self.turn_mutations,
                escalated=self.stalled >= self.goal_stall_steps,
            )
        if (
            ephemeral is None
            and has_update_plan
            and self.soft_steps > 0
            and self.steps == 4
            and state is not None
            and not getattr(state, "plan", "")
        ):
            ephemeral = (
                "No plan exists yet and this task is taking multiple steps. "
                "Call update_plan now with the phases for this task "
                "(inspect -> build -> verify), then continue."
            )
        return ephemeral

    def check_same_response_parrot(self, content: str) -> bool:
        """Return True when the exact prose reply repeats ``max_consecutive_same_response`` times."""
        digest = hashlib.md5((content or "").strip().encode("utf-8", "replace")).hexdigest()
        if digest == self.last_response_hash:
            self.consecutive_same_response += 1
        else:
            self.consecutive_same_response = 0
        self.last_response_hash = digest
        return self.consecutive_same_response >= self.max_consecutive_same_response

    def handle_incomplete_exception(self, exc: BaseException, prompt_est: int) -> tuple[str, Optional[str]]:
        """Handle ``IncompleteOutput`` exceptions.

        Returns ``("retry", nudge)``, ``("salvage", partial_response)``, or ``("raise", None)``.
        """
        if not is_incomplete_output_error(exc):
            return ("raise", None)
        if (
            is_server_capped_error(exc)
            and self.server_cap_retries < 3
            and self.steps < self.max_steps
        ):
            cap = int(getattr(exc, "effective_cap", None) or getattr(exc, "output_tokens", None) or 0)
            if cap:
                self.server_output_cap = cap
            self.server_cap_retries += 1
            self.retry_budget = None
            self.retry_effort = None
            self.partial_reply = None
            return ("retry", server_cap_nudge(exc, cap))
        if (
            not is_server_capped_error(exc)
            and self.thinking_retries < self.reasoning_retry_max
            and self.steps < self.max_steps
        ):
            self.thinking_retries += 1
            out_tokens = int(getattr(exc, "output_tokens", None) or 0)
            rz_tokens = int(getattr(exc, "reasoning_tokens", None) or 0)
            eff_prompt = max(int(getattr(exc, "prompt_tokens", None) or 0), int(prompt_est))
            self.retry_budget = capped_retry_budget(
                self.thinking_retries,
                eff_prompt,
                num_ctx=self.num_ctx,
                base_tokens=out_tokens or None,
                default_num_predict=self.default_num_predict,
                multiplier=self.reasoning_retry_multiplier,
            )
            if self.thinking_retries > 1 or (out_tokens and rz_tokens >= int(out_tokens * 0.45)):
                self.retry_effort = self.reasoning_retry_effort or None
            self.partial_reply = None
            return ("retry", incomplete_output_nudge(exc, self.retry_budget, self.retry_effort))
        partial_text = str(getattr(exc, "partial_text", "") or "").strip()
        partial_tools = getattr(exc, "partial_tool_names", None) or []
        if partial_text and not partial_tools:
            self.last_outcome = {"status": "truncated", "reason": "max_output_tokens"}
            return (
                "salvage",
                f"{partial_text}\n\n[Note: response reached the output token limit before completing.]",
            )
        return ("raise", None)

    def clear_one_shot_overrides(self) -> None:
        self.retry_budget = None
        self.retry_effort = None

    def note_progress_after_batch(
        self,
        *,
        ran_calls: int,
        newly_blocked: int,
        progress_made: bool,
        batch_mutations: int,
        all_bookkeeping: bool,
    ) -> bool:
        """Update stall/retry counters and return True if free bookkeeping refunded a step."""
        self.last_newly_blocked = newly_blocked
        self.turn_mutations += batch_mutations
        if progress_made:
            self.stalled = 0
        elif ran_calls > 0:
            self.stalled += 1
        if ran_calls > newly_blocked:
            self.narrated = 0
            self.empties = 0
            self.thinking_retries = 0
            self.server_cap_retries = 0
        if (
            self.free_bookkeeping < MAX_FREE_BOOKKEEPING
            and newly_blocked == 0
            and ran_calls > 0
            and all_bookkeeping
        ):
            self.free_bookkeeping += 1
            self.steps = max(0, self.steps - 1)
            return True
        return False


__all__ = [
    "MAX_NARRATED_RETRIES",
    "MAX_FREE_BOOKKEEPING",
    "MAX_CONSECUTIVE_SAME_RESPONSE",
    "is_file_write_tool",
    "announces_next_step",
    "is_incomplete_output_error",
    "is_server_capped_error",
    "is_reasoning_only_reply",
    "is_truncated_reply",
    "capped_retry_budget",
    "server_cap_nudge",
    "incomplete_output_nudge",
    "truncated_nudge",
    "truncated_content_nudge",
    "empty_reply_nudge",
    "narrated_next_step_nudge",
    "approach_pivot_blocked_nudge",
    "should_echo_reasoning",
    "unchecked_plan_items",
    "step_health_prompt",
    "premature_finish_reason",
    "premature_finish_prompt",
    "goal_check_prompt",
    "build_pivot_summary_lines",
    "build_reflection_prompt",
    "sanitize_reflection_text",
    "build_pivot_execute_prompt",
    "build_wrap_up_prompt",
    "mechanical_wrap_up",
    "record_turn_outcome",
    "TurnRecoveryController",
]
