"""Direct gitlinks and one locally pinned, independently verified child checkout.

No native submodule command is used. The parent index and refs are evidence,
not write targets. No automatic child traversal, transport or filter execution.
"""
from git_visualizer.localization import tr
import hashlib
import os
from pathlib import Path
import re
import stat
from time import monotonic

from git_visualizer.domain.models.submodule import (
    GitlinkEntry, SubmoduleCheckoutPlan, SubmoduleDetail, SubmoduleRefusal,
    SubmoduleSnapshot, SubmoduleState,
)
from git_visualizer.infrastructure.git.git_errors import (
    GitError, GitEnvironmentUnverified, GitLocalReadUnavailable, GitReadLimitError, GitTimeoutError,
)
from git_visualizer.infrastructure.git.bisect_markers import found_markers
from git_visualizer.infrastructure.git.local_refresh_reader import records
from git_visualizer.domain.models.worktree import WorktreeRefusal
from git_visualizer.infrastructure.git.replay_safety import ReplaySafety, local_environment, validate_path
from git_visualizer.infrastructure.git.repository_location import read_location, read_replay_location
from git_visualizer.infrastructure.git.replay_receipt import _check_path
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader
from git_visualizer.infrastructure.git.worktrees import (
    WorktreeStorage, _chain, _link_path, _path_key, _read_file, _scalar, _stamp,
)

MAX_BYTES = 8 * 1024 * 1024
MAX_MODULES = 2000
OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_PATH_KEY = r"^submodule\..*\.path$"
_STALE = "Состояние репозитория или подмодуля изменилось. Обновите список и подтвердите заново."
_UNSAFE = "Не удалось подтвердить физическую привязку или безопасность локального подмодуля."
_DIRTY = "В подмодуле есть изменения, неотслеживаемые или игнорируемые файлы."
_UNAVAILABLE = "Локальная проверка не завершена: объект, метаданные, конфигурация или файлы недоступны."


class _DirtySubmodule(SubmoduleRefusal):
    """The shared clean proof refused dirty files, independently of display language."""


def refuse(reason):
    raise SubmoduleRefusal(reason)


def _safe_reason(error):
    if isinstance(error, (SubmoduleRefusal, WorktreeRefusal)):
        return str(error)
    if isinstance(error, GitReadLimitError):
        return tr('Вывод Git превысил разрешённый предел; список или проверка не подтверждены.')
    if isinstance(error, GitTimeoutError):
        return tr('Истёк предел времени локальной Git-проверки.')
    if isinstance(error, GitEnvironmentUnverified):
        return tr('Среда запуска содержит неподтверждённые параметры Git. Для локальной проверки откройте приложение из обычного терминала; защита не отключается.')
    if isinstance(error, GitLocalReadUnavailable):
        return {
            "Unverified repository hooks": tr('Непроверенные hooks подмодуля: локальное действие запрещено.'),
            "Unverified hooks, filters or Git configuration": tr('Непроверенные hooks, фильтры или конфигурация Git.'),
            "Submodules, symlinks or special tree modes are not supported": tr('Дерево содержит вложенный подмодуль, ссылку или неподдерживаемый тип файла.'),
            "Unverified historical attributes": tr('Не подтверждены атрибуты или фильтры текущего/целевого дерева.'),
            "An unverified attribute applies to a replay path": tr('На путь действует неподтверждённый Git-атрибут или фильтр.'),
            "Shallow, grafted or alternate history is unsupported": tr('Непроверенное shallow/alternate-хранилище объектов.'),
            "Partial clone replay is unsupported": tr('Непроверенное хранилище partial clone.'),
            "Partial clone or uncertain alternative object storage": tr('Версия Git не гарантирует локальность чтения partial clone/alternate.'),
            "A Git metadata lock is already present": tr('Git-метаданные заблокированы.'),
            "Replay safety proof exceeded the time limit": tr('Истёк предел времени доказательства безопасного checkout.'),
            "An index entry hides worktree changes": tr('Флаги индекса скрывают локальные изменения.'),
            "An ignored, untracked or non-regular file obstructs the replay": tr('Непроверенный, игнорируемый или неотслеживаемый файл препятствует checkout.'),
        }.get(str(error), tr(_UNAVAILABLE))
    return tr(_UNAVAILABLE)


def _digest(*evidence):
    return hashlib.sha256(repr(evidence).encode("utf-8")).hexdigest()


