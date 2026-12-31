"""One reviewed root ignore file, never a UI-provided write destination."""
from git_visualizer.localization import tr
from dataclasses import dataclass

from .repository_location import RepositoryLocation
from .worktree_file import ProtectedFileError, FileProof, WorktreeText

IGNORE_BYTES = 256 * 1024
IGNORE_LINES = 10_000


class IgnoreText(WorktreeText):
    @classmethod
    def parse(cls, raw):
        if len(raw) > IGNORE_BYTES:
            raise ProtectedFileError(tr('Файл больше 256 КиБ.'))
        item = super().parse(raw)
        if item.text.count("\n") + bool(item.text and not item.text.endswith("\n")) > IGNORE_LINES:
            raise ProtectedFileError(tr('Файл содержит более 10 000 строк.'))
        return item


@dataclass(frozen=True, kw_only=True)
class IgnoreSnapshot:
    location: RepositoryLocation
    parents: tuple
    file: FileProof | None
    content: IgnoreText


@dataclass(frozen=True, kw_only=True)
class IgnoreMatch:
    kind: str  # tracked / none / ignored / included
    source: str = ""
    line: int = 0
    pattern: str = ""
