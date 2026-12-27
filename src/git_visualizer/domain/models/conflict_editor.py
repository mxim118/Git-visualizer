"""Lossless inputs to a single-file conflict edit; no Git/Qt dependencies."""
import re
from dataclasses import dataclass, field

from .operation import GitOperationKind
from .repository_location import RepositoryLocation

from .worktree_file import (BYTE_LIMIT, LINE_LIMIT, FileProof, ProtectedFileError as ConflictEditorError,
                            WorktreeText as ConflictText)

_MARKER = re.compile(r"^(?:<{7,}|>{7,}|\|{7,}|={7,})(?:[ \t].*)?$", re.MULTILINE)


def contains_markers(text: str) -> bool:
    return bool(_MARKER.search(text))


@dataclass(frozen=True, kw_only=True)
class ConflictDocument:
    path: str
    location: RepositoryLocation
    kind: GitOperationKind
    step: tuple
    stages: tuple[tuple[str, str], ...]  # ordered (mode, full oid)
    sources: tuple[ConflictText, ...] = field(repr=False)
    file: FileProof = field(repr=False)
    work: ConflictText = field(repr=False)