def _oid(raw):
    if not OID.fullmatch(raw):
        refuse(tr('Неверный или неполный OID.'))
    return raw.decode("ascii")


def _safe_path(raw):
    try:
        # Windows path syntax is deliberately stricter than Git's byte framing.
        return validate_path(raw), True
    except (ValueError, UnicodeError, GitError):
        display = raw.decode("utf-8", "backslashreplace")
        display = "".join(c if ord(c) >= 32 and ord(c) != 127 else chr(92) + f"x{ord(c):02x}" for c in display)
        return display, False


def parse_gitlinks(index: bytes, tree: bytes, mapping: dict[bytes, str]):
    """NUL paths, first TAB only; include removed and conflicted gitlinks."""
    entries, stages, heads = set(), {}, {}
    if len(index) > MAX_BYTES or len(tree) > MAX_BYTES:
        refuse(tr('Превышен предел 8 МиБ списка gitlink.'))
    for row in records(index):
        metadata, tab, raw = row.partition(b"\t")
        fields = metadata.split()
        if not tab or not raw or len(fields) != 3 or fields[2] not in (b"0", b"1", b"2", b"3"):
            refuse(tr('Неполный список индекса.'))
        mode, oid, stage = fields
        obj = _oid(oid)
        slot = stages.setdefault(raw, {})
        if stage in slot:
            refuse(tr('Повторная стадия индекса.'))
        slot[stage] = (mode, obj)
        if mode == b"160000":
            entries.add(raw)
    for row in records(tree):
        metadata, tab, raw = row.partition(b"\t")
        fields = metadata.split()
        if not tab or not raw or len(fields) != 3:
            refuse(tr('Неполный список дерева HEAD.'))
        mode, kind, oid = fields
        obj = _oid(oid)
        if mode == b"160000":
            if kind != b"commit" or raw in heads:
                refuse(tr('Неоднозначный gitlink в HEAD.'))
            entries.add(raw)
            heads[raw] = obj
    if len(entries) > MAX_MODULES:
        refuse(tr('Превышен предел 2 000 подмодулей. Полный список не подтверждён.'))
    result = []
    aliases = {}
    for raw in entries:
        name, valid = _safe_path(raw)
        if valid:
            for i in range(1, len(name.split("/")) + 1):
                prefix = "/".join(name.split("/")[:i])
                aliases.setdefault(prefix.casefold(), set()).add(prefix)
    for raw in sorted(entries):
        name, valid = _safe_path(raw)
        if valid:
            parts = name.split("/")
            valid = all(len(aliases["/".join(parts[:i]).casefold()]) == 1 for i in range(1, len(parts)+1))
        slot = stages.get(raw, {})
        stage0 = slot.get(b"0")
        unmerged = bool(set(slot) - {b"0"})
        result.append(GitlinkEntry(raw_path=raw, path=name, name=mapping.get(raw),
            head_oid=heads.get(raw), index_oid=stage0[1] if stage0 and stage0[0] == b"160000" and not unmerged else None,
            unmerged=unmerged, addressable=valid))
    return tuple(result)


def parse_mapping(raw):
    """The config invocation requests only path keys, never submodule URLs."""
    mapping, names, aliases = {}, set(), set()
    for row in records(raw):
        key, lf, path = row.partition(b"\n")
        if not lf or not key.startswith(b"submodule.") or not key.endswith(b".path") or not path:
            refuse(tr('Неоднозначный mapping .gitmodules.'))
        name, valid = _safe_path(key[10:-5])
        name_path, path_valid = _safe_path(path)
        if not valid or not path_valid:
            refuse(tr('Неоднозначный mapping .gitmodules.'))
        if path in mapping or name.casefold() in names or name_path.casefold() in aliases:
            refuse(tr('Повторяющийся mapping .gitmodules.'))
        names.add(name.casefold())
        aliases.add(name_path.casefold())
        mapping[path] = name
    return mapping


def _remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        refuse(tr('Истёк предел времени локальной проверки подмодуля.'))
    return seconds


