"""Сценарии открытия и создания репозитория.

Сервис проверяет выбранный путь, определяет корень репозитория и собирает модель
``Repository``; для FR-REPO-08 создаёт обычный non-bare репозиторий без initial
commit и открывает его тем же сценарием. Ожидаемые отказы оформляются типами из
``application.errors``.
Остальные ошибки Git (Git не найден, timeout, неопознанный сбой команды) не скрываются
и пробрасываются как ``GitError``: Application намеренно импортирует только модуль
``git_errors`` слоя Infrastructure, потому что типы ошибок — часть контракта доступа к Git.
"""
from git_visualizer.localization import tr

import ipaddress
import stat
from time import monotonic
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from unicodedata import category
from urllib.parse import parse_qsl, unquote, urlsplit

from git_visualizer.application.errors import (
    INIT_CONFIRMATION_DIRECTORY_MISSING,
    INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY,
    BareRepositoryNotSupportedError,
    CloneValidationError,
    InitAlreadyRepositoryError,
    InitConfirmationRequiredError,
    InitFailedError,
    InitPathInvalidError,
    InitPermissionDeniedError,
    NotAGitRepositoryError,
    PathDoesNotExistError,
    PathIsNotDirectoryError,
    RepositoryCloneError,
    RepositoryOpenError,
    RepositoryLocationChangedError,
    UnsafeRepositoryError,
)
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.domain.models import Remote, Repository
from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.domain.models.git_config import validate_plan
from git_visualizer.domain.models.repository_location import DirectoryIdentity, OpenedRepository, RepositoryLocation
from git_visualizer.domain.models.clone import CloneOptions, CloneTarget, CloneCheckout, CloneRefusal, validate_options
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitError,
    GitErrorKind,
    GitNotFoundError,
    GitTimeoutError,
)

DEFAULT_CLONE_TIMEOUT_SECONDS = 600.0
_MAX_CLONE_SOURCE_LENGTH = 2048
_SCP_SOURCE = re.compile(r"(?P<user>[^\s@/:\\]+)@(?P<host>\[[^\s\[\]]+\]|[^\s@/:\\]+):(?P<path>.+)")
_URL_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_BAD_URL_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_HOST_NAME = re.compile(r"[\w.][\w.-]*")
_CREDENTIAL_PARAMETER = re.compile(
    r"(?:^|[_-])(?:token|secret|password|passwd|authorization|signature|api[_-]?key|credential|username)(?:$|[_-])",
    re.IGNORECASE,
)


@dataclass(frozen=True, kw_only=True)
class InitTarget:
    """Проверенный целевой путь Init Repository (FR-REPO-08, ТЗ 25.2).

    ``path`` — абсолютный нормализованный путь назначения; ``probe_path`` — сам
    целевой каталог, если он существует, иначе ближайший существующий родитель
    (только оттуда разрешено запускать ``git -C``). ``confirmation_reason``
    задан, когда до запуска Git нужно явное подтверждение пользователя.
    """

    path: Path
    probe_path: Path
    exists: bool
    is_empty: bool
    confirmation_reason: str | None


