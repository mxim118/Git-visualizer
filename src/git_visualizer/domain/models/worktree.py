"""Immutable evidence for the shared worktree registry (FR-REPO-16)."""
from dataclasses import dataclass
from pathlib import Path

from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation


class WorktreeRefusal(ValueError):
    """A deliberate refusal with a fixed, user-facing explanation."""


@dataclass(frozen=True, kw_only=True)
class WorktreeEntry:
    path: Path
    branch: str | None
    oid: str | None
    main: bool
    detached: bool
    locked: bool | None
    prunable: bool
    location: RepositoryLocation | None
    reason: str | None = None

    @property
    def removable(self) -> bool:
        return bool(not self.main and self.location and self.locked is False
                    and not self.prunable and self.oid and not self.reason)


@dataclass(frozen=True, kw_only=True)
class WorktreeBranch:
    name: str
    oid: str


@dataclass(frozen=True, kw_only=True)
class WorktreeSnapshot:
    source: RepositoryLocation
    entries: tuple[WorktreeEntry, ...]
    branches: tuple[WorktreeBranch, ...]
    refs_digest: str
    complete: bool
    warning: str | None = None


@dataclass(frozen=True, kw_only=True)
class WorktreeAddPlan:
    snapshot: WorktreeSnapshot
    target: Path
    parent: DirectoryIdentity
    branch: str | None
    oid: str
    config_digest: str


@dataclass(frozen=True, kw_only=True)
class WorktreeRemovePlan:
    snapshot: WorktreeSnapshot
    entry: WorktreeEntry
    proof: str
