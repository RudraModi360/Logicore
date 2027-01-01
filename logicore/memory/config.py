"""
PersistentMemoryConfig — typed, config-driven settings for Persistent Memory v2.

Every threshold of the v2 engine (index cap, retention, debounce, worker
retries, circuit breaker, ...) lives here; core logic contains no hardcoded
magic constants. Mirrors ``logicore/storage/config.py:StorageConfig``.

Usage:
    from logicore.memory import PersistentMemory, PersistentMemoryConfig

    memory = PersistentMemory(config=PersistentMemoryConfig(scope="hybrid"))
    agent = Agent(provider="ollama", model="...").use(memory)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from logicore.config import settings
from logicore.config.env import _raw

# Domains routed to the *global* root in hybrid scope; everything else
# (knowledge/domain/operational/additional_learning) goes to the workspace root.
GLOBAL_ROUTED_DOMAINS = frozenset({"identity", "preferences", "relationships"})

_VALID_SCOPES = ("workspace", "global", "hybrid", "custom")

MEMORY_DIR_ENV_VAR = "LOGICORE_MEMORY_DIR"


def resolve_memory_dir(custom_path: Optional[str] = None) -> str:
    """Resolve the global memory directory.

    Priority: explicit path > LOGICORE_MEMORY_DIR > settings.paths.memory_dir.
    (Kept here so both the v2 engine and the legacy shim share one resolver.)
    """
    if custom_path:
        return os.path.expanduser(custom_path)
    env_path = _raw(MEMORY_DIR_ENV_VAR)
    if env_path:
        return os.path.expanduser(env_path)
    return str(settings.paths.memory_dir)


@dataclass
class PersistentMemoryConfig:
    """All Persistent Memory v2 knobs. Zero hardcoded thresholds elsewhere."""

    enabled: bool = True

    # --- Scope / roots ---
    scope: str = "hybrid"  # workspace | global | hybrid | custom
    workspace_dir: Optional[str] = None  # None -> agent.workspace_root or cwd
    global_dir: Optional[str] = None  # None -> resolve_memory_dir()
    custom_dir: Optional[str] = None  # required when scope == "custom"

    # --- Background worker LLM ---
    worker_provider: Any = "ollama"  # provider name, or a provider instance
    worker_model: Optional[str] = None
    worker_endpoint: Optional[str] = None
    worker_api_key: Optional[str] = None
    max_retries: int = 3
    retry_base_delay: float = 1.0
    circuit_failure_threshold: int = 5
    circuit_cooldown_seconds: float = 60.0

    # --- Index / roll-up ---
    max_active_index_lines: int = 100
    retention_days: int = 30
    rollup_batch_size: int = 25
    enable_rollup: bool = True
    index_summary_max_chars: int = 160

    # --- Write triggers / salience ---
    idle_flush_seconds: float = 90.0
    checkpoint_salient_turns: int = 6
    min_delta_chars: int = 80
    max_delta_chars: int = 8000  # hard cap on one extraction job's transcript
    max_delta_messages: int = 40
    drain_timeout: float = 2.0

    # --- Read path ---
    read_max_chars: int = 4000
    read_max_results: int = 3
    enable_explicit_save_tool: bool = False

    debug: bool = False

    # Domain -> root-name overrides for hybrid routing (extendable by users).
    domain_routing: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.scope not in _VALID_SCOPES:
            raise ValueError(
                f"PersistentMemoryConfig.scope must be one of {_VALID_SCOPES}, got {self.scope!r}"
            )
        if self.scope == "custom" and not self.custom_dir:
            raise ValueError("PersistentMemoryConfig(scope='custom') requires custom_dir")
        for name in (
            "max_active_index_lines",
            "retention_days",
            "rollup_batch_size",
            "checkpoint_salient_turns",
            "min_delta_chars",
            "max_delta_chars",
            "max_retries",
            "circuit_failure_threshold",
            "read_max_chars",
            "read_max_results",
            "index_summary_max_chars",
        ):
            if int(getattr(self, name)) <= 0:
                raise ValueError(f"PersistentMemoryConfig.{name} must be > 0")
        if float(self.idle_flush_seconds) < 0 or float(self.drain_timeout) < 0:
            raise ValueError("idle_flush_seconds / drain_timeout must be >= 0")

    # ------------------------------------------------------------------ roots

    def global_root(self) -> Path:
        return Path(resolve_memory_dir(self.global_dir))

    def workspace_root(self, agent_workspace_root: Optional[str] = None) -> Path:
        # Explicit workspace_dir is used verbatim. Otherwise the workspace
        # memory root is ALWAYS <workspace>/.logicore/memory — never the
        # workspace root itself (that would pollute the project root with
        # entries/, archive/, queue/ and logs/ directories).
        if self.workspace_dir:
            return Path(os.path.expanduser(self.workspace_dir))
        base = agent_workspace_root or os.getcwd()
        return Path(os.path.expanduser(base)) / ".logicore" / "memory"

    def resolve_roots(self, agent_workspace_root: Optional[str] = None) -> Dict[str, Path]:
        """Map root-name -> directory for the configured scope."""
        if self.scope == "custom":
            return {"custom": Path(os.path.expanduser(self.custom_dir or ""))}
        if self.scope == "global":
            return {"global": self.global_root()}
        if self.scope == "workspace":
            return {"workspace": self.workspace_root(agent_workspace_root)}
        return {
            "global": self.global_root(),
            "workspace": self.workspace_root(agent_workspace_root),
        }

    def read_root_names(self) -> list:
        """Root names in shadowing order (workspace shadows global)."""
        if self.scope == "hybrid":
            return ["workspace", "global"]
        return list(self.resolve_roots().keys())

    def write_root_for_domain(self, domain: Optional[str]) -> str:
        """Root name a new/updated memory of this domain is written to."""
        if self.scope == "custom":
            return "custom"
        if self.scope == "global":
            return "global"
        if self.scope == "workspace":
            return "workspace"
        # hybrid
        routed = self.domain_routing.get(domain or "") if domain else None
        if routed in ("global", "workspace"):
            return routed
        return "global" if (domain or "") in GLOBAL_ROUTED_DOMAINS else "workspace"

    def outbox_root(self) -> str:
        """Root that owns queue/pending_jobs.jsonl + logs/worker_errors.jsonl."""
        if self.scope == "hybrid":
            return "workspace"
        return self.read_root_names()[0]