class RepositoryService:
    def __init__(self, git_repository_factory: GitRepositoryFactory) -> None:
        self._git_repository_factory = git_repository_factory

    def open_repository(self, path: str | os.PathLike[str]) -> Repository:
        """Открывает репозиторий по пути к его корню или к любой вложенной папке.

        :returns: модель с путём к корню репозитория, текущей веткой (``None`` при
            detached HEAD) и hash HEAD (``None``, если коммитов ещё нет).
        :raises RepositoryOpenError: путь не подходит (подтипы описаны в ``application.errors``).
        :raises GitError: Git не найден, timeout или неожиданный сбой команды.
        """
        selected = self._check_path(path)
        git = self._git_repository_factory(selected)

        try:
            inside_work_tree = git.is_inside_work_tree()
        except GitCommandError as error:
            translated = _translate_command_error(error, selected)
            if translated is None:
                raise
            raise translated from error

        if not inside_work_tree:
            # Git сообщил «не рабочая директория»: это bare-репозиторий либо каталог .git.
            if git.is_bare_repository():
                raise BareRepositoryNotSupportedError(
                    "Bare repositories are not supported", path=selected
                )
            raise NotAGitRepositoryError(
                "Path is inside a .git directory, not inside a working tree", path=selected
            )

        root = git.get_toplevel()
        root_git = self._git_repository_factory(root)
        return Repository(
            path=root,
            name=root.name or str(root),  # у корня диска имени нет
            current_branch=root_git.get_current_branch(),
            head_commit=root_git.get_head_commit(),
        )

    def list_lfs(self, location, live):
        self.verify_directories(location)
        result = self._git_repository_factory(location.worktree.path).lfs(location).overview(live)
        self.verify_directories(location)
        return result

    def detail_lfs(self, location, entry, live):
        self.verify_directories(location)
        result = self._git_repository_factory(location.worktree.path).lfs(location).detail(entry, live)
        self.verify_directories(location)
        return result

    def restore_lfs(self, location, detail, live, claim):
        self.verify_directories(location)
        def late():
            self.verify_directories(location)
            claim()
        result = self._git_repository_factory(location.worktree.path).lfs(location).restore(detail, live, late)
        self.verify_directories(location)
        # LFS is an external filter. Never invoke a status/refresh that could
        # run it; this result itself is proven by native local evidence.
        return result

    def read_root_ignore(self, location):
        self.verify_directories(location)
        result = self._git_repository_factory(location.worktree.path).root_ignore(location).snapshot()
        self.verify_directories(location)
        return result

    def check_root_ignore(self, location, path):
        self.verify_directories(location)
        result = self._git_repository_factory(location.worktree.path).root_ignore(location).check(path)
        self.verify_directories(location)
        return result

    def save_root_ignore(self, location, document, text, claim):
        from git_visualizer.application.services.operation_service import GitOperationSnapshot
        self.verify_directories(location)
        repo = self._git_repository_factory(location.worktree.path)
        def late():
            self.verify_location(location)
            claim()
        saved = repo.root_ignore(location).save(document, text, late)
        try:
            self.verify_directories(location)
            view = repo.local_refresh_view()
            changes = view.get_status()
            view.finish_local_refresh()
            self.verify_directories(location)
            if repo.has_operation_markers() or any(c.is_conflicted for c in changes):
                return saved, None
            return saved, GitOperationSnapshot(changes=changes, state=None)
        except (OSError, ValueError, RuntimeError, GitError):
            # A write has succeeded; never retry it or fall back to ordinary status.
            return saved, None

    def list_worktrees(self, location: RepositoryLocation):
        """Read the repository-owned registry, never a UI-provided Git directory."""
        self.verify_location(location)
        result = self._git_repository_factory(location.worktree.path).list_worktrees(timeout=30)
        if result.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return result

    def prepare_worktree_add(self, location, snapshot, *, target, branch, oid):
        self.verify_location(location)
        if snapshot.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return self._git_repository_factory(location.worktree.path).prepare_worktree_add(
            snapshot, target=target, branch=branch, oid=oid, timeout=30)

    def prepare_worktree_remove(self, location, snapshot, *, entry):
        self.verify_location(location)
        if snapshot.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return self._git_repository_factory(location.worktree.path).prepare_worktree_remove(
            snapshot, entry=entry, timeout=30)

    def apply_worktree(self, location, plan, *, pre_write_check):
        self.verify_location(location)
        if plan.snapshot.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return self._git_repository_factory(location.worktree.path).apply_worktree(
            plan, timeout=120, pre_write_check=pre_write_check)

    def list_gitlinks(self, location: RepositoryLocation):
        self.verify_location(location)
        result = self._git_repository_factory(location.worktree.path).list_gitlinks(timeout=30)
        if result.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return result

    def inspect_submodule(self, location, snapshot, *, entry):
        self.verify_location(location)
        if snapshot.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return self._git_repository_factory(location.worktree.path).inspect_submodule(snapshot, entry=entry, timeout=30)

    def verify_submodule_open(self, location, snapshot, *, entry, expected_child):
        self.verify_location(location)
        if snapshot.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        child = self._git_repository_factory(location.worktree.path).verify_submodule_open(
            snapshot, entry=entry, timeout=30)
        if child != expected_child:
            raise RepositoryLocationChangedError("Submodule location changed", path=location.worktree.path)
        return child

    def checkout_pinned_submodule(self, location, plan, *, pre_write_check):
        self.verify_location(location)
        if plan.snapshot.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return self._git_repository_factory(location.worktree.path).checkout_pinned_submodule(
            plan, timeout=120, pre_write_check=pre_write_check)

    def read_allowed_config(self, location: RepositoryLocation):
        self.verify_location(location)
        result = self._git_repository_factory(location.worktree.path).read_allowed_config(
            expected_location=location, timeout=30)
        if result.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        return result

    def apply_local_config(self, location, plan, *, pre_write_check):
        validate_plan(plan)
        if plan.snapshot.source != location:
            raise RepositoryLocationChangedError("Repository location changed", path=location.worktree.path)
        self.verify_location(location)
        return self._git_repository_factory(location.worktree.path).apply_local_config(
            plan, timeout=30, pre_write_check=pre_write_check)

    def open_context(self, path: str | os.PathLike[str]) -> OpenedRepository:
        return self.context_for(self.open_repository(path))

    def context_for(self, repository: Repository) -> OpenedRepository:
        location = self._git_repository_factory(repository.path).get_repository_location()
        if repository.path.resolve(strict=True) != location.worktree.path:
            raise RepositoryLocationChangedError("Repository root changed", path=repository.path)
        root = location.worktree.path
        return OpenedRepository(
            repository=replace(repository, path=root, name=root.name or str(root)),
            location=location,
        )

    def verify_location(self, expected: RepositoryLocation) -> None:
        """Re-read physical Git metadata identity immediately before a command that writes."""
        path = expected.worktree.path
        try:
            live = self._git_repository_factory(path).get_repository_location()
        except (OSError, GitError, RuntimeError, ValueError) as error:
            raise RepositoryLocationChangedError("Repository identity is unavailable", path=path) from error
        if live != expected:
            raise RepositoryLocationChangedError("Repository location changed", path=path)

    def verify_directories(self, expected: RepositoryLocation) -> None:
        """Cheap read guard; write operations always repeat the full Git probe."""
        for item in (expected.worktree, expected.git_dir, expected.common_dir):
            try:
                current = item.path.stat()
            except OSError as error:
                raise RepositoryLocationChangedError("Repository directory disappeared", path=expected.worktree.path) from error
            if (current.st_dev, current.st_ino) != item.key:
                raise RepositoryLocationChangedError("Repository directory changed", path=expected.worktree.path)
        # Linked/separate worktrees have a small .git pointer; the common-dir
        # pointer can also be retargeted while all former directories still exist.
        try:
            def pointer(path: Path, prefix: bytes = b"") -> Path:
                with path.open("rb") as stream:
                    raw = stream.read(65537)
                if len(raw) > 65536 or not raw.startswith(prefix):
                    raise ValueError("Invalid repository pointer")
                value = raw[len(prefix):].removesuffix(b"\n").removesuffix(b"\r")
                if not value or b"\x00" in value or b"\n" in value or b"\r" in value:
                    raise ValueError("Invalid repository pointer")
                return (path.parent / Path(value.decode("utf-8", errors="strict"))).resolve(strict=True)

            entry = expected.worktree.path / ".git"
            git_dir = entry.resolve(strict=True) if entry.is_dir() else pointer(entry, b"gitdir: ")
            common_pointer = git_dir / "commondir"
            common = pointer(common_pointer) if common_pointer.exists() else git_dir
            if git_dir != expected.git_dir.path or common != expected.common_dir.path:
                raise ValueError("Repository metadata pointer changed")
        except (OSError, RuntimeError, ValueError, UnicodeError) as error:
            raise RepositoryLocationChangedError("Repository metadata changed", path=expected.worktree.path) from error

    def favorite_unavailable_reason(self, entry: FavoriteRepository) -> str | None:
        if not entry.openable_path or entry.location is None:
            return tr('Идентичность сохранённой рабочей копии не подтверждена.')
        try:
            if not entry.location.worktree.path.is_dir():
                return tr('Сохранённая папка недоступна.')
            self.verify_directories(entry.location)
        except (RepositoryLocationChangedError, OSError, RuntimeError, ValueError):
            return tr('Рабочая копия или её Git-каталог изменились.')
        return None

    def init_repository(
        self, path: str | os.PathLike[str], *, confirmed: bool = False
    ) -> Repository:
        """Создаёт обычный non-bare репозиторий и открывает его штатным сценарием.

        До запуска Git проверяются путь, ближайший существующий родитель и
        отсутствие вложенности в чужой рабочий каталог; для непустого или ещё
        не существующего каталога требуется явное подтверждение пользователя
        (``confirmed=True``). ``git init --quiet <absolute_path>`` не создаёт
        initial commit, не удаляет и не перезаписывает файлы. ``--initial-branch``
        не передаётся: имя начальной ветки определяет конфигурация Git.

        :returns: открытый только что созданный репозиторий (HEAD остаётся unborn).
        :raises InitConfirmationRequiredError: нужно подтверждение пользователя;
            Git ещё не запускался и файловая система не изменена.
        :raises InitPathInvalidError: путь пуст, является файлом или недоступен.
        :raises InitAlreadyRepositoryError: цель внутри/поверх существующего
            репозитория (включая bare и каталог ``.git``).
        :raises InitPermissionDeniedError: Git не смог создать каталог из-за прав.
        :raises InitFailedError: иной отказ Git (в том числе после частичного
            создания ``.git``); ``.git`` автоматически не удаляется.
        :raises GitError: Git не найден, timeout или неизвестный сбой проверки.
        """
        target = self._inspect_init_target(path)
        if target.confirmation_reason is not None and not confirmed:
            raise InitConfirmationRequiredError(
                path=target.path, reason=target.confirmation_reason
            )

        # GitRepository привязан к существующему каталогу: для ещё не созданной
        # цели init запускается из ближайшего существующего предка. Целевой путь
        # передаётся отдельным абсолютным аргументом, поэтому cwd на него не влияет.
        git = self._git_repository_factory(target.probe_path)
        try:
            git.init_repository(target.path)
        except GitCommandError as error:
            if error.kind is GitErrorKind.PERMISSION_DENIED:
                raise InitPermissionDeniedError(
                    "Permission denied while initializing the repository",
                    path=target.path,
                    details=error.technical_details(),
                ) from error
            raise InitFailedError(
                "Git failed to initialize the repository",
                path=target.path,
                partial=_has_git_directory(target.path),
                details=error.technical_details(),
            ) from error

        try:
            # После успеха используется существующий сценарий открытия: он же
            # проверяет, что появился рабочий каталог и HEAD остался unborn.
            return self.open_repository(target.path)
        except RepositoryOpenError as error:
            # Git уже создал .git; это частичный успех, а не повод удалять данные.
            raise InitFailedError(
                "The repository was created but could not be opened",
                path=target.path,
                partial=True,
                details=error.technical_details(),
            ) from error

    def prepare_clone_target(self, destination: str | os.PathLike[str]) -> CloneTarget:
        target = _clone_target(destination)
        try:
            raw = Path(os.fspath(destination)).expanduser()
            if raw.drive.startswith("\\\\") or ".." in raw.parts or os.path.normcase(str(raw.parent)) != os.path.normcase(str(target.parent)):
                raise ValueError("Unverified parent")
            for part in (*reversed(raw.parent.parents), raw.parent):
                info = part.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                    raise ValueError("Unverified parent")
            if os.name == "nt":
                import ctypes
                if ctypes.windll.kernel32.GetDriveTypeW(str(target.anchor)) not in (2, 3):
                    raise ValueError("Unverified local volume")
            info = target.parent.stat()
            if not info.st_ino:
                raise ValueError("Missing physical identity")
            return CloneTarget(path=target, parent=DirectoryIdentity(path=target.parent, device=info.st_dev, file_id=info.st_ino))
        except (OSError, RuntimeError, ValueError):
            raise CloneValidationError("clone_parent") from None

    def clone_repository(self, *, source: str, destination: str | os.PathLike[str],
                         options: CloneOptions | None = None, target_plan: CloneTarget | None = None) -> Repository | OpenedRepository:
        """Проверяет входные данные, клонирует и открывает новый рабочий каталог."""
        started = monotonic()
        if options is not None:
            try:
                options = validate_options(options)
            except (CloneRefusal, UnicodeError) as error:
                raise CloneValidationError(str(error) if isinstance(error, CloneRefusal) else "clone_branch") from None
            if options.advanced:
                return self._advanced_clone(source, destination, options, target_plan, started)
        remote_path = _parse_clone_source(source)
        local_source = None if remote_path is not None else _resolve_clone_source(source)
        target = _clone_target(destination)
        if local_source is not None and _clone_target_inside_source(target, local_source):
            raise CloneValidationError("target_inside_source")
        _require_absent_clone_target(target)
        _check_clone_parent_writable(target.parent)

        if local_source is not None:
            self._check_local_clone_repository(local_source)

        # Локальная проверка Git могла занять время. Ещё раз проверяем имя
        # непосредственно перед clone, поскольку Git допускает пустую папку.
        _require_absent_clone_target(target)
        git = self._git_repository_factory(target.parent)
        try:
            git.clone_repository(
                source=source if local_source is None else str(local_source),
                destination=target,
                timeout=DEFAULT_CLONE_TIMEOUT_SECONDS,
            )
        except GitError as error:
            raise _clone_failure(_clone_error_reason(error), target) from None

        try:
            repository = self.open_repository(target)
            # Штатное открытие допускает вложенный путь. У clone корень должен
            # совпасть с целью, даже если её родитель сам является репозиторием.
            if repository.path.samefile(target):
                return repository
        except (RepositoryOpenError, GitError, OSError, RuntimeError):
            pass
        raise _clone_failure("open_failed", target)

    def _advanced_clone(self, source, destination, options, plan, started):
        remote_path = _parse_clone_source(source)
        local = None if remote_path is not None else _resolve_clone_source(source)
        prepared = self.prepare_clone_target(destination)
        target = prepared.path
        if plan is not None and plan != prepared:
            raise CloneValidationError("clone_stale")
        if local is not None and _clone_target_inside_source(target, local):
            raise CloneValidationError("target_inside_source")
        _require_absent_clone_target(target)
        _check_clone_parent_writable(target.parent)
        protocol = "file" if local is not None else "https" if source.lower().startswith("https://") else "ssh"
        git = self._git_repository_factory(target.parent)
        remaining = DEFAULT_CLONE_TIMEOUT_SECONDS - (monotonic() - started)
        if remaining <= 0:
            raise CloneValidationError("timeout")
        try:
            result = git.clone_repository(source=str(local) if local is not None else source,
                destination=target, timeout=remaining, options=options, target_plan=prepared, protocol=protocol)
            if (not isinstance(result, CloneCheckout) or result.location.worktree.path != target
                    or result.location.git_dir.path != target / ".git" or result.location.common_dir != result.location.git_dir
                    or monotonic() - started >= DEFAULT_CLONE_TIMEOUT_SECONDS):
                raise CloneRefusal("clone_proof")
            # This is the same physically verified model consumed by the
            # standard repository-open controller; no second transport or
            # unguarded repository discovery after checkout.
            self.verify_directories(result.location)
            if monotonic() - started >= DEFAULT_CLONE_TIMEOUT_SECONDS:
                raise CloneRefusal('timeout')
            repository = Repository(path=target, name=target.name, current_branch=result.branch, head_commit=result.head)
            return OpenedRepository(repository=repository, location=result.location, clone_summary=result.summary)
        except CloneRefusal as error:
            raise _clone_failure(str(error), target) from None
        except GitError as error:
            raise _clone_failure(_clone_error_reason(error), target) from None
        except (OSError, ValueError, RuntimeError, RepositoryOpenError):
            raise _clone_failure("clone_proof", target) from None

    def initial_clone_snapshot(self, repository):
        from git_visualizer.application.services.operation_service import GitOperationService
        from git_visualizer.application.services.commit_service import CommitService
        from git_visualizer.application.errors import RevertUnavailableError
        view = self._git_repository_factory(repository.path).local_refresh_view()
        factory = lambda _path: view
        result = GitOperationService(factory).get_snapshot(repository, include_manual_evidence=True)
        revert_error = None
        if result.state is None and not result.changes:
            try:
                CommitService(factory).check_revert_destination(repository)
            except (RevertUnavailableError, GitError) as error:
                revert_error = error
        view.finish_local_refresh()
        return result, revert_error

    def _check_local_clone_repository(self, source: Path) -> None:
        git = self._git_repository_factory(source)
        try:
            if git.is_inside_work_tree():
                if git.get_toplevel().samefile(source):
                    return
            elif git.is_bare_repository():
                return
        except GitCommandError as error:
            if error.kind is not GitErrorKind.NOT_A_REPOSITORY:
                raise CloneValidationError(_clone_error_reason(error)) from None
        except GitError as error:
            raise CloneValidationError(_clone_error_reason(error)) from None
        except (OSError, RuntimeError):
            pass
        raise CloneValidationError("local_source_invalid")

    def get_remotes(self, repository: Repository) -> tuple[Remote, ...]:
        """Настроенные remote открытого репозитория; пустой кортеж, если их нет."""
        return self._git_repository_factory(repository.path).get_remotes()

    def _inspect_init_target(self, path: str | os.PathLike[str]) -> InitTarget:
        """Проверяет цель до запуска Git; ничего не создаёт и не изменяет."""
        raw = os.fspath(path)
        if not raw.strip():
            raise InitPathInvalidError(
                "Target path is empty", path=Path(raw or ".")
            )
        try:
            target = Path(raw).expanduser().resolve(strict=False)
        except (OSError, RuntimeError) as error:
            raise InitPathInvalidError(
                "Target path cannot be normalized", path=Path(raw), details=str(error)
            ) from error

        exists = target.exists()
        if exists and not target.is_dir():
            raise InitPathInvalidError(
                "Target path is not a directory", path=target
            )

        # git -C разрешён только для существующего каталога. Для ещё не созданной
        # цели проверка идёт через ближайшего существующего предка.
        probe = target
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        if not probe.is_dir():
            raise InitPathInvalidError(
                "Nearest existing path is not a directory",
                path=target,
                details=f"Probe path: {probe}",
            )

        self._reject_existing_repository(target, probe)

        entries: list[Path] = []
        if exists:
            try:
                entries = list(target.iterdir())
            except OSError as error:
                raise InitPathInvalidError(
                    "Target directory cannot be read",
                    path=target,
                    details=f"{type(error).__name__}: {error}",
                ) from error
            self._reject_nested_repository(target, entries)

        is_empty = bool(exists and not entries)
        if not exists:
            reason = INIT_CONFIRMATION_DIRECTORY_MISSING
        elif not is_empty:
            reason = INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY
        else:
            reason = None
        return InitTarget(
            path=target,
            probe_path=probe,
            exists=exists,
            is_empty=is_empty,
            confirmation_reason=reason,
        )

    def _reject_existing_repository(self, target: Path, probe: Path) -> None:
        """Блокирует цель внутри/поверх чужого рабочего каталога (ТЗ 25.2)."""
        git = self._git_repository_factory(probe)
        try:
            inside_work_tree = git.is_inside_work_tree()
        except GitCommandError as error:
            if error.kind is GitErrorKind.NOT_A_REPOSITORY:
                return
            if error.kind is GitErrorKind.UNSAFE_REPOSITORY:
                raise InitAlreadyRepositoryError(
                    "Git refuses to inspect a repository with a foreign owner",
                    path=target,
                    details=error.technical_details(),
                ) from error
            raise

        # Любой успешный ответ rev-parse означает Git-контекст: рабочий каталог,
        # bare-репозиторий или служебный каталог .git. Все они непригодны.
        repository_path: Path | None = None
        is_bare = False
        if inside_work_tree:
            repository_path = git.get_toplevel()
        else:
            is_bare = git.is_bare_repository()
            if not is_bare and probe.name == ".git":
                repository_path = probe.parent
        raise InitAlreadyRepositoryError(
            "The target path is inside or is an existing Git repository",
            path=target,
            repository_path=repository_path,
            is_bare=is_bare,
        )

    @staticmethod
    def _reject_nested_repository(target: Path, entries: list[Path]) -> None:
        """Блокирует Init в родительском каталоге вложенного репозитория."""
        for entry in entries:
            if entry.name == ".git":
                # Git мог не распознать повреждённый/нестандартный .git, но
                # инициализировать поверх него нельзя: данные не перезаписываем.
                raise InitAlreadyRepositoryError(
                    "The target directory already contains a .git entry",
                    path=target,
                    repository_path=target,
                )
            if entry.is_dir() and (entry / ".git").exists():
                raise InitAlreadyRepositoryError(
                    "A Git repository already exists inside the target directory",
                    path=target,
                    repository_path=entry,
                )

    @staticmethod
    def _check_path(path: str | os.PathLike[str]) -> Path:
        raw = os.fspath(path)
        selected = Path(raw)
        # Пустая строка превратилась бы в «.» (текущий каталог) — открывать его нельзя.
        if not raw.strip() or not selected.exists():
            raise PathDoesNotExistError("Path does not exist", path=selected)
        if not selected.is_dir():
            raise PathIsNotDirectoryError("Path is not a directory", path=selected)
        return selected


