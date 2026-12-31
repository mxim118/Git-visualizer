"""Read all sources independently; save only the reviewed working file."""
from git_visualizer.localization import tr
import re
from dataclasses import replace

from git_visualizer.domain.models.conflict_editor import BYTE_LIMIT, ConflictDocument, ConflictEditorError, ConflictText
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.domain.models.snapshot import require_oid
from git_visualizer.infrastructure.git import conflict_file, rebase_state
from git_visualizer.infrastructure.git.git_errors import GitError, GitReadLimitError
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader

_LITERAL = ["-c", "core.quotePath=false", "--literal-pathspecs", "--no-replace-objects"]


def stage_oids(raw, path):
    raw_path = path.encode("utf-8", "strict")
    result = {}
    if not raw.endswith(b"\0"):
        raise ConflictEditorError(tr('Нет полных записей неразрешённого индекса.'))
    for row in raw[:-1].split(b"\0"):
        fields, sep, name = row.partition(b"\t")
        match = re.fullmatch(rb"(100644|100755) ([0-9a-f]{40}|[0-9a-f]{64}) ([123])", fields)
        if not sep or name != raw_path or not match or match[3] in result:
            raise ConflictEditorError(tr('Требуются три стадии обычного файла по одному точному пути (не ссылка/gitlink).'))
        result[match[3]] = match[1].decode(), match[2].decode()
    if sorted(result) != [b"1", b"2", b"3"]:
        raise ConflictEditorError(tr('Нет всех трёх стадий. Удаление, add/add и конфликты имён правьте внешним редактором.'))
    stages = tuple(result[n] for n in sorted(result))
    if len({s[0] for s in stages}) != 1:
        raise ConflictEditorError(tr('Режим файла в стадиях различается.'))
    return stages


def _oid(reader, args):
    raw = reader.run(["--no-replace-objects", *args], limit=256).stdout
    value = raw.removesuffix(b"\n").decode("ascii")
    require_oid(value)
    return value


class ConflictStorage:
    def __init__(self, git, timeout):
        self.git = git
        self.timeout = min(30, timeout)

    def inputs(self, path):
        git = self.git
        location = git.get_repository_location()
        if location.worktree.path != git._path:
            raise ConflictEditorError(tr('Рабочее дерево не совпадает с открытым репозиторием.'))
        target = conflict_file.checked_target(git._path, path)
        reader = LocalObjectReader(git._runner, git._path, self.timeout)
        raw_path = path.encode("utf-8")
        attrs = reader.run([*_LITERAL, "check-attr", "-z", "filter", "working-tree-encoding", "--", path],
                           limit=65536).stdout.split(b"\0")
        if (len(attrs) != 7 or attrs[::3] != [raw_path, raw_path, b""]
                or attrs[1::3] != [b"filter", b"working-tree-encoding"]
                or any(val not in (b"unset", b"unspecified") for val in attrs[2::3])):
            raise ConflictEditorError(tr('Специальные фильтры или working-tree-encoding не поддерживаются.'))
        stages = stage_oids(reader.run([*_LITERAL, "ls-files", "-u", "-z", "--", path], limit=65536).stdout, path)
        markers = git._read_operation_markers(timeout=self.timeout)
        state = git._classify_worktree_markers(markers)
        if not state or not state.is_supported or state.kind is GitOperationKind.BISECT:
            raise ConflictEditorError(tr('Нет поддерживаемой операции с этим конфликтом.'))
        kind = state.kind
        head = _oid(reader, ["rev-parse", "--verify", "HEAD"])
        if kind is GitOperationKind.REBASE:
            marker = state.rebase.backend
            other = state.rebase.commit
        else:
            marker = {GitOperationKind.MERGE:"MERGE_HEAD", GitOperationKind.CHERRY_PICK:"CHERRY_PICK_HEAD",
                      GitOperationKind.REVERT:"REVERT_HEAD"}[kind]
            other = rebase_state.read_oid(markers[marker])
        if kind is GitOperationKind.MERGE:
            first = _oid(reader, ["merge-base", "--all", head, other])
        else:
            first = _oid(reader, ["rev-parse", "--verify", other + "^"])
        trees = (other, head, first) if kind is GitOperationKind.REVERT else (first, head, other)
        # A Git rename/rename or rename/modify can yield three same-name stage
        # records even though that name did not exist in every input tree.
        for tree, (mode, oid) in zip(trees, stages, strict=True):
            raw = reader.run([*_LITERAL, "ls-tree", "-z", tree, "--", path], limit=65536).stdout
            if raw != f"{mode} blob {oid}\t".encode() + raw_path + b"\0":
                raise ConflictEditorError(tr('Переименование, копирование или неоднозначный источник: используйте внешний редактор.'))
        mark = markers[marker].lstat()
        if not mark.st_ino:
            raise ConflictEditorError(tr('Не удалось проверить идентичность текущей операции.'))
        return reader, target, location, kind, (head, other, state.rebase, mark.st_dev, mark.st_ino), stages

    def read(self, path):
        try:
            target = conflict_file.checked_target(self.git._path, path)
            with conflict_file.captured_file(target) as file:
                reader, _, location, kind, step, stages = self.inputs(path)
                work = ConflictText.parse(file.data)
                # Guard type/size before each blob body. Do not fetch missing blobs.
                reader.prefix += ["--no-replace-objects"]
                sources = tuple(ConflictText.parse(reader.read_blob(oid, BYTE_LIMIT)) for _, oid in stages)
                return ConflictDocument(path=path, location=location, kind=kind, step=step, stages=stages,
                                        sources=sources, file=file, work=work)
        except ConflictEditorError:
            raise
        except GitReadLimitError as error:
            raise ConflictEditorError(tr('Превышен предел размера при чтении (1 МиБ на версию).')) from error
        except (GitError, ValueError, OSError) as error:
            raise ConflictEditorError(tr('Не удалось проверить источник конфликта, доступ к файлу или объект Git.')) from error

    def save(self, doc, text, is_current):
        data = doc.work.encode(text)
        target = conflict_file.checked_target(self.git._path, doc.path)
        def validate():
            if not is_current() or self.read(doc.path) != doc or not is_current():
                raise ConflictEditorError(tr('Изменились вкладка, операция, стадии или файл. Перечитайте либо скопируйте черновик.'))
        return replace(doc, file=conflict_file.write_file(target, doc.file, data, validate), work=ConflictText.parse(data))