class _DeadlineRunner:
    """Bound even the existing three-path repository-location probe."""
    def __init__(self, runner, deadline):
        self.runner, self.deadline = runner, deadline

    def run_bytes(self, args, **kwargs):
        available = _remaining(self.deadline)
        kwargs["timeout"] = min(kwargs.get("timeout", available), available)
        return self.runner.run_bytes(args, **kwargs)

    def probe_no_lazy_fetch(self, *, cwd, timeout):
        timeout = min(timeout, _remaining(self.deadline))
        if callable(getattr(type(self.runner), "probe_no_lazy_fetch", None)):
            return self.runner.probe_no_lazy_fetch(cwd=cwd, timeout=timeout)
        return self.runner.run_bytes(["--no-lazy-fetch", "--version"], cwd=cwd,
                                     timeout=timeout, max_bytes=65536, check=False)


class _ChildSafety(ReplaySafety):
    """The only exception is a verified own core.worktree in an absorbed child.

    The old ReplaySafety and its submodule/rewrite refusals remain unchanged.
    Even a matching inherited or duplicate core.worktree is not accepted.
    """
    def __init__(self, runner, path, *, expected, timeout):
        self.expected = expected
        super().__init__(runner, path, timeout=timeout)
        if self.location != expected:
            refuse(tr(_STALE))

    def _read_location(self):
        def verify_objects(cwd, raw, expected_obj):
            actual = _link_path(cwd, raw.decode("utf-8", "strict"))
            if (_path_key(actual) != _path_key(expected_obj)
                    or _chain(actual) != _chain(expected_obj)):
                refuse(tr(_UNSAFE))
        # One native location command proves the actual objects path as
        # well, including the original component/reparse checks. Repeated
        # independently for _late and the post-write safety construction.
        return read_replay_location(_DeadlineRunner(self.runner, self.deadline),
                                    self.path, verify_object_path=verify_objects)

    def _read_prefix(self, timeout):
        # Like BisectSafety: _config and _storage reject all promisor config,
        # pack markers, alternates, grafts and replacements on BOTH Git
        # versions before object reads. _read_location verifies their actual
        # directory, with the additional child lexical/identity proof above.
        return LocalObjectReader.no_lazy_prefix(
            _DeadlineRunner(self.runner, self.deadline), self.path,
            _remaining(self.deadline))

    def _config(self, *, names=None, values=None):
        names = self._config_names() if names is None else names
        core = [k for k in names if k.lower() == b"core.worktree"]
        bound = b""
        if core:
            if len(core) != 1 or self.location != self.expected:
                refuse(tr(_UNSAFE))
            effective = self.raw(["config", "--null", "--get-all", "core.worktree"], limit=65536)
            local = self.raw(["config", "--local", "--null", "--get-all", "core.worktree"], limit=65536)
            vals = records(effective.stdout)
            if effective.stdout != local.stdout or len(vals) != 1:
                refuse(tr(_UNSAFE))
            value = vals[0].decode("utf-8", "strict")
            if not value or any(ord(c) < 32 for c in value):
                refuse(tr(_UNSAFE))
            target = _link_path(self.expected.git_dir.path, value)
            if (_path_key(target) != _path_key(self.expected.worktree.path)
                    or _chain(target) != self.expected.worktree):
                refuse(tr(_UNSAFE))
            bound = effective.stdout
        elif self.expected.git_dir.path != self.expected.worktree.path / ".git":
            refuse(tr(_UNSAFE))
        coreless = [k for k in names if k.lower() != b"core.worktree"]
        return _digest(super()._config(names=coreless, values=values), bound)