def suggest_clone_directory_name(source: str) -> str:
    """Предлагает имя каталога по источнику, не обращаясь к Git или файловой системе."""
    try:
        remote_path = _parse_clone_source(source)
    except CloneValidationError:
        return ""
    if remote_path is None:
        # Windows-пути и обычные пути с UNIX-разделителями.
        name = Path(source).name if os.name != "nt" else PureWindowsPath(source).name
    else:
        name = unquote(remote_path.rstrip("/").rsplit("/", 1)[-1])
    if name.lower().endswith(".git"):
        name = name[:-4]
    if not name or name in {".", ".."} or "/" in name or "\\" in name or _has_control(name):
        return ""
    return name


def _parse_clone_source(source: str) -> str | None:
    """Возвращает путь внутри удалённого URL или None для локального пути."""
    if len(source) > _MAX_CLONE_SOURCE_LENGTH:
        raise CloneValidationError("source_too_long")
    if _has_control(source):
        raise CloneValidationError("source_control")
    if not source.strip():
        raise CloneValidationError("source_empty")

    if _URL_SCHEME.match(source) or "://" in source:
        if (
            any(char.isspace() for char in source)
            or "\\" in source
            or _BAD_URL_ESCAPE.search(source)
            or _has_control(unquote(source))
        ):
            raise CloneValidationError("source_format")
        try:
            parts = urlsplit(source)
            if parts.scheme not in {"https", "ssh"}:
                raise CloneValidationError("source_format")
            if (
                (parts.scheme == "https" and "@" in parts.netloc)
                or parts.password is not None
                or any(
                    _CREDENTIAL_PARAMETER.search(key)
                    for key, _ in parse_qsl(parts.query) + parse_qsl(parts.fragment)
                )
            ):
                raise CloneValidationError("source_credentials")
            port = parts.port
        except CloneValidationError:
            raise
        except ValueError:
            raise CloneValidationError("source_format") from None
        if (
            not _valid_clone_host(parts.hostname or "")
            or port == 0
            or parts.netloc.endswith(":")
            or (parts.scheme == "ssh" and (not parts.path or parts.username == ""))
            or re.search(r"\][^:]", parts.netloc.rsplit("@", 1)[-1]) is not None
        ):
            raise CloneValidationError("source_format")
        return parts.path or parts.hostname

    match = _SCP_SOURCE.fullmatch(source)
    if match is not None:
        if (
            not _valid_clone_host(match["host"].removeprefix("[").removesuffix("]"))
            or match["user"].startswith("-")
            or not match["path"].strip()
        ):
            raise CloneValidationError("source_format")
        return match["path"]
    return None


