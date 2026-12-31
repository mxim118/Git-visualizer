"""Local Git LFS evidence. A payload digest is never a Git blob OID."""
from git_visualizer.localization import tr
from dataclasses import dataclass, field
import re

from .repository_location import RepositoryLocation
from .worktree_file import FileProof, ProtectedFileError

POINTER_LIMIT = 1024
PAYLOAD_LIMIT = 256 * 1024 * 1024
METADATA_LIMIT = 8 * 1024 * 1024
ENTRY_LIMIT = 10_000
_PATTERN = re.compile(rb"version https://git-lfs.github.com/spec/v1\noid sha256:([a-f0-9]{64})\nsize (0|[1-9][0-9]{0,18})\n")


@dataclass(frozen=True, kw_only=True)
class LFSPointer:
    oid: str
    size: int
    raw: bytes = field(repr=False)


def parse_pointer(raw):
    # The approved writer is for canonical v1 only; extension pointers
    # require different materialization semantics and must not be interpreted.
    if len(raw) > POINTER_LIMIT:
        raise ProtectedFileError(tr('Pointer превышает 1 КиБ.'))
    match = _PATTERN.fullmatch(raw)
    if not match:
        raise ProtectedFileError(tr('Повреждённый или неподдерживаемый (расширенный) LFS pointer.'))
    return LFSPointer(oid=match[1].decode("ascii"), size=int(match[2]), raw=raw)


@dataclass(frozen=True, kw_only=True)
class LFSClient:
    version: str = ""
    compatible: bool = False
    reason: str = ""


@dataclass(frozen=True, kw_only=True)
class LFSEntry:
    path: str
    blob: str = ""
    mode: str = ""
    pointer: LFSPointer | None = None
    issue: str = ""


@dataclass(frozen=True, kw_only=True)
class LFSOverview:
    location: RepositoryLocation
    client: LFSClient
    entries: tuple[LFSEntry, ...]


@dataclass(frozen=True, kw_only=True)
class LFSDetail:
    location: RepositoryLocation
    entry: LFSEntry
    state: str
    reason: str
    ready: bool = False
    target: FileProof | None = field(default=None, repr=False)
    metadata: tuple = field(default=(), repr=False)
    cache: tuple = field(default=(), repr=False)
