"""Read-only snapshot service. The UI supplies only objects from the displayed tree."""
from git_visualizer.localization import tr
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.domain.models import Repository
from git_visualizer.domain.models.snapshot import (
    MAX_BLAME_LINES, MAX_BLOB_BYTES, MAX_SNAPSHOT_LINES, OBJECT_TIMEOUT, BlameLine, SnapshotFile, SnapshotFileTarget,
    TreeEntry, require_oid, validate_snapshot_path,
)
from git_visualizer.infrastructure.git.git_errors import GitReadLimitError, GitOutputParseError


class SnapshotService:
    def __init__(self, git_repository_factory: GitRepositoryFactory):
        self._factory = git_repository_factory

    def list_tree(self, repository: Repository, *, oid: str,
                  timeout: float = OBJECT_TIMEOUT) -> tuple[TreeEntry, ...]:
        require_oid(oid)
        return self._factory(repository.path).list_tree(oid=oid, timeout=timeout)

    def read_link(self, repository: Repository, *, entry: TreeEntry,
                  timeout: float = OBJECT_TIMEOUT) -> bytes:
        if not entry.is_link or not entry.addressable:
            raise ValueError(tr('Выбранный объект не является доступной символической ссылкой.'))
        require_oid(entry.oid)
        return self._factory(repository.path).read_blob(oid=entry.oid, max_bytes=MAX_BLOB_BYTES,
                                                       timeout=timeout)

    def read_file(self, repository: Repository, *, target: SnapshotFileTarget,
                  timeout: float = OBJECT_TIMEOUT) -> SnapshotFile:
        require_oid(target.commit_oid)
        validate_snapshot_path(target.components)
        git = self._factory(repository.path)
        entry = target.entry
        if entry is None:
            entry = resolve_file_entry(git, target, timeout)
        elif (entry.raw_name != target.components[-1] or not entry.addressable
              or entry.is_directory):
            raise ValueError(tr('Путь не соответствует выбранному объекту.'))
        require_oid(entry.oid)
        if entry.is_gitlink:
            return SnapshotFile(target=target, entry=entry, kind="gitlink", size=None)
        if not (entry.is_file or entry.is_link):
            raise ValueError(tr('Объект не является файлом выбранного снимка.'))
        try:
            data = git.read_blob(oid=entry.oid, max_bytes=MAX_BLOB_BYTES, timeout=timeout)
        except GitReadLimitError as error:
            # Only preflight size failures produce an honest size. An overflow
            # after an accepted size is inconsistent output, not a valid preview.
            if error.actual is None:
                raise
            return SnapshotFile(target=target, entry=entry, kind="too_large", size=error.actual)
        return decode_file(target, entry, data)


    def blame_file(self, repository: Repository, *, snapshot: SnapshotFile,
                   timeout: float = 120.0) -> tuple[BlameLine, ...]:
        target, entry = snapshot.target, snapshot.entry
        require_oid(target.commit_oid)
        validate_snapshot_path(target.components)
        if (snapshot.kind != "text" or not snapshot.lines or not entry.is_file
                or not entry.addressable or entry.raw_name != target.components[-1]
                or len(snapshot.raw_lines) != len(snapshot.lines)):
            raise ValueError(tr('Blame доступен только для непустого обычного текста снимка.'))
        if len(snapshot.lines) > MAX_BLAME_LINES:
            raise GitReadLimitError(MAX_BLAME_LINES, "lines", actual=len(snapshot.lines))
        lines = self._factory(repository.path).blame_file(
            commit_hash=target.commit_oid, path=target.path, timeout=timeout)
        if len(lines) != len(snapshot.raw_lines) or any(
                n != line.number or raw != line.raw_content
                for n, (raw, line) in enumerate(zip(snapshot.raw_lines, lines), 1)):
            raise GitOutputParseError("Blame does not match the previously read blob")
        return lines


def resolve_file_entry(git, target, timeout):
    oid = target.commit_oid
    for i, part in enumerate(target.components):
        entries = git.list_tree(oid=oid, timeout=timeout)
        entry = next((candidate for candidate in entries if candidate.raw_name == part), None)
        if entry is None or not entry.addressable:
            raise ValueError(tr('Файл не найден в выбранном коммите.'))
        if i < len(target.components)-1:
            if not entry.is_directory:
                raise ValueError(tr('Компонент пути не является каталогом снимка.'))
            oid = entry.oid
        elif entry.is_directory:
            raise ValueError(tr('Выбранный путь является каталогом.'))
        else:
            return entry
    raise ValueError(tr('Путь файла не найден.'))


def decode_file(target, entry, data):
    size = len(data)
    def result(kind, text="", lines=(), count=None, raw_lines=()):
        # Upper estimate for the monospace column, not a content transform.
        width = max((len(line) + 3*line.count("\t") for line in lines), default=0)
        return SnapshotFile(target=target, entry=entry, kind=kind, size=size,
                            text=text, lines=lines, max_columns=width,
                            line_count=len(lines) if count is None else count, raw_lines=raw_lines)
    if size > MAX_BLOB_BYTES:
        return result("too_large")
    if entry.is_link:
        # Only the stored link text, never an access to its target.
        return result("link", data.decode("utf-8", errors="backslashreplace"))
    if not data:
        return result("empty")
    if b"\0" in data:
        return result("non_text")
    try:
        text = data.decode("utf-8-sig", errors="strict").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return result("non_text")
    if not text:
        return result("bom_only")
    count = text.count("\n") + int(not text.endswith("\n"))
    if count > MAX_SNAPSHOT_LINES:
        return result("too_many_lines", count=count)
    lines = text.split("\n")
    if not lines[-1]:
        lines.pop()
    raw_lines = data.split(b"\n")
    if raw_lines[-1] == b"":
        raw_lines.pop()
    return result("text", text, tuple(lines), raw_lines=tuple(raw_lines))
