"""Prompt budget limits derived from the model window and tool schema cost."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..config import Config


@dataclass
class Limits:
    prompt_limit: int
    trigger: int
    clear_target: int
    keep: int


class BudgetPolicy:
    def __init__(self, cfg: Config, tools_tokens: int):
        self.cfg = cfg
        self.tools_tokens = tools_tokens

    def limits(self) -> Limits:
        usable = int((self.cfg.num_ctx - self.cfg.num_predict) * self.cfg.safety_margin)
        limit = max(2000, usable - self.tools_tokens)
        return Limits(limit, int(limit * self.cfg.trigger_ratio), int(limit * self.cfg.clear_target_ratio),
                      int(limit * self.cfg.keep_ratio))

    def history_budget(self, overhead_tokens: int, keep_ratio: Optional[float] = None) -> int:
        """Token budget for recent raw history after accounting for fixed system/ledger overhead."""
        lim = self.limits()
        overhead = max(0, int(overhead_tokens))
        available = max(400, lim.prompt_limit - overhead)
        ratio = self.cfg.keep_ratio if keep_ratio is None else float(keep_ratio)
        desired = max(int(available * ratio), min(available, 1200))
        if overhead < lim.trigger:
            below_trigger = max(400, int((lim.trigger - overhead) * 0.85))
            return min(available, desired, below_trigger)
        return min(available, max(400, int(available * ratio)))
