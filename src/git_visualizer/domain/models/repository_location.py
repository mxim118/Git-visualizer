"""Immutable repository location evidence used by a tab and write reservations."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .clone import CloneSummary

from git_visualizer.domain.models.repository import Repository


@dataclass(frozen=True, kw_only=True)
class DirectoryIdentity:
    path: Path
    device: int
    file_id: int

    @property
    def key(self) -> tuple[int, int]:
        return self.device, self.file_id


@dataclass(frozen=True, kw_only=True)
class RepositoryLocation:
    worktree: DirectoryIdentity
    git_dir: DirectoryIdentity
    common_dir: DirectoryIdentity

    @property
    def tab_key(self) -> tuple[tuple[int, int], tuple[int, int]]:
        return self.worktree.key, self.git_dir.key


@dataclass(frozen=True, kw_only=True)
class OpenedRepository:
    repository: Repository
    location: RepositoryLocation
    clone_summary: 'CloneSummary | None' = None
