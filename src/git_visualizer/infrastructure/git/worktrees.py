"""Bounded local worktree registry and one explicitly reviewed native writer.

Native porcelain is not evidence that a legacy worktree is unlocked. Every
accessible row is independently tied to the real common-dir and admin files.
Only a proven target is opened or removed; the application owns tab admission.
"""
from git_visualizer.localization import tr
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
from time import monotonic

from git_visualizer.domain.models.repository_location import RepositoryLocation
from git_visualizer.domain.models.worktree import (
    WorktreeAddPlan, WorktreeBranch, WorktreeEntry, WorktreeRefusal,
    WorktreeRemovePlan, WorktreeSnapshot,
)
from git_visualizer.infrastructure.git.git_errors import GitError, GitLocalReadUnavailable
from git_visualizer.infrastructure.git.repository_location import directory_identity, read_location
from git_visualizer.infrastructure.git.replay_receipt import _check_path
from git_visualizer.infrastructure.git.replay_safety import (
    ReplaySafety, local_environment, validate_path,
)

MAX_ROWS = 1000
MAX_BYTES = 2 * 1024 * 1024
MAX_FILES = 10000
MAX_FILE_BYTES = 64 * 1024 * 1024
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_INCOMPLETE = "Список рабочих деревьев не удалось проверить полностью. Запись недоступна."
_STALE = "Состояние рабочих деревьев изменилось. Обновите список и подтвердите заново."
_UNVERIFIED = "Не удалось подтвердить физическую привязку рабочего дерева."


def refuse(message):
    raise WorktreeRefusal(message)


def _path_key(path):
    return os.path.normcase(os.path.normpath(os.fspath(path)))


def _path(raw):
    value = Path(raw)
    if (not value.is_absolute() or value.drive.startswith("\\\\")
            or any(ord(c) < 32 for c in str(raw))
            or any(part in (".", "..") for part in value.parts)):
        raise ValueError("Invalid local worktree path")
    for part in value.parts[1:]:
        validate_path(part.encode("utf-8"))
    return value


def _chain(path):
    """Reject links/reparse components before resolving; identity alone is insufficient."""
    for part in (*reversed(path.parents), path):
        _check_path(part, directory=True)
    identity = directory_identity(path)
    if _path_key(identity.path) != _path_key(path):
        raise ValueError("Ambiguous directory")
    return identity


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _read_file(path, limit):
    before = _check_path(path)
    if before.st_size > limit:
        raise ValueError("File proof exceeds limit")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        # Windows Python may expose different ctime semantics for stat and
        # fstat. Compare identity/size/mtime/mode/link count across APIs, and
        # compare the full stamp including ctime within each API independently.
        if _stamp(opened)[:5] != _stamp(before)[:5] or opened.st_nlink != before.st_nlink:
            raise ValueError("File identity changed")
        raw = stream.read(limit + 1)
        if _stamp(os.fstat(stream.fileno())) != _stamp(opened):
            raise ValueError("File changed during read")
    if len(raw) != before.st_size or len(raw) > limit or _stamp(_check_path(path)) != _stamp(before):
        raise ValueError("File changed during read")
    return raw, _stamp(before)


def _scalar(path):
    raw, _ = _read_file(path, 65536)
    value = raw.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8", "strict")
    if not value or any(ord(c) < 32 for c in value):
        raise ValueError("Invalid scalar metadata")
    return value


def _locked(admin):
    try:
        # The reason can be user data. Never read or display it.
        _check_path(admin / "locked")
    except FileNotFoundError:
        return False
    return True


def _link_path(containing, value):
    target = Path(value)
    if not target.is_absolute():
        target = containing / target
    return Path(os.path.abspath(target))


@dataclass(frozen=True, kw_only=True)
class _Listed:
    path: Path
    oid: str | None
    branch: str | None
    detached: bool
    main: bool
    bare: bool
    locked: bool
    prunable: bool


