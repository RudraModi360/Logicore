"""
Memory subsystem type definitions.

Defines the taxonomy for persistent memory across sessions:
- MemoryDomain: Which aspect of user/context
- MemoryKind: What kind of memory
- MemoryStability: How fast it changes
- MemoryType: Legacy type mapping
"""

from enum import Enum
from dataclasses import dataclass, field
from typing import List, Optional
from datetime import datetime


class MemoryDomain(str, Enum):
    """Which aspect of user/context the memory pertains to."""

    IDENTITY = "identity"
    PREFERENCES = "preferences"
    RELATIONSHIPS = "relationships"
    KNOWLEDGE = "knowledge"
    DOMAIN = "domain"
    ADDITIONAL_LEARNING = "additional_learning"
    OPERATIONAL = "operational"  # Failure patterns, recovery strategies, lessons learned


class MemoryKind(str, Enum):
    """What kind of memory this is."""

    FACT = "fact"
    GUIDELINE = "guideline"
    CONTEXT = "context"
    POINTER = "pointer"
    LESSON = "lesson"  # Lesson learned from failure/success


class MemoryStability(str, Enum):
    """How fast the memory changes."""

    STABLE = "stable"
    EVOLVING = "evolving"
    VOLATILE = "volatile"
    EPHEMERAL = "ephemeral"


class MemoryType(str, Enum):
    """Legacy memory type (maps to domain/kind)."""

    USER = "user"
    FEEDBACK = "feedback"
    PROJECT = "project"
    REFERENCE = "reference"


class MemoryScope(str, Enum):
    """Which memory root a memory belongs to (Persistent Memory v2)."""

    WORKSPACE = "workspace"
    GLOBAL = "global"
    CUSTOM = "custom"
    ARCHIVE = "archive"  # archive pointers only; never a write target


# Mapping from legacy type to domain/kind
LEGACY_TYPE_MAPPING = {
    MemoryType.USER: (MemoryDomain.IDENTITY, MemoryKind.FACT),
    MemoryType.FEEDBACK: (MemoryDomain.PREFERENCES, MemoryKind.GUIDELINE),
    MemoryType.PROJECT: (MemoryDomain.KNOWLEDGE, MemoryKind.CONTEXT),
    MemoryType.REFERENCE: (MemoryDomain.KNOWLEDGE, MemoryKind.POINTER),
    # Operational memories use OPERATIONAL domain and LESSON kind
    "operational": (MemoryDomain.OPERATIONAL, MemoryKind.LESSON),
}


@dataclass
class MemoryMetadata:
    """Metadata for a memory file parsed from YAML frontmatter."""

    name: str
    description: str
    type: MemoryType
    domain: MemoryDomain = MemoryDomain.KNOWLEDGE
    kind: MemoryKind = MemoryKind.CONTEXT
    confidence: float = 0.7
    importance: float = 0.5
    stability: MemoryStability = MemoryStability.EVOLVING
    created: Optional[datetime] = None
    updated: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    tags: List[str] = field(default_factory=list)
    related_to: List[str] = field(default_factory=list)
    # --- Persistent Memory v2 additions (all optional for back-compat) ---
    memory_id: Optional[str] = None  # e.g. "mem_042"; None for legacy files
    scope: MemoryScope = MemoryScope.WORKSPACE
    pinned: bool = False  # pinned memories are never rolled up/archived
    last_accessed: Optional[datetime] = None
    index_summary: Optional[str] = None  # one-line ACTIVE_INDEX summary; defaults to description

    def __post_init__(self):
        if self.created is None:
            self.created = datetime.now()
        if self.updated is None:
            self.updated = datetime.now()

        # Infer domain from type if domain wasn't explicitly set
        # (i.e., it's still the default KNOWLEDGE)
        if self.domain == MemoryDomain.KNOWLEDGE and self.type in LEGACY_TYPE_MAPPING:
            inferred_domain, inferred_kind = LEGACY_TYPE_MAPPING[self.type]
            # Only override if the inferred domain is different from default
            if inferred_domain != MemoryDomain.KNOWLEDGE:
                self.domain = inferred_domain
            if self.kind == MemoryKind.CONTEXT and inferred_kind != MemoryKind.CONTEXT:
                self.kind = inferred_kind


@dataclass
class MemoryHeader:
    """Lightweight header for scanning/indexing (no body content)."""

    filename: str
    file_path: str
    mtime_ms: float
    description: str
    type: MemoryType
    domain: Optional[MemoryDomain] = None
    kind: Optional[MemoryKind] = None
    confidence: Optional[float] = None
    importance: Optional[float] = None
    stability: Optional[MemoryStability] = None
    expires_at: Optional[datetime] = None
    tags: List[str] = field(default_factory=list)
    related_to: List[str] = field(default_factory=list)
    # --- Persistent Memory v2 additions ---
    memory_id: Optional[str] = None
    scope: Optional[MemoryScope] = None
    pinned: bool = False
    last_accessed: Optional[datetime] = None
    updated: Optional[datetime] = None
    index_summary: Optional[str] = None


@dataclass
class IndexEntry:
    """One rendered line of ACTIVE_INDEX.md (v2)."""

    memory_id: str
    date: str  # YYYY-MM-DD of last update
    scope: str  # workspace | global | custom
    pinned: bool
    summary: str
    updated_at: Optional[datetime] = None

    def render(self) -> str:
        pin = " | pinned" if self.pinned else ""
        return f"- [{self.memory_id} | {self.date} | {self.scope}{pin}] {self.summary}"


@dataclass
class ArchivePointer:
    """One rolled-up period digest pointer line in ACTIVE_INDEX.md / ARCHIVE_INDEX.md (v2)."""

    archive_id: str  # e.g. "arc_2026_11"
    period_key: str  # e.g. "2026-11"
    date_range: str  # e.g. "2026-11-01..2026-11-30"
    count: int
    summary: str
    file_ids: List[str] = field(default_factory=list)  # raw mem_* ids under archive/files/

    def render(self) -> str:
        return (
            f"- [{self.archive_id} | {self.date_range} | archive] "
            f"{self.count} archived topics: {self.summary}"
        )