def _valid_clone_host(host: str) -> bool:
    if ":" not in host:
        return _HOST_NAME.fullmatch(host) is not None
    try:
        # Процент в адресе меняет смысл authority при разборе Git/libcurl.
        ipaddress.IPv6Address(host)
        return "%" not in host
    except ValueError:
        return False


def _has_control(text: str) -> bool:
    return any(category(char) == "Cc" for char in text)


def _resolve_clone_source(source: str) -> Path:
    try:
        path = Path(source).expanduser().resolve(strict=True)
        if path.is_dir():
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    raise CloneValidationError("local_source_invalid")


def _clone_target(destination: str | os.PathLike[str]) -> Path:
    raw = os.fspath(destination)
    if not raw.strip() or _has_control(raw):
        raise CloneValidationError("target_invalid")
    try:
        selected = Path(raw).expanduser()
    except RuntimeError:
        raise CloneValidationError("target_invalid") from None
    if not selected.is_absolute() or not selected.name or selected.name == "..":
        raise CloneValidationError("target_invalid")
    if os.name == "nt" and _reserved_windows_name(selected.name):
        raise CloneValidationError("target_invalid")
    try:
        parent = selected.parent.resolve(strict=True)
        if not parent.is_dir():
            raise CloneValidationError("parent_missing")
    except (OSError, RuntimeError, ValueError):
        raise CloneValidationError("parent_missing") from None
    return parent / selected.name