def parse_worktree_porcelain(raw: bytes, *, modern: bool):
    """Strict framing, preserving independent valid rows on a bad snapshot."""
    sep = b"\0" if modern else b"\n"
    if not raw or len(raw) > MAX_BYTES or not raw.endswith(sep * 2):
        return (), False
    groups = raw[:-2].split(sep * 2)
    if len(groups) > MAX_ROWS:
        groups = groups[:MAX_ROWS]
        complete = False
    else:
        complete = True
    result, seen = [], set()
    for i, group in enumerate(groups):
        try:
            lines = group.split(sep)
            if not lines or not lines[0].startswith(b"worktree "):
                raise ValueError("Missing worktree path")
            value = lines[0][9:].decode("utf-8", "strict")
            path = _path(value)
            if _path_key(path) in seen:
                raise ValueError("Duplicate worktree")
            values = {}
            for line in lines[1:]:
                key, blank, arg = line.partition(b" ")
                if key in values or key not in (b"HEAD", b"branch", b"detached", b"bare",
                                                 b"locked", b"prunable"):
                    raise ValueError("Unknown or duplicate field")
                if key in (b"detached", b"bare") and blank:
                    raise ValueError("Invalid marker")
                if key in (b"HEAD", b"branch") and (not blank or not arg):
                    raise ValueError("Missing value")
                values[key] = arg
            bare = b"bare" in values
            detached = b"detached" in values
            oid = values.get(b"HEAD", b"").decode("ascii")
            branch = values.get(b"branch", b"").decode("utf-8", "strict") or None
            if bare:
                if not i == 0 or oid or branch or detached:
                    raise ValueError("Invalid bare record")
            elif not OID.fullmatch(oid) or bool(branch) == detached:
                raise ValueError("Invalid checkout record")
            if branch and (not branch.startswith("refs/heads/") or
                           any(ord(c) < 33 for c in branch)):
                raise ValueError("Invalid branch")
            if not modern and (b"locked" in values or b"prunable" in values):
                # Legacy reason text can contain LF; never interpret it as new fields.
                raise ValueError("Unexpected legacy marker")
            seen.add(_path_key(path))
            result.append(_Listed(path=path, oid=oid if oid and set(oid) != {"0"} else None,
                                  branch=branch, detached=detached, main=i == 0, bare=bare,
                                  locked=b"locked" in values, prunable=b"prunable" in values))
        except (ValueError, UnicodeError, GitError):
            complete = False
    return tuple(result), complete


