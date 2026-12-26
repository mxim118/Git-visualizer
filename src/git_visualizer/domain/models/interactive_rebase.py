"""Immutable request and preview for a bounded, explicit rebase plan."""
from dataclasses import dataclass
from enum import Enum

from git_visualizer.domain.models.repository_location import RepositoryLocation
from git_visualizer.domain.models.commit import is_full_commit_hash


class ReplayAction(str, Enum):
    PICK = "pick"
    DROP = "drop"


@dataclass(frozen=True, kw_only=True)
class ReplayRow:
    oid: str
    subject: str
    message_safe: bool = True


@dataclass(frozen=True, kw_only=True)
class ReplayStep:
    oid: str
    action: ReplayAction


@dataclass(frozen=True, kw_only=True)
class RebasePreview:
    location: RepositoryLocation
    branch: str
    base: str
    head: str
    rows: tuple[ReplayRow, ...]
    published: bool
    fingerprint: str


@dataclass(frozen=True, kw_only=True)
class InteractiveRebasePlan:
    preview: RebasePreview
    steps: tuple[ReplayStep, ...]

    def validate(self) -> None:
        original = tuple(row.oid for row in self.preview.rows)
        if not (1 <= len(original) <= 100) or len(set(original)) != len(original):
            raise ValueError("Invalid source range")
        if any(not is_full_commit_hash(oid) for oid in (*original, self.preview.base, self.preview.head)):
            raise ValueError("Invalid commit identity")
        if len(self.steps) != len(original) or set(x.oid for x in self.steps) != set(original):
            raise ValueError("Each source commit must occur exactly once")
        if any(not isinstance(x.action, ReplayAction) for x in self.steps):
            raise ValueError("Unknown rebase action")
        unsafe = {row.oid for row in self.preview.rows if not row.message_safe}
        if any(x.action is ReplayAction.PICK and x.oid in unsafe for x in self.steps):
            raise ValueError("An original message cannot be guaranteed")
        if not any(x.action is ReplayAction.PICK for x in self.steps):
            raise ValueError("At least one commit must remain")
        if tuple(x.oid for x in self.steps) == original and all(x.action is ReplayAction.PICK for x in self.steps):
            raise ValueError("The plan has no changes")
