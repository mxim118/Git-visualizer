"""Root .gitignore: a bounded file editor and native, saved-state rule queries."""
from git_visualizer.localization import tr
import os
import re
import stat
from pathlib import Path

from git_visualizer.domain.models.root_ignore import IGNORE_BYTES, IgnoreMatch, IgnoreSnapshot, IgnoreText
from git_visualizer.domain.models.worktree_file import ProtectedFileError as Refusal
from .protected_file import checked_target, create_file, optional_file, write_file
from .replay_safety import local_environment
from .snapshot import LocalObjectReader

_INDEX = re.compile(rb"(100644|100755|120000|160000) [0-9a-f]{40}(?:[0-9a-f]{24})? ([0-3])")


def stage_entries(raw, path):
    if not raw:
        return ()
    if not raw.endswith(b"\0"):
        raise Refusal(tr('Git вернул неполные стадии индекса.'))
    modes = []
    for row in raw[:-1].split(b"\0"):
        head, tab, actual = row.partition(b"\t")
        match = _INDEX.fullmatch(head)
        if not tab or actual != path or not match:
            raise Refusal(tr('Не удалось однозначно проверить путь в индексе; укажите один файл.'))
        modes.append((match[1], int(match[2])))
    stages = [s for _, s in modes]
    if len(set(stages)) != len(stages) or (0 in stages and len(stages) > 1):
        raise Refusal(tr('Неоднозначные стадии индекса.'))
    return tuple(modes)


def parse_ignore(rc, raw, expected, stderr=""):
    if rc == 1 and not raw and not stderr:
        return IgnoreMatch(kind="none")
    parts = raw.split(b"\0")
    if (rc or stderr or len(parts) != 5 or parts[-1] or parts[3] != expected
            or not parts[0] or not re.fullmatch(rb"[1-9][0-9]{0,9}", parts[1]) or not parts[2]):
        raise Refusal(tr('Git не подтвердил правило для запрошенного пути.'))
    try:
        source, pattern = (p.decode("utf-8", "strict") for p in (parts[0], parts[2]))
    except UnicodeError as error:
        raise Refusal(tr('Источник или правило нельзя точно отобразить как UTF-8.')) from error
    return IgnoreMatch(kind="included" if parts[2].startswith(b"!") else "ignored",
                       source=source, line=int(parts[1]), pattern=pattern)


def _regular_if_present(path, *, directory=False):
    try:
        s = path.lstat()
    except FileNotFoundError:
        return
    if (getattr(s, "st_file_attributes", 0) & 0x400 or
            not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1)):
        raise Refusal(tr('Путь к правилам содержит ссылку или неподдерживаемый тип файла.'))


class RootIgnoreStorage:
    def __init__(self, runner, markers_present, location):
        self.runner, self.markers_present, self.location = runner, markers_present, location
        self.root = location.worktree.path
        self.path = checked_target(self.root, ".gitignore")

    def snapshot(self):
        parents, file = optional_file(self.path, limit=IGNORE_BYTES)
        return IgnoreSnapshot(location=self.location, parents=parents, file=file,
                              content=IgnoreText.parse(file.data if file else b""))

    def _reader(self):
        env = local_environment()
        # Read names only, without expanding an unreviewed config include.
        names = self.runner.run_bytes(["config", "--no-includes", "--null", "--name-only", "--list"],
            cwd=self.root, timeout=15, max_bytes=1024*1024, environment=env)
        rows = names.stdout.split(b"\0")
        if rows[-1] or names.stderr or any(n.lower().startswith((b"include.", b"includeif.")) or n.lower() in
                (b"core.fsmonitor", b"core.excludesfile", b"core.worktree") for n in rows[:-1]):
            raise Refusal(tr('Безопасность локальной проверки настроек Git не подтверждена.'))
        return LocalObjectReader(self.runner, self.root, 15)

    def _stages(self, reader, path):
        out = reader.run(["--literal-pathspecs", "ls-files", "--stage", "-z", "--", path],
                         limit=256*1024)
        if out.stderr:
            raise Refusal(tr('Git не подтвердил состояние индекса.'))
        return stage_entries(out.stdout, path.encode("utf-8"))

    def _rule_sources(self, target):
        rel = target.relative_to(self.root)
        parent = self.root
        _regular_if_present(parent / ".gitignore")
        for part in rel.parts[:-1]:
            parent /= part
            _regular_if_present(parent, directory=True)
            _regular_if_present(parent / ".gitignore")
        _regular_if_present(self.location.common_dir.path / "info", directory=True)
        _regular_if_present(self.location.common_dir.path / "info" / "exclude")
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home()/".config")
        if not config.is_absolute() or config.drive.startswith("\\\\"):
            raise Refusal(tr('Не подтверждён локальный каталог пользовательских правил.'))
        for directory in [*reversed(config.parents), config, config/"git"]:
            _regular_if_present(directory, directory=True)
        _regular_if_present(config/"git"/"ignore")

    def check(self, path):
        if len(path) > 32767 or re.search(r"~[0-9]+(?:\.|/|$)", path):
            raise Refusal(tr('Неоднозначный короткий путь Windows: укажите полное имя.'))
        target = checked_target(self.root, path)
        self._rule_sources(target)
        reader = self._reader()
        if self._stages(reader, path):
            return IgnoreMatch(kind="tracked")
        raw = path.encode("utf-8")
        result = reader.run(["check-ignore", "-v", "-z", "--stdin"], stdin_data=raw+b"\0",
                            check=False, limit=IGNORE_BYTES)
        return parse_ignore(result.returncode, result.stdout, raw, result.stderr)

    def save(self, snapshot, text, validate):
        if snapshot.location != self.location:
            raise Refusal(tr('Репозиторий изменился; откройте редактор заново.'))
        proposed = snapshot.content.encode(text)
        def late():
            reader = self._reader()
            entries = self._stages(reader, ".gitignore")
            if any(stage != 0 or mode not in (b"100644", b"100755") for mode, stage in entries):
                raise Refusal(tr('Конфликт стадий или особый режим .gitignore: сохранение запрещено.'))
            if self.markers_present():
                raise Refusal(tr('В репозитории выполняется Git-операция. Сохранение запрещено.'))
            validate()
        try:
            if snapshot.file is None:
                saved = create_file(self.path, snapshot.parents, proposed, late)
            else:
                saved = write_file(self.path, snapshot.file, proposed, late)
        except (OSError, Refusal) as error:
            if isinstance(error, Refusal):
                raise Refusal(tr('Сохранение не подтверждено. {0}', error)) from error
            raise Refusal(tr('Файл изменился на диске или Windows отказала в доступе. Черновик сохранён.')) from error
        return IgnoreSnapshot(location=self.location, parents=saved.parents, file=saved,
                              content=IgnoreText.parse(saved.data))
