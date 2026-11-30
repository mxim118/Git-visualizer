"""Сценарии открытия и создания репозитория.

Сервис проверяет выбранный путь, определяет корень репозитория и собирает модель
``Repository``; для FR-REPO-08 создаёт обычный non-bare репозиторий без initial
commit и открывает его тем же сценарием. Ожидаемые отказы оформляются типами из
``application.errors``.
Остальные ошибки Git (Git не найден, timeout, неопознанный сбой команды) не скрываются
и пробрасываются как ``GitError``: Application намеренно импортирует только модуль
``git_errors`` слоя Infrastructure, потому что типы ошибок — часть контракта доступа к Git.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from git_visualizer.application.errors import (
    INIT_CONFIRMATION_DIRECTORY_MISSING,
    INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY,
    BareRepositoryNotSupportedError,
    InitAlreadyRepositoryError,
    InitConfirmationRequiredError,
    InitFailedError,
    InitPathInvalidError,
    InitPermissionDeniedError,
    NotAGitRepositoryError,
    PathDoesNotExistError,
    PathIsNotDirectoryError,
    RepositoryOpenError,
    UnsafeRepositoryError,
)
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.domain.models import Remote, Repository
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind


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