def _clone_target_inside_source(target: Path, source: Path) -> bool:
    if target.is_relative_to(source):
        return True
    # Windows может сохранить расширенный префикс или букву SUBST после
    # resolve(). Для существующих предков сравниваем объекты файловой системы.
    for parent in target.parents:
        try:
            if parent.samefile(source):
                return True
        except OSError:
            continue
    return False


def _check_clone_parent_writable(parent: Path) -> None:
    try:
        # Проверяем право создания именно каталога, включая ACL Windows.
        with TemporaryDirectory(prefix=".git-visualizer-", dir=parent):
            pass
    except OSError:
        raise CloneValidationError("parent_not_writable") from None


def _reserved_windows_name(name: str) -> bool:
    is_reserved = getattr(os.path, "isreserved", None)
    if is_reserved is not None:
        return is_reserved(name)
    return (
        name.endswith((" ", "."))
        or any(char in name for char in '<>:"|?*')
        or PureWindowsPath(name).is_reserved()
    )


def _require_absent_clone_target(target: Path) -> None:
    try:
        # lstat отклоняет и висячую ссылку, которую exists() пропустил бы.
        target.lstat()
    except FileNotFoundError:
        return
    except OSError:
        raise CloneValidationError("target_invalid") from None
    raise CloneValidationError("target_exists")


def _clone_error_reason(error: GitError) -> str:
    if isinstance(error, GitTimeoutError):
        return "timeout"
    if isinstance(error, GitNotFoundError):
        return "git_not_found"
    if isinstance(error, GitCommandError):
        return error.kind.value
    return "git_failed"


def _clone_failure(reason: str, target: Path) -> RepositoryCloneError:
    return RepositoryCloneError(reason, path=target, target_exists=os.path.lexists(target))


def _has_git_directory(path: Path) -> bool:
    """Есть ли уже ``.git`` в цели (признак частично выполненного init)."""
    try:
        return (path / ".git").exists()
    except OSError:
        return False


def _translate_command_error(error: GitCommandError, path: Path) -> RepositoryOpenError | None:
    """Известные отказы Git при проверке пути; для остальных — ``None`` (ошибку пробросить)."""
    if error.kind is GitErrorKind.NOT_A_REPOSITORY:
        return NotAGitRepositoryError(
            "Path is not inside a Git repository", path=path, details=error.technical_details()
        )
    if error.kind is GitErrorKind.UNSAFE_REPOSITORY:
        return UnsafeRepositoryError(
            "Git refuses to use this directory because of its ownership",
            path=path,
            details=error.technical_details(),
        )
    return None