class SubmoduleStorage:
    def __init__(self, runner, path):
        self.runner, self.path = runner, path
        self.worktrees = WorktreeStorage(runner, path)

    remaining = staticmethod(_remaining)

    def _reader(self, path, deadline):
        return LocalObjectReader(_DeadlineRunner(self.runner, deadline), path,
                                 self.remaining(deadline))

    def _location(self, path, deadline):
        return read_location(_DeadlineRunner(self.runner, deadline), path)

    def _raw(self, args, deadline, *, path=None, prefix=(), limit=MAX_BYTES, check=True, writing=False):
        return self.runner.run_bytes([*prefix, "--no-pager", "--no-replace-objects", *args],
            cwd=path or self.path, timeout=self.remaining(deadline), max_bytes=limit,
            read_only=not writing, check=check, environment=local_environment())

    def _physical(self, location):
        for identity in (location.worktree, location.git_dir, location.common_dir):
            if identity.path.drive.startswith("\\") or _chain(identity.path) != identity:
                refuse(tr(_STALE))
        gitfile = location.worktree.path / ".git"
        if location.git_dir.path == gitfile:
            if _chain(gitfile) != location.git_dir:
                refuse(tr(_STALE))
        else:
            raw, _ = _read_file(gitfile, 65536)
            if not raw.startswith(b"gitdir: "):
                refuse(tr(_UNSAFE))
            path = _link_path(gitfile.parent, raw[8:].removesuffix(b"\n").removesuffix(b"\r").decode("utf-8", "strict"))
            if _chain(path) != location.git_dir:
                refuse(tr(_STALE))

    def _file_evidence(self, path, limit=MAX_BYTES):
        try:
            raw, stamp = _read_file(path, limit)
        except FileNotFoundError:
            return None
        return _digest(raw, stamp)

    def _mapping(self, location, deadline):
        path = location.worktree.path / ".gitmodules"
        before = self._file_evidence(path)
        if before is None:
            return {}, None, None
        result = self._raw(["config", "--no-includes", "--null", "--file", str(path),
                            "--get-regexp", _PATH_KEY], deadline, check=False)
        if self._file_evidence(path) != before:
            refuse(tr(_STALE))
        try:
            if result.returncode not in (0, 1) or result.returncode == 1 and (result.stdout or result.stderr):
                refuse(tr('Не удалось разобрать mapping .gitmodules.'))
            return parse_mapping(result.stdout), before, None
        except (SubmoduleRefusal, GitError):
            return {}, before, tr('Mapping .gitmodules не подтверждён: открытие и checkout недоступны.')

    def _parent_evidence(self, location, deadline, prefix):
        self._physical(location)
        admin = location.git_dir.path
        head = self._file_evidence(admin / "HEAD", 65536)
        if head is None:
            refuse(tr(_UNSAFE))
        # Exact raw index bytes, including entry flags, stat cache and extension
        # records. Reading the listing alone cannot detect those changes.
        index = self._file_evidence(admin / "index")
        for path in (admin / "index.lock", admin / "HEAD.lock", location.common_dir.path / "config.lock"):
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            refuse(tr('Обнаружена активная блокировка Git.'))
        refs = self._raw(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)"],
                         deadline, prefix=prefix).stdout
        if refs and not refs.endswith(b"\n"):
            refuse(tr(_UNAVAILABLE))
        for row in refs.split(b"\n")[:-1]:
            fields = row.split(b"\0")
            if len(fields) != 3 or not fields[0].startswith(b"refs/") or not OID.fullmatch(fields[1]):
                refuse(tr(_UNAVAILABLE))
        return _digest(location, head, index, refs)

    def _head(self, path, deadline, prefix):
        result = self._raw(["rev-parse", "--verify", "-q", "HEAD^{commit}"], deadline,
                           path=path, prefix=prefix, check=False, limit=128)
        if result.returncode == 0:
            return _oid(result.stdout.removesuffix(b"\n"))
        if result.returncode == 1 and not result.stdout:
            branch = self._raw(["symbolic-ref", "-q", "HEAD"], deadline, path=path, prefix=prefix,
                               limit=65536, check=False)
            if branch.returncode == 0 and branch.stdout.startswith(b"refs/heads/") and branch.stdout.endswith(b"\n"):
                ref = branch.stdout[:-1].decode("utf-8", "strict")
                check = self._raw(["show-ref", "--verify", "--quiet", ref], deadline,
                                  path=path, prefix=prefix, limit=65536, check=False)
                if check.returncode == 1:
                    return None
        refuse(tr('HEAD недоступен или повреждён.'))

    def list(self, *, timeout=30):
        deadline = monotonic() + min(timeout, 30)
        try:
            local_environment()
            location = self._location(self.path, deadline)
            self._physical(location)
            if location.worktree.path != self.path.resolve(strict=True):
                refuse(tr(_UNSAFE))
            prefix = self._reader(self.path, deadline).prefix
            before = self._parent_evidence(location, deadline, prefix)
            mapping, mapping_proof, warning = self._mapping(location, deadline)
            head = self._head(self.path, deadline, prefix)
            index = self._raw(["ls-files", "--stage", "-z"], deadline, prefix=prefix).stdout
            tree = self._raw(["ls-tree", "-r", "-z", head], deadline, prefix=prefix).stdout if head else b""
            if len(index) + len(tree) > MAX_BYTES:
                refuse(tr('Превышен суммарный предел 8 МиБ списка gitlink.'))
            entries = parse_gitlinks(index, tree, mapping)
            if (self._location(self.path, deadline) != location or
                    self._parent_evidence(location, deadline, prefix) != before or
                    self._file_evidence(location.worktree.path / ".gitmodules") != mapping_proof or
                    self._head(self.path, deadline, prefix) != head):
                refuse(tr(_STALE))
            return SubmoduleSnapshot(source=location, entries=entries, parent_head=head,
                                     evidence=_digest(before, mapping_proof, index, tree, head),
                                     index_digest=hashlib.sha256(index).hexdigest(),
                                     parent_proof=before, mapping_proof=mapping_proof, warning=warning)
        except (OSError, ValueError, UnicodeError, GitError) as error:
            if isinstance(error, SubmoduleRefusal):
                raise
            raise SubmoduleRefusal(_safe_reason(error)) from error

    def _fresh(self, expected, entry, deadline):
        live = self.list(timeout=self.remaining(deadline))
        if live != expected or entry not in live.entries:
            refuse(tr(_STALE))
        return live

    def _child_config_before_discovery(self, work, gitdir, deadline):
        # A Git command in an unverified child may follow core.worktree or
        # commondir. Use a fixed verified config path from the parent cwd to
        # check it first, without evaluating includes or URL/credential values.
        try:
            (gitdir.path / "commondir").lstat()
        except FileNotFoundError:
            pass
        else:
            refuse(tr(_UNSAFE))
        config = gitdir.path / "config"
        before = _check_path(config)
        if before.st_size > 1024 * 1024:
            refuse(tr(_UNSAFE))
        args = ["config", "--no-includes", "--null", "--file", str(config)]
        names = records(self._raw([*args, "--name-only", "--list"], deadline, limit=1024**2).stdout)
        if any(k.lower().startswith((b"include.", b"includeif.")) for k in names):
            refuse(tr(_UNSAFE))
        core = self._raw([*args, "--get-all", "core.worktree"], deadline, check=False, limit=65536)
        if core.returncode == 0:
            values = records(core.stdout)
            if len(values) != 1:
                refuse(tr(_UNSAFE))
            value = values[0].decode("utf-8", "strict")
            if not value or any(ord(c) < 32 for c in value):
                refuse(tr(_UNSAFE))
            target = _link_path(gitdir.path, value)
            if _path_key(target) != _path_key(work.path) or _chain(target) != work:
                refuse(tr(_UNSAFE))
        elif (core.returncode != 1 or core.stdout or core.stderr
              or gitdir.path != work.path / ".git"):
            refuse(tr(_UNSAFE))
        if _stamp(_check_path(config)) != _stamp(before):
            refuse(tr(_STALE))

    def _child(self, source, entry, deadline):
        if not entry.addressable or not entry.name:
            refuse(tr('Нет однозначного локального mapping .gitmodules.'))
        path = source.worktree.path.joinpath(*entry.path.split("/"))
        try:
            work = _chain(path)
        except FileNotFoundError:
            return None
        marker = path / ".git"
        try:
            info = marker.lstat()
        except FileNotFoundError:
            # NEVER let rev-parse discover the ancestor superproject.
            return None
        if stat.S_ISDIR(info.st_mode):
            gitdir = _chain(marker)
        else:
            raw, _ = _read_file(marker, 65536)
            if not raw.startswith(b"gitdir: "):
                refuse(tr(_UNSAFE))
            value = raw[8:].removesuffix(b"\n").removesuffix(b"\r").decode("utf-8", "strict")
            if not value or any(ord(c) < 32 for c in value):
                refuse(tr(_UNSAFE))
            target = _link_path(path, value)
            # Direct absorbed module metadata, not an arbitrary external repo
            # or parent's admin directory. A slash in a mapped name is literal.
            allowed = {root.path.joinpath("modules", *entry.name.split("/"))
                       for root in (source.git_dir, source.common_dir)}
            if _path_key(target) not in {_path_key(x) for x in allowed}:
                refuse(tr(_UNSAFE))
            gitdir = _chain(target)
        self._child_config_before_discovery(work, gitdir, deadline)
        child = self._location(path, deadline)
        self._physical(child)
        if (child.worktree != work or child.git_dir != gitdir or child.common_dir != gitdir
                or child.common_dir.key == source.common_dir.key
                or child.worktree.key == source.worktree.key):
            refuse(tr(_UNSAFE))
        return child

    def _branch(self, proof, head_oid):
        result = proof.raw(["symbolic-ref", "-q", "HEAD"], check=False, limit=65536)
        if result.returncode == 0:
            return proof.branch(symbolic=result)
        if result.returncode == 1 and not result.stdout and _scalar(proof.location.git_dir.path / "HEAD") == head_oid:
            return None
        refuse(tr('HEAD подмодуля не подтверждён.'))

    def _writer_proof(self, expected, entry, child, deadline):
        # The strict existing history safety guard is reused, not weakened for
        # other operations. Submodule checkout is allowed only on the direct
        # already-initialized leaf whose pointer has been verified.
        proof = _ChildSafety(self.runner, child.worktree.path, expected=child,
                             timeout=self.remaining(deadline))
        if proof.markers():
            refuse(tr('В подмодуле выполняется Git-операция.'))
        try:
            (child.common_dir.path / "config.lock").lstat()
        except FileNotFoundError:
            pass
        else:
            refuse(tr('Конфигурация подмодуля заблокирована.'))
        attrs = self.worktrees._external_attributes(proof)
        raw_head = self._file_evidence(child.git_dir.path / "HEAD", 65536)
        raw_index = self._file_evidence(child.git_dir.path / "index")
        old = proof.head()
        branch = self._branch(proof, old)
        target = entry.index_oid
        if not target or len(target) != 40:
            refuse(tr('Нужен существующий stage 0 и полный SHA-1 коммита.'))
        if proof.raw(["cat-file", "-t", target], check=False, limit=128).stdout != b"commit\n":
            refuse(tr('Коммит stage 0 отсутствует в локальном подмодуле.'))
        # Verify both trees and all blobs; no nested gitlinks/symlinks, unknown
        # historical attrs, or path aliases. Check live attrs BEFORE status.
        tracked = set()
        try:
            clean = self.worktrees._clean_proof(proof, old, deadline,
                next_oid=target, verified_tracked=tracked, dirty_reason=_DIRTY)
        except WorktreeRefusal as error:
            if str(error) == _DIRTY:
                raise _DirtySubmodule(tr(_DIRTY)) from error
            raise
        except ValueError as error:
            raise SubmoduleRefusal(tr('Не удалось доказать побайтовую чистоту подмодуля.')) from error
        if branch is None and old != target:
            refs = proof.raw(["for-each-ref", "--contains", old, "--format=%(refname)%00%(symref)",
                              "refs/heads", "refs/tags"], limit=MAX_BYTES).stdout
            if refs and not refs.endswith(b"\n"):
                refuse(tr(_UNAVAILABLE))
            stable = False
            for line in refs.split(b"\n")[:-1]:
                fields = line.split(b"\0")
                if len(fields) != 2 or not fields[0].startswith((b"refs/heads/", b"refs/tags/")):
                    refuse(tr(_UNAVAILABLE))
                if not fields[1]:
                    stable = True
            if not stable:
                refuse(tr('Прежний detached HEAD не сохранён в локальной ветке или теге.'))
        refs = proof.refs()
        proof.verify_again()
        if proof.markers() or self.worktrees._external_attributes(proof) != attrs or self._child(expected.source, entry, deadline) != child:
            refuse(tr(_STALE))
        if raw_head is None or self._file_evidence(child.git_dir.path / "HEAD", 65536) != raw_head or self._file_evidence(child.git_dir.path / "index") != raw_index:
            refuse(tr(_STALE))
        return SubmoduleCheckoutPlan(snapshot=expected, entry=entry, child=child,
            old_oid=old, branch=branch, target_oid=target,
            proof=_digest(clean, proof.config, attrs, raw_head, raw_index, refs),
            refs_digest=refs, config_digest=_digest(proof.config, attrs),
            raw_head=raw_head, raw_index=raw_index, clean_digest=clean,
            tracked_paths=tuple(sorted(tracked)))

    def verify_open(self, expected, entry, *, timeout=30):
        deadline = monotonic() + min(timeout, 30)
        self._fresh(expected, entry, deadline)
        try:
            child = self._child(expected.source, entry, deadline)
            if child is None:
                refuse(tr('Подмодуль не инициализирован.'))
            # Opening the normal tab loads status/history. Establish that this
            # explicit local leaf can do so without executing external filters
            # or triggering retrieval, even if its own present files are dirty.
            proof = _ChildSafety(self.runner, child.worktree.path, expected=child,
                                 timeout=self.remaining(deadline))
            self.worktrees._external_attributes(proof)
            if proof.raw(["config", "--get-all", "core.fsmonitor"], check=False, limit=65536).returncode != 1:
                refuse(tr('Не подтверждена безопасная локальная конфигурация открытия.'))
            head = proof.head()
            paths = proof.checkout_paths((head,), verify_blobs=True)
            proof.protect_paths(paths)
            proof.verify_again()
            if self._child(expected.source, entry, deadline) != child:
                refuse(tr(_STALE))
            return child
        except (OSError, ValueError, UnicodeError, GitError) as error:
            if isinstance(error, SubmoduleRefusal):
                raise
            raise SubmoduleRefusal(tr(_UNSAFE)) from error

    def inspect(self, expected, entry, *, timeout=30):
        deadline = monotonic() + min(timeout, 30)
        self._fresh(expected, entry, deadline)
        if entry.unmerged or entry.index_oid is None:
            state = SubmoduleState.CONFLICT
        else:
            state = SubmoduleState.UNKNOWN
        try:
            child = self._child(expected.source, entry, deadline)
            if child is None:
                return SubmoduleDetail(entry=entry, state=state if state is SubmoduleState.CONFLICT else SubmoduleState.UNINITIALIZED,
                                      reason=tr('Сначала инициализируйте подмодуль самостоятельно.'))
            prefix = self._reader(child.worktree.path, deadline).prefix
            head = self._head(child.worktree.path, deadline, prefix)
            branch_result = self._raw(["symbolic-ref", "-q", "HEAD"], deadline,
                path=child.worktree.path, prefix=prefix, check=False, limit=65536)
            branch = branch_result.stdout.removesuffix(b"\n").decode("utf-8", "strict") if branch_result.returncode == 0 else None
            if state is SubmoduleState.CONFLICT:
                return SubmoduleDetail(entry=entry, state=state, location=child, oid=head, branch=branch,
                                      reason=tr('Нет однозначного gitlink stage 0. Checkout недоступен.'))
        except (OSError, ValueError, UnicodeError, GitError):
            return SubmoduleDetail(entry=entry, state=SubmoduleState.UNAVAILABLE, reason=tr(_UNSAFE))
        try:
            if head is None:
                refuse(tr('В подмодуле нет локального HEAD.'))
            plan = self._writer_proof(expected, entry, child, deadline)
            self._fresh(expected, entry, deadline)
            return SubmoduleDetail(entry=entry, location=child, oid=plan.old_oid, branch=plan.branch,
                state=SubmoduleState.MATCH if plan.old_oid == plan.target_oid else SubmoduleState.DIFFERENT,
                plan=plan)
        except (OSError, ValueError, UnicodeError, GitError) as error:
            reason = _safe_reason(error)
            return SubmoduleDetail(entry=entry, location=child, oid=head, branch=branch,
                state=SubmoduleState.DIRTY if isinstance(error, _DirtySubmodule) else SubmoduleState.UNAVAILABLE, reason=reason)

    def _late_tree(self, plan, deadline):
        # Same byte/stamp digest as WorktreeStorage._clean_proof, without
        # another Git status. Refuse unknown objects before opening any bytes.
        allowed = set(plan.tracked_paths)
        folders = {p.as_posix() for x in allowed for p in Path(x).parents} - {"."}
        root = plan.child.worktree.path
        stack, evidence, count, size = [root], [], 0, 0
        while stack:
            folder = stack.pop()
            _check_path(folder, directory=True)
            with os.scandir(folder) as children:
                for item in children:
                    self.remaining(deadline)
                    count += 1
                    if count > 20000:
                        refuse(tr(_STALE))
                    path = Path(item.path)
                    if folder == root and path.name == ".git":
                        continue
                    relative = path.relative_to(root).as_posix()
                    validate_path(relative.encode("utf-8"))
                    if stat.S_ISDIR(path.lstat().st_mode):
                        if relative not in folders:
                            refuse(tr(_STALE))
                        _check_path(path, directory=True)
                        stack.append(path)
                        continue
                    if relative not in allowed or self.worktrees._sensitive(Path(relative)):
                        refuse(tr(_STALE))
                    data, stamp = _read_file(path, 64 * 1024 * 1024 - size)
                    size += len(data)
                    evidence.append((relative, stamp, hashlib.sha256(data).hexdigest()))
        if {item[0] for item in evidence} != allowed:
            refuse(tr(_STALE))
        if hashlib.sha256(repr(sorted(evidence)).encode("utf-8")).hexdigest() != plan.clean_digest:
            refuse(tr(_STALE))

    def _late(self, plan, deadline):
        # The second parent proof was after the full child proof. Recheck
        # child/config/ref/bytes and cheap parent evidence immediately before
        # the permit. External Git is not governed by the application's lock.
        child = self._child(plan.snapshot.source, plan.entry, deadline)
        if child != plan.child:
            refuse(tr(_STALE))
        proof = _ChildSafety(self.runner, child.worktree.path, expected=child,
                             timeout=self.remaining(deadline))
        if (proof.markers() or proof.refs() != plan.refs_digest or proof.head() != plan.old_oid
                or self._branch(proof, plan.old_oid) != plan.branch
                or _digest(proof.config, self.worktrees._external_attributes(proof)) != plan.config_digest
                or self._file_evidence(child.git_dir.path / "HEAD", 65536) != plan.raw_head
                or self._file_evidence(child.git_dir.path / "index") != plan.raw_index):
            refuse(tr(_STALE))
        self._late_tree(plan, deadline)
        parent = plan.snapshot.source
        if (self._location(self.path, deadline) != parent
                or self._parent_evidence(parent, deadline, ()) != plan.snapshot.parent_proof
                or self._file_evidence(parent.worktree.path / ".gitmodules") != plan.snapshot.mapping_proof):
            refuse(tr(_STALE))
        root = parent.git_dir.path
        for marker in ("rebase-merge", "rebase-apply", "sequencer", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
            try:
                (root / marker).lstat()
            except FileNotFoundError:
                continue
            refuse(tr(_STALE))
        if found_markers(root):
            refuse(tr(_STALE))

    def checkout(self, plan, *, timeout=120, pre_write_check=None):
        if not isinstance(plan, SubmoduleCheckoutPlan):
            refuse(tr(_STALE))
        deadline = monotonic() + min(timeout, 120)
        try:
            self._parent_write_guard(plan.snapshot.source, deadline)
            self._fresh(plan.snapshot, plan.entry, deadline)
            child = self._child(plan.snapshot.source, plan.entry, deadline)
            if child != plan.child:
                refuse(tr(_STALE))
            current = self._writer_proof(plan.snapshot, plan.entry, child, deadline)
            if current != plan:
                refuse(tr(_STALE))
            self._fresh(plan.snapshot, plan.entry, deadline)
            self._late(plan, deadline)
            # The final reservation is held across preflight, writer and post
            # verification. One atomic permit claim; never submit a nested task.
            if pre_write_check is not None:
                pre_write_check()
            if plan.old_oid != plan.target_oid:
                self._raw(["-c", "submodule.recurse=false", "-c", "gc.auto=0",
                           "-c", "maintenance.auto=false", "checkout", "--detach", plan.target_oid],
                          deadline, path=child.worktree.path, writing=True)
                final = _ChildSafety(self.runner, child.worktree.path, expected=child,
                                     timeout=self.remaining(deadline))
                if (final.head() != plan.target_oid or self._branch(final, plan.target_oid) is not None or
                        final.refs() != plan.refs_digest or final.markers()):
                    refuse(tr('Checkout завершился с неподтверждённым состоянием подмодуля.'))
                if _digest(final.config, self.worktrees._external_attributes(final)) != plan.config_digest:
                    refuse(tr('Конфигурация подмодуля изменилась во время checkout.'))
                self.worktrees._clean_proof(final, plan.target_oid, deadline)
            live = self._fresh(plan.snapshot, plan.entry, deadline)
            if self._child(live.source, plan.entry, deadline) != child:
                refuse(tr(_STALE))
            return live
        except (OSError, ValueError, UnicodeError, GitError) as error:
            if isinstance(error, SubmoduleRefusal):
                raise
            raise SubmoduleRefusal(_safe_reason(error) + tr(' Checkout не подтверждён. Проверьте фактическое состояние; автоматического повтора не будет.')) from error

    def _parent_write_guard(self, location, deadline):
        # No parent mutation or recursive status. Check only safe marker and
        # metadata proof, retaining fail-closed behavior with unknown config.
        guard = ReplaySafety(self.runner, self.path, timeout=self.remaining(deadline))
        if guard.location != location or guard.markers():
            refuse(tr('В суперрепозитории выполняется Git-операция или изменилась его привязка.'))
