"""Immutable manual Bisect review and proven state (FR-HIST-14)."""
from dataclasses import dataclass, field
from enum import Enum

from git_visualizer.domain.models.repository_location import RepositoryLocation


class BisectMark(str, Enum):
    GOOD = "good"
    BAD = "bad"
    SKIP = "skip"


class BisectPhase(str, Enum):
    CANDIDATE = "candidate"
    FOUND = "found"
    AMBIGUOUS = "ambiguous"
    LIMIT = "limit"
    CHANGED = "changed"
    FINISHED = "finished"


@dataclass(frozen=True, kw_only=True)
class BisectPreview:
    location: RepositoryLocation
    branch: str
    original_head: str
    good: str
    bad: str
    count: int
    fingerprint: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class BisectState:
    phase: BisectPhase
    branch: str
    original_head: str
    current_origin: str | None
    candidate: str | None = None
    bad: str | None = None
    good_count: int = 0
    skip_count: int = 0
    remaining: int = 0
    possibilities: tuple[str, ...] = ()
    found: str | None = None
    reason: str | None = None
    native_active: bool = True
    evidence: str = field(default="", repr=False)

    @property
    def can_mark(self) -> bool:
        return (self.phase is BisectPhase.CANDIDATE and self.reason is None
                and self.candidate is not None)

    @property
    def can_finish(self) -> bool:
        return (self.phase in (BisectPhase.CANDIDATE, BisectPhase.FOUND,
                              BisectPhase.AMBIGUOUS, BisectPhase.LIMIT)
                and self.current_origin == self.original_head and self.reason is None)
