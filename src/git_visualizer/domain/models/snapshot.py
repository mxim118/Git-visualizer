"""Read-only objects from an immutable repository snapshot."""
from git_visualizer.localization import tr
from dataclasses import dataclass, field
from pathlib import PureWindowsPath
from datetime import datetime
from git_visualizer.domain.enums import FileChangeType
import re

TREE_LEVEL_LIMIT = 10_000
TREE_DISPLAY_PAGE = 200
OBJECT_TIMEOUT = 30.0
MAX_BLOB_BYTES = 2 * 1024 * 1024
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def require_oid(oid: str) -> None:
    if not isinstance(oid, str) or not _OID.fullmatch(oid):
        raise ValueError(tr('Требуется полный OID объекта.'))


@dataclass(frozen=True, kw_only=True)
class TreeEntry:
    name: str
    raw_name: bytes
    mode: str
    type: str
    oid: str
    size: int | None
    addressable: bool = True

    @property
    def is_directory(self) -> bool:
        return self.mode == "040000"

    @property
    def is_file(self) -> bool:
        return self.mode in ("100644", "100755")

    @property
    def is_link(self) -> bool:
        return self.mode == "120000"

    @property
    def is_gitlink(self) -> bool:
        return self.mode == "160000"

MAX_SNAPSHOT_LINES = 50_000
MAX_BLAME_LINES = 10_000


def validate_snapshot_path(parts: tuple[bytes, ...]) -> tuple[str, ...]:
    if not isinstance(parts, tuple) or not parts:
        raise ValueError(tr('Требуется путь файла в коммите.'))
    if any(not isinstance(part, bytes) or part in (b"", b".", b"..")
           or b"/" in part or b"\0" in part for part in parts):
        raise ValueError(tr('Недопустимый путь файла в коммите.'))
    try:
        names = tuple(part.decode("utf-8", errors="strict") for part in parts)
    except UnicodeError:
        raise ValueError(tr('Имя файла не представимо в UTF-8.')) from None
    if PureWindowsPath("/".join(names)).is_absolute():
        raise ValueError(tr('Абсолютный путь файла недопустим.'))
    return names


def validate_historical_change_paths(change) -> None:
    """Verify exact Git path identity and components for either side of a diff."""
    if not change.path:
        raise ValueError(tr('Требуется путь файла в коммите.'))
    for path, raw in ((change.path, change.raw_path), (change.old_path, change.raw_old_path)):
        if path is None:
            continue
        try:
            encoded = path.encode("utf-8", errors="strict")
        except UnicodeError:
            raise ValueError(tr('Путь файла не представим в UTF-8.')) from None
        if raw is not None and raw != encoded or raw is None and "\ufffd" in path:
            raise ValueError(tr('Исходные байты имени файла недоступны; путь нельзя подменять.'))
        validate_snapshot_path(tuple(encoded.split(b"/")))


def snapshot_change_path(change) -> tuple[bytes, ...]:
    if change.change_type is FileChangeType.DELETED:
        raise ValueError(tr('Файл удалён в выбранном коммите.'))
    try:
        encoded = change.path.encode("utf-8", errors="strict")
    except UnicodeError:
        raise ValueError(tr('Путь файла не представим в UTF-8.')) from None
    raw = change.raw_path
    if raw is not None and raw != encoded or raw is None and "\ufffd" in change.path:
        raise ValueError(tr('Исходные байты имени файла недоступны; путь нельзя подменять.'))
    parts = tuple(encoded.split(b"/"))
    validate_snapshot_path(parts)
    return parts


@dataclass(frozen=True, kw_only=True)
class SnapshotFileTarget:
    commit_oid: str
    components: tuple[bytes, ...]
    entry: TreeEntry | None = None

    @property
    def path(self) -> str:
        return "/".join(validate_snapshot_path(self.components))


@dataclass(frozen=True, kw_only=True)
class SnapshotFile:
    """Immutable view data; lines have no synthetic row after final LF."""
    target: SnapshotFileTarget
    entry: TreeEntry
    kind: str
    size: int | None
    text: str = field(default="", repr=False)
    lines: tuple[str, ...] = field(default=(), repr=False)
    max_columns: int = 0
    line_count: int = 0
    raw_lines: tuple[bytes, ...] = field(default=(), repr=False)


@dataclass(frozen=True, kw_only=True)
class BlameLine:
    number: int
    source_number: int
    oid: str
    author: str
    authored_at: datetime
    summary: str
    boundary: bool
    shallow: bool = False
    raw_content: bytes = field(default=b"", repr=False)


def display_git_name(raw: bytes) -> str:
    # Distinguish a real TAB/LF from literal backslash sequences, without
    # changing the stored raw Git component.
    chars = []
    for ch in raw.decode("utf-8", errors="surrogateescape"):
        n = ord(ch)
        if ch in ("\\", "\t", "\r", "\n"):
            chars.append({"\\": r"\\", "\t": r"\t", "\r": r"\r", "\n": r"\n"}[ch])
        elif 0xdc80 <= n <= 0xdcff:
            chars.append(f"\\x{n - 0xdc00:02x}")
        elif n < 32 or n == 127:
            chars.append(f"\\x{n:02x}")
        else:
            chars.append(ch)
    return "".join(chars)
