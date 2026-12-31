"""Frozen confirmation token for a whole-branch Reset (FR-COMMIT-10)."""
from git_visualizer.localization import tr

from dataclasses import dataclass
from enum import Enum

from .changed_file import ChangedFile
from .commit import is_full_commit_hash


class ResetMode(Enum):
    SOFT = "soft"
    MIXED = "mixed"
    HARD = "hard"


def validate_reset(oid: str, mode: ResetMode) -> None:
    if not isinstance(mode, ResetMode) or not isinstance(oid, str) or not is_full_commit_hash(oid):
        raise ValueError(tr('Некорректный режим или неполный идентификатор коммита.'))


@dataclass(frozen=True, kw_only=True)
class ResetPreview:
    branch: str
    head: str
    oid: str
    mode: ResetMode
    changes: tuple[ChangedFile, ...]
    evidence: str
