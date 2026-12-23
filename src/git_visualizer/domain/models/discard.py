"""Immutable input and evidence for a destructive Changes operation."""
from dataclasses import dataclass
from pathlib import Path

from git_visualizer.domain.models.changed_file import ChangedFile


class DiscardStateChangedError(ValueError):
    """The displayed selection can no longer be discarded as confirmed."""


@dataclass(frozen=True, kw_only=True)
class DiscardState:
    head: str | None
    branch: str | None
    index: str
    # (path, lstat identity): None means the tracked path is absent.
    stamps: tuple[tuple[str, tuple[int, ...] | None], ...]
    # Only non-ignored untracked leaves, never directory names.
    untracked: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class DiscardPlan:
    repository_path: Path
    changes: tuple[ChangedFile, ...]
    state: DiscardState

    @property
    def confirmation_files(self) -> tuple[ChangedFile, ...]:
        """Expand a folder into exactly the leaf names the user will authorize."""
        files = []
        for change in self.changes:
            if change.is_untracked and change.path.endswith("/"):
                files.extend(ChangedFile(path=p, is_untracked=True)
                             for p in self.state.untracked if p.startswith(change.path))
            else:
                files.append(change)
        return tuple(files)
