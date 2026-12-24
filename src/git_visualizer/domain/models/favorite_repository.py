"""Identity-bound favorite, distinct from a string in Recents."""
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation


MAX_FAVORITE_REPOSITORIES = 50


def _absolute_path(value):
    if (type(value) is not str or not value or any(char in value for char in "\0\r\n")):
        return None
    try:
        path = Path(value)
        return path if path.is_absolute() else None
    except (ValueError, OSError):
        return None


def _directory_from_json(value):
    if not isinstance(value, dict):
        return None
    path = _absolute_path(value.get("path"))
    dev, ino = value.get("device"), value.get("file_id")
    if path is None or type(dev) is not int or type(ino) is not int or dev < 0 or ino <= 0:
        return None
    return DirectoryIdentity(path=path, device=dev, file_id=ino)


def _directory_to_json(directory):
    return {"path": str(directory.path), "device": directory.device, "file_id": directory.file_id}


@dataclass(frozen=True)
class FavoriteRepository:
    path: str
    location: RepositoryLocation | None

    @classmethod
    def from_location(cls, location: RepositoryLocation):
        return cls(str(location.worktree.path), location)

    @property
    def openable_path(self) -> bool:
        return _absolute_path(self.path) is not None

    @property
    def tab_key(self):
        return self.location.tab_key if self.location is not None else None

    def matches(self, location: RepositoryLocation) -> bool:
        # A common-dir change with former worktree/git-dir identities intact
        # is ambiguous. Require fresh confirmation rather than silently using
        # different shared objects/refs.
        return (self.location is not None and self.tab_key == location.tab_key
                and self.location.common_dir.key == location.common_dir.key)

    @classmethod
    def decode(cls, value):
        if not isinstance(value, dict) or type(value.get("path")) is not str or not value["path"]:
            return None
        path = value["path"]
        work, git, common = (_directory_from_json(value.get(k)) for k in ("worktree","git_dir","common_dir"))
        # Corrupt/unverifiable identity is retained as unavailable when there
        # is still an identifiable saved row. Never invent identity from path.
        valid_path = _absolute_path(path)
        location = (RepositoryLocation(worktree=work, git_dir=git, common_dir=common)
                    if work is not None and git is not None and common is not None
                    and valid_path == work.path else None)
        return cls(path, location)

    def encode(self):
        if self.location is None:
            return {"path": self.path}
        return {
            "path": self.path,
            "worktree": _directory_to_json(self.location.worktree),
            "git_dir": _directory_to_json(self.location.git_dir),
            "common_dir": _directory_to_json(self.location.common_dir),
        }


class FavoriteMutation(Enum):
    ADDED = "added"
    EXISTS = "exists"
    LIMIT = "limit"
    CONFLICT = "conflict"
    REPLACED = "replaced"
    REMOVED = "removed"
    STALE = "stale"
