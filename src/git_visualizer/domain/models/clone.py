"""Explicit Clone options; default Clone remains the old path."""
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from .repository_location import DirectoryIdentity, RepositoryLocation


class CloneScope(Enum):
    DEFAULT = "default"
    SINGLE = "single"
    ALL = "all"


@dataclass(frozen=True, kw_only=True)
class CloneOptions:
    branch: str | None = None
    depth: int | None = None
    scope: CloneScope = CloneScope.DEFAULT

    @property
    def advanced(self):
        return self.branch is not None or self.depth is not None or self.scope is not CloneScope.DEFAULT

    @property
    def single(self):
        return self.scope is CloneScope.SINGLE or self.scope is CloneScope.DEFAULT and self.depth is not None


class CloneRefusal(ValueError):
    """Fixed reason identifier, never raw config or transport output."""


def validate_options(options):
    if (type(options) is not CloneOptions or not isinstance(options.scope, CloneScope)
            or options.depth is not None and (type(options.depth) is not int or not 1 <= options.depth <= 10000)):
        raise CloneRefusal("clone_options")
    branch = options.branch
    try:
        length = len(branch.encode('utf-8','strict')) if isinstance(branch,str) else 0
    except UnicodeError:
        raise CloneRefusal('clone_branch') from None
    if branch is not None and (
            type(branch) is not str or not branch or length > 1024
            or branch.startswith(("-", "refs/")) or branch in ("HEAD", "@")
            or any(ord(char) < 33 or ord(char) == 127 or char in "~^:?*[\\\\" for char in branch)
            or "@{" in branch or ".." in branch):
        raise CloneRefusal("clone_branch")
    return options


@dataclass(frozen=True, kw_only=True)
class CloneTarget:
    path: Path
    parent: DirectoryIdentity


@dataclass(frozen=True, kw_only=True)
class CloneSummary:
    shallow: bool
    requested_depth: int | None
    single: bool
    lfs: bool


@dataclass(frozen=True, kw_only=True)
class CloneCheckout:
    location: RepositoryLocation
    branch: str
    head: str
    summary: CloneSummary