class WorktreeStorage:
    def __init__(self, runner, path):
        self.runner, self.path = runner, path

    @staticmethod
    def remaining(deadline):
        seconds = deadline - monotonic()
        if seconds <= 0:
            refuse(tr('Истёк предел времени проверки рабочих деревьев.'))
        return seconds

    def _raw(self, args, deadline, *, limit=MAX_BYTES, check=True, read_only=True, cwd=None,
             stdin_data=None):
        return self.runner.run_bytes(args, cwd=cwd or self.path, timeout=self.remaining(deadline),
                                     max_bytes=limit, check=check, read_only=read_only,
                                     stdin_data=stdin_data, environment=local_environment())

    def _refs(self, deadline):
        raw = self._raw(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)"],
                        deadline).stdout
        if raw and not raw.endswith(b"\n"):
            refuse(tr(_INCOMPLETE))
        refs = {}
        for row in raw.split(b"\n")[:-1]:
            fields = row.split(b"\0")
            if len(fields) != 3:
                refuse(tr(_INCOMPLETE))
            name, oid, sym = (field.decode("utf-8", "strict") for field in fields)
            if not name.startswith("refs/") or not OID.fullmatch(oid) or name in refs:
                refuse(tr(_INCOMPLETE))
            refs[name] = (oid, sym)
        return refs, hashlib.sha256(raw).hexdigest()

    def _registry(self, common, deadline):
        folder = common.path / "worktrees"
        registry, complete = {}, True
        try:
            _chain(folder)
        except FileNotFoundError:
            return registry, complete
        except (ValueError, OSError):
            return registry, False
        with os.scandir(folder) as children:
            for i, child in enumerate(children):
                self.remaining(deadline)
                if i >= MAX_ROWS:
                    complete = False
                    break
                admin = Path(child.path)
                try:
                    admin_identity = _chain(admin)
                    gitfile = _link_path(admin, _scalar(admin / "gitdir"))
                    if gitfile.name != ".git":
                        raise ValueError("Invalid administrative backlink")
                    target = _path(gitfile.parent)
                    if _chain(_link_path(admin, _scalar(admin / "commondir"))) != common:
                        raise ValueError("Unexpected common directory")
                    key = _path_key(target)
                    if key in registry:
                        raise ValueError("Duplicate backlink")
                    registry[key] = (admin_identity, _locked(admin), _scalar(admin / "HEAD"))
                except (OSError, ValueError, UnicodeError, GitError):
                    complete = False
        return registry, complete

    def _entry(self, item, common, registry, *, modern):
        entry = dict(path=item.path, branch=item.branch, oid=item.oid, main=item.main,
                     detached=item.detached, locked=None, prunable=item.prunable, location=None)
        if item.bare:
            return WorktreeEntry(**entry, reason=tr('Основной bare-репозиторий не открывается.')), True
        record = registry.get(_path_key(item.path)) if not item.main else None
        if not item.main and record is None:
            return WorktreeEntry(**entry, reason=tr(_UNVERIFIED)), False
        admin, locked, head = record if record else (common, False, None)
        entry["locked"] = locked
        if modern and not item.main and item.locked != locked:
            return WorktreeEntry(**entry, reason=tr(_UNVERIFIED)), False
        try:
            # Even unavailable linked trees must have stable admin HEAD evidence.
            if head is None:
                head = _scalar(admin.path / "HEAD")
            expected_head = "ref: " + item.branch if item.branch else item.oid
            if head != expected_head:
                raise ValueError("Unexpected HEAD metadata")
            work = _chain(item.path)
            gitfile = work.path / ".git"
            info = gitfile.lstat()
            if stat.S_ISDIR(info.st_mode):
                pointed = _chain(gitfile)
                if not item.main:
                    raise ValueError("Linked worktree has an ordinary .git")
            else:
                value = _scalar(gitfile)
                if not value.startswith("gitdir: "):
                    raise ValueError("Invalid gitfile")
                pointed = _chain(_link_path(work.path, value[8:]))
            if pointed != admin or _chain(common.path) != common:
                raise ValueError("Unexpected gitfile identity")
            if record and _path_key(_link_path(admin.path, _scalar(admin.path / "gitdir"))) != _path_key(gitfile):
                raise ValueError("Administrative backlink changed")
            if item.prunable:
                return WorktreeEntry(**entry, reason=tr('Git отметил дерево как недоступное для безопасной записи.')), True
            entry["location"] = RepositoryLocation(worktree=work, git_dir=admin, common_dir=common)
            return WorktreeEntry(**entry), True
        except FileNotFoundError:
            return WorktreeEntry(**entry, reason=tr('Недоступно: папка или Git-метаданные отсутствуют.')), bool(record)
        except (OSError, ValueError, UnicodeError, GitError):
            return WorktreeEntry(**entry, reason=tr(_UNVERIFIED)), False

    def list(self, *, timeout=30):
        deadline = monotonic() + min(timeout, 30)
        local_environment()
        location = read_location(self.runner, self.path)
        _chain(location.worktree.path)
        _chain(location.common_dir.path)
        result = self._raw(["worktree", "list", "--porcelain", "-z"], deadline, check=False)
        modern = result.returncode == 0
        if not modern:
            if result.returncode != 129 or "unknown switch" not in result.stderr.lower():
                refuse(tr('Git не вернул проверяемый список рабочих деревьев.'))
            result = self._raw(["worktree", "list", "--porcelain"], deadline)
        items, complete = parse_worktree_porcelain(result.stdout, modern=modern)
        registry, registry_ok = self._registry(location.common_dir, deadline)
        complete &= registry_ok
        all_rows, seen = [], set()
        for item in items:
            self.remaining(deadline)
            row, verified = self._entry(item, location.common_dir, registry, modern=modern)
            all_rows.append(row)
            complete &= verified
            if not item.main:
                seen.add(_path_key(item.path))
        if seen != set(registry) or not any(row.location == location for row in all_rows):
            complete = False
        actual = [row.location.tab_key for row in all_rows if row.location]
        if len(set(actual)) != len(actual):
            complete = False
        refs, digest = self._refs(deadline)
        # Native listing and ref enumeration are separate reads. An attached
        # row with a different actual ref tip does not prove a writable state.
        for row in all_rows:
            if row.branch and (refs.get(row.branch) != (row.oid, "") if row.oid
                               else row.branch in refs):
                complete = False
        occupied = {row.branch for row in all_rows if row.branch}
        branches = []
        for ref, (oid, sym) in refs.items():
            if not ref.startswith("refs/heads/") or ref in occupied or sym:
                continue
            short = ref[11:]
            if not short or short.startswith("-") or OID.fullmatch(short):
                continue
            if any(other in refs for other in (short, "refs/" + short, "refs/tags/" + short,
                                                "refs/remotes/" + short,
                                                "refs/remotes/" + short + "/HEAD")):
                continue
            branches.append(WorktreeBranch(name=short, oid=oid))
        if len(branches) > MAX_ROWS:
            complete = False
            branches = branches[:MAX_ROWS]
        return WorktreeSnapshot(source=location, entries=tuple(all_rows), branches=tuple(branches),
                                refs_digest=digest, complete=bool(complete),
                                warning=None if complete else (
                                    tr('Достигнут предел 1 000 записей. Список неполный, запись недоступна.')
                                    if len(items) >= MAX_ROWS or len(branches) >= MAX_ROWS else tr(_INCOMPLETE)))

    def _fresh(self, expected, deadline):
        if not expected.complete:
            refuse(tr(_INCOMPLETE))
        live = self.list(timeout=self.remaining(deadline))
        if live != expected:
            refuse(tr(_STALE))
        return live

    def _safe_parent(self, target, snapshot):
        validate_path(target.name.encode("utf-8"))
        parent = _chain(target.parent)
        try:
            target.lstat()
        except FileNotFoundError:
            pass
        else:
            refuse(tr('Целевой каталог уже существует, даже если он пуст.'))
        roots = [snapshot.source.common_dir.path, snapshot.source.git_dir.path]
        roots += [row.path for row in snapshot.entries]
        roots += [row.location.git_dir.path for row in snapshot.entries if row.location]
        for root in roots:
            if target == root or target.is_relative_to(root) or root.is_relative_to(target):
                refuse(tr('Цель находится внутри существующего рабочего дерева или Git-метаданных.'))
        def exists(path):
            try:
                path.lstat()
            except FileNotFoundError:
                return False
            return True

        for ancestor in (target.parent, *target.parent.parents):
            if exists(ancestor / ".git") or ancestor.name.casefold() == ".git":
                refuse(tr('Цель находится внутри существующего репозитория.'))
            # A bare object store has no .git child. An access error never
            # counts as evidence of absence.
            if all(exists(ancestor / name) for name in ("HEAD", "objects", "refs")):
                refuse(tr('Цель находится внутри Git-метаданных.'))
        return parent

    def _external_attributes(self, proof):
        """Prove default attribute sources, not just core.attributesFile.

        A new checkout may not have the source tree's overriding attributes;
        checking only the source index could silently permit a global smudge.
        Native modern Git identifies its own default sources. Git 2.23 lacks
        these vars; verify its Windows runtime prefix and both etc layouts.
        The standard Git-for-Windows diff mappings are non-executing here.
        """
        paths = []
        fallback = set()
        for name in ("GIT_ATTR_SYSTEM", "GIT_ATTR_GLOBAL"):
            result = proof.raw(["var", name], limit=65536, check=False)
            if result.returncode == 0:
                raw = result.stdout
                if not raw.endswith(b"\n") or b"\n" in raw[:-1]:
                    refuse(tr('Не удалось проверить стандартные Git-атрибуты.'))
                paths.append(_path(raw[:-1].decode("utf-8", "strict")))
            elif result.returncode == 129:
                fallback.add(name)
            else:
                refuse(tr('Не удалось проверить стандартные Git-атрибуты.'))
        if "GIT_ATTR_SYSTEM" in fallback:
            raw = proof.raw(["--exec-path"], limit=65536).stdout
            if not raw.endswith(b"\n") or b"\n" in raw[:-1]:
                refuse(tr('Не удалось проверить путь установленного Git.'))
            exec_path = _path(raw[:-1].decode("utf-8", "strict"))
            if os.name == "nt":
                if exec_path.name != "git-core" or exec_path.parent.name != "libexec":
                    refuse(tr('Неизвестный путь системных Git-атрибутов.'))
                prefix = exec_path.parents[1]
                if prefix.name not in ("mingw64", "mingw32", "ucrt64"):
                    refuse(tr('Неизвестный layout системных Git-атрибутов.'))
                paths += [prefix / "etc/gitattributes", prefix.parent / "etc/gitattributes"]
            else:
                paths += [Path("/etc/gitattributes"), exec_path.parent.parent / "etc/gitattributes"]
        if "GIT_ATTR_GLOBAL" in fallback:
            home = Path(os.environ.get("HOME") or Path.home())
            xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
            paths += [home / ".config/git/attributes", xdg / "git/attributes"]
        evidence = []
        safe = re.compile(rb"(?:[-!]?(?:text|ident|binary|crlf|diff)|text=auto|eol=(?:lf|crlf)|diff=[a-zA-Z0-9_.-]+)\Z")
        for path in dict.fromkeys(paths):
            try:
                _chain(path.parent)
                data, stamp = _read_file(path, 65536)
            except FileNotFoundError:
                evidence.append((_path_key(path), None))
                continue
            for line in data.splitlines():
                line = line.strip()
                if not line or line.startswith(b"#"):
                    continue
                fields = line.split()
                if (len(fields) < 2 or fields[0].startswith((b'"', b"[attr]")) or
                        not all(safe.fullmatch(field) for field in fields[1:])):
                    refuse(tr('Не удалось доказать безопасность стандартных Git-атрибутов для checkout.'))
            evidence.append((_path_key(path), stamp, hashlib.sha256(data).hexdigest()))
        return hashlib.sha256(repr(evidence).encode("utf-8")).hexdigest()

    def _safety(self, path, deadline):
        try:
            proof = ReplaySafety(self.runner, path, timeout=self.remaining(deadline))
            if proof.markers():
                refuse(tr('В рабочем дереве выполняется незавершённая Git-операция.'))
            # Also check the exact actual objects location used by the Git child.
            actual = proof.raw(["rev-parse", "--git-path", "objects"], limit=65536).stdout
            if not actual.endswith(b"\n") or b"\n" in actual[:-1] or b"\0" in actual:
                refuse(tr('Не удалось проверить локальное хранилище объектов.'))
            obj = _link_path(path, actual[:-1].decode("utf-8", "strict"))
            if _chain(obj) != _chain(proof.location.common_dir.path / "objects"):
                refuse(tr('Используется неподтверждённое хранилище объектов.'))
            proof.worktree_attributes = self._external_attributes(proof)
            return proof
        except (OSError, ValueError, GitError) as error:
            if isinstance(error, WorktreeRefusal):
                raise
            raise WorktreeRefusal(tr('Не удалось доказать безопасные hooks, фильтры, объекты или пути Git.')) from error

    def prepare_add(self, expected, *, target, branch=None, oid=None, timeout=30):
        deadline = monotonic() + timeout
        live = self._fresh(expected, deadline)
        try:
            target = _path(target)
            parent = self._safe_parent(target, live)
        except (ValueError, OSError, UnicodeError, GitError) as error:
            if isinstance(error, WorktreeRefusal):
                raise
            raise WorktreeRefusal(tr('Укажите новый абсолютный путь под проверенным существующим каталогом.')) from error
        proof = self._safety(self.path, deadline)
        if proof.location != live.source:
            refuse(tr(_STALE))
        if branch is not None:
            candidate = next((b for b in live.branches if b.name == branch), None)
            if candidate is None or oid not in (None, candidate.oid):
                refuse(tr('Ветка занята, изменилась или её имя неоднозначно.'))
            oid = candidate.oid
            full = "refs/heads/" + branch
            proof.verify_branch_storage(full)
            result = proof.raw(["check-ref-format", full], check=False, limit=1024)
            if result.returncode != 0:
                refuse(tr('Недопустимое имя локальной ветки.'))
            if proof.raw(["rev-parse", "--verify", branch + "^{commit}"], limit=128).stdout.strip() != oid.encode():
                refuse(tr('Не удалось подтвердить точную локальную ветку.'))
        if not isinstance(oid, str) or not OID.fullmatch(oid) or len(oid) != 40:
            refuse(tr('Укажите полный SHA-1 имеющегося локального коммита.'))
        if proof.raw(["cat-file", "-t", oid], check=False, limit=128).stdout != b"commit\n":
            refuse(tr('Выбранный объект отсутствует или не является коммитом.'))
        # Verify the exact tree contents and all local objects BEFORE checkout.
        try:
            proof.checkout_paths((oid,), verify_blobs=True)
            proof.verify_again()
        except (OSError, ValueError, GitError) as error:
            raise WorktreeRefusal(tr('Не доказана безопасность checkout: пути, подмодули, ссылки, фильтры или объекты.')) from error
        if (self._safe_parent(target, live) != parent or
                self._external_attributes(proof) != proof.worktree_attributes):
            refuse(tr(_STALE))
        self._fresh(live, deadline)
        if self._safe_parent(target, live) != parent:
            refuse(tr(_STALE))
        return WorktreeAddPlan(snapshot=live, target=target, parent=parent, branch=branch,
                               oid=oid, config_digest=proof.config + proof.worktree_attributes)

    @staticmethod
    def _sensitive(path):
        lower = path.name.casefold()
        return (any(part.casefold() in {".ssh", ".aws", ".gnupg", ".kube", "secrets", "credentials"}
                    for part in path.parts)
                or lower.startswith((".env", "id_rsa", "id_ed25519"))
                or lower.endswith((".pem", ".key", ".pfx", ".p12"))
                or any(word in lower for word in ("credential", "password", "secret", "token")))

    def _admin_proof(self, path, deadline):
        """A removal also deletes private Git metadata; do not remove unknown data."""
        initial = _chain(path)
        # Native linked trees have these private scalar/index/log records.
        # Any additional file/ref (including worktree-private refs) needs a
        # separate recovery contract and must not disappear during removal.
        permitted_files = {"HEAD", "ORIG_HEAD", "COMMIT_EDITMSG", "gitdir", "commondir", "index", "logs/HEAD"}
        permitted_dirs = {"logs", "refs", "refs/heads", "refs/tags", "refs/bisect", "logs/refs"}
        stamps = []
        stack = [path]
        while stack:
            folder = stack.pop()
            _check_path(folder, directory=True)
            with os.scandir(folder) as children:
                for child in children:
                    self.remaining(deadline)
                    if len(stamps) >= 64:
                        refuse(tr('Не удалось полностью подтвердить административные данные дерева.'))
                    file = Path(child.path)
                    relative = file.relative_to(path).as_posix()
                    info = file.lstat()
                    if stat.S_ISDIR(info.st_mode):
                        if relative not in permitted_dirs:
                            refuse(tr('В Git-метаданных рабочего дерева есть посторонние папки или ссылки.'))
                        info = _check_path(file, directory=True)
                        stack.append(file)
                    else:
                        if relative not in permitted_files:
                            refuse(tr('В Git-метаданных рабочего дерева есть дополнительные данные или ссылки.'))
                        info = _check_path(file)
                    stamps.append((relative, _stamp(info)))
        if _chain(path) != initial:
            refuse(tr(_STALE))
        return hashlib.sha256(repr(sorted(stamps)).encode("utf-8")).hexdigest()

    def _clean_proof(self, proof, oid, deadline, *, next_oid=None,
                     verified_tracked=None, dirty_reason=None):
        """One strict tree/index/bytes proof, optionally including a target tree.

        The combined path proof covers every current and target path before
        status; no cached tree/index data from an earlier phase is accepted.
        """
        try:
            trees = (oid,) if next_oid is None else (oid, next_oid)
            evidence = {}
            checkout_paths = proof.checkout_paths(trees, verify_blobs=True,
                                                  tree_evidence=evidence)
            head = evidence[oid]
            paths = set(head)
            tracked = {}
            index_rows = proof.raw(["ls-files", "-v", "--stage", "-z"]).stdout
            if index_rows and not index_rows.endswith(b"\0"):
                refuse(tr('Индекс получен не полностью.'))
            for row in index_rows.split(b"\0")[:-1]:
                metadata, sep, path = row.partition(b"\t")
                fields = metadata.split()
                if not sep or len(fields) != 4 or fields[0] != b"H" or fields[3] != b"0":
                    refuse(tr('Индекс скрывает изменения или содержит конфликт/неподдерживаемые записи.'))
                mode, obj = fields[1:3]
                name = validate_path(path)
                if name in tracked or mode not in (b"100644", b"100755") or not OID.fullmatch(obj.decode("ascii")):
                    refuse(tr('Не удалось подтвердить обычные отслеживаемые файлы.'))
                tracked[name] = (mode, obj)
            if tracked != head or set(tracked) != paths:
                refuse(dirty_reason or tr('Индекс отличается от HEAD.'))
            proof.protect_paths(checkout_paths, tracked=set(tracked))
            status = proof.raw(["status", "--porcelain=v1", "-z", "--untracked-files=all",
                                "--ignored", "--ignore-submodules=none"]).stdout
            if status:
                refuse(dirty_reason or tr('Рабочее дерево содержит изменения, неотслеживаемые или игнорируемые файлы.'))
            root = proof.location.worktree.path
            allowed_dirs = {str(Path(name).parent.as_posix()) for name in paths}
            for folder in tuple(allowed_dirs):
                allowed_dirs.update(p.as_posix() for p in Path(folder).parents)
            allowed_dirs.discard(".")
            found, stamps, count, total = set(), [], 0, 0
            stack = [root]
            while stack:
                folder = stack.pop()
                _check_path(folder, directory=True)
                with os.scandir(folder) as children:
                    for raw_child in children:
                        child = Path(raw_child.path)
                        self.remaining(deadline)
                        count += 1
                        if count > MAX_FILES * 2:
                            refuse(tr('Превышен предел проверки содержимого рабочего дерева.'))
                        if folder == root and child.name == ".git":
                            continue  # independently verified administrative link
                        relative = child.relative_to(root).as_posix()
                        validate_path(relative.encode("utf-8"))
                        info = child.lstat()
                        if stat.S_ISDIR(info.st_mode):
                            _check_path(child, directory=True)
                            if relative not in allowed_dirs:
                                refuse(tr('В рабочем дереве есть посторонняя или пустая папка.'))
                            stack.append(child)
                            continue
                        if relative not in tracked or self._sensitive(Path(relative)):
                            refuse(tr('В рабочем дереве есть посторонний или недоступный для безопасной проверки файл.'))
                        total += info.st_size
                        if total > MAX_FILE_BYTES or len(found) >= MAX_FILES:
                            refuse(tr('Превышен предел точной проверки файлов (64 МиБ / 10 000).'))
                        data, stamp = _read_file(child, MAX_FILE_BYTES)
                        obj = tracked[relative][1]
                        digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest().encode()
                        if digest != obj:
                            # Only built-in checkout transformations can remain after
                            # protect_paths/checkout_paths denied external attributes.
                            expected = proof.raw(["cat-file", "--filters", "--path=" + relative,
                                                  obj.decode("ascii")], limit=len(data) + 1).stdout
                            if data != expected:
                                refuse(tr('Байты отслеживаемого файла отличаются от ожидаемого checkout.'))
                        found.add(relative)
                        stamps.append((relative, stamp, hashlib.sha256(data).hexdigest()))
            if found != set(tracked):
                refuse(tr('Найдены отсутствующие отслеживаемые файлы.'))
            proof.verify_again()
            if proof.markers():
                refuse(tr('В рабочем дереве появилась Git-операция.'))
            if verified_tracked is not None:
                verified_tracked.update(tracked)
            return hashlib.sha256(repr(sorted(stamps)).encode("utf-8")).hexdigest()
        except (OSError, ValueError, UnicodeError, GitError) as error:
            if isinstance(error, WorktreeRefusal):
                raise
            if next_oid is not None and isinstance(error, GitLocalReadUnavailable):
                # The combined Submodule proof retains its specific safe
                # refusal classification (nested gitlink, filter, etc.).
                raise
            raise WorktreeRefusal(tr('Не удалось полностью доказать чистоту и безопасность файлов рабочего дерева.')) from error

    def prepare_remove(self, expected, *, entry, timeout=30):
        deadline = monotonic() + timeout
        live = self._fresh(expected, deadline)
        if entry not in live.entries or not entry.removable or entry.location == live.source:
            refuse(tr('Удалить можно только доступное, закрытое, чистое и незаблокированное связанное дерево.'))
        source = self._safety(self.path, deadline)
        child = self._safety(entry.path, deadline)
        if source.location != live.source or child.location != entry.location or child.head() != entry.oid:
            refuse(tr(_STALE))
        refs, digest = self._refs(deadline)
        if digest != live.refs_digest:
            refuse(tr(_STALE))
        if entry.detached:
            contained = child.raw(["for-each-ref", "--contains", entry.oid, "--format=%(refname)",
                                   "refs/heads", "refs/tags"], limit=MAX_BYTES).stdout
            if contained and not contained.endswith(b"\n"):
                refuse(tr('Не удалось доказать сохранность detached-коммита.'))
            names = tuple(row.decode("utf-8", "strict") for row in contained.splitlines())
            if not any(name.startswith(("refs/heads/", "refs/tags/")) and
                       name in refs and not refs[name][1] for name in names):
                refuse(tr('Detached-коммит не сохранён в локальной ветке или теге. Удаление недоступно.'))
        elif entry.branch not in refs or refs[entry.branch] != (entry.oid, ""):
            refuse(tr(_STALE))
        raw_digest = self._clean_proof(child, entry.oid, deadline)
        try:
            admin_digest = self._admin_proof(entry.location.git_dir.path, deadline)
        except (OSError, ValueError) as error:
            if isinstance(error, WorktreeRefusal):
                raise
            raise WorktreeRefusal(tr('Не удалось подтвердить административные данные дерева.')) from error
        if _locked(entry.location.git_dir.path):
            refuse(tr('Рабочее дерево заблокировано.'))
        source.verify_again()
        if (self._external_attributes(source) != source.worktree_attributes or
                self._external_attributes(child) != child.worktree_attributes):
            refuse(tr(_STALE))
        self._fresh(live, deadline)
        if self._admin_proof(entry.location.git_dir.path, deadline) != admin_digest:
            refuse(tr(_STALE))
        return WorktreeRemovePlan(snapshot=live, entry=entry, proof=hashlib.sha256(
            (source.config + child.config + source.worktree_attributes + child.worktree_attributes
             + raw_digest + admin_digest).encode("ascii")).hexdigest())

    def apply(self, plan, *, timeout=120, pre_write_check=None):
        deadline = monotonic() + timeout
        if isinstance(plan, WorktreeAddPlan):
            fresh = self.prepare_add(plan.snapshot, target=plan.target, branch=plan.branch,
                                     oid=plan.oid, timeout=min(30, self.remaining(deadline)))
            if fresh != plan:
                refuse(tr(_STALE))
            target = plan.target
            args = ["worktree", "add"]
            if plan.branch is None:
                args.append("--detach")
            args += ["--", str(target), plan.branch or plan.oid]
        elif isinstance(plan, WorktreeRemovePlan):
            fresh = self.prepare_remove(plan.snapshot, entry=plan.entry,
                                        timeout=min(30, self.remaining(deadline)))
            if fresh != plan:
                refuse(tr(_STALE))
            target = plan.entry.path
            args = ["worktree", "remove", "--", str(target)]
        else:
            refuse(tr('Не подтверждён запрос на изменение рабочих деревьев.'))
        # The last admission belongs to the originating UI intent. No retry.
        if pre_write_check is not None:
            pre_write_check()
        self._raw(args, deadline, read_only=False)
        after = self.list(timeout=min(30, self.remaining(deadline)))
        old = plan.snapshot
        before_others = tuple(row for row in old.entries if row.path != target)
        after_others = tuple(row for row in after.entries if row.path != target)
        if (not after.complete or after.source != old.source or after.refs_digest != old.refs_digest
                or before_others != after_others):
            refuse(tr('Git завершил команду, но не удалось подтвердить неизменность остальных деревьев и ссылок.'))
        result = next((row for row in after.entries if row.path == target), None)
        if isinstance(plan, WorktreeAddPlan):
            if (result is None or result.location is None or result.location.common_dir != old.source.common_dir
                    or result.oid != plan.oid or result.branch != ("refs/heads/" + plan.branch if plan.branch else None)):
                refuse(tr('Git завершил добавление, но точная привязка новой рабочей копии не подтверждена.'))
        else:
            try:
                target.lstat()
            except FileNotFoundError:
                if result is None:
                    return after
            refuse(tr('Git завершил удаление, но обнаружены остатки. Автоматического удаления не будет.'))
        return after
