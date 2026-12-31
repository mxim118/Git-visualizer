"""Типы ошибок инфраструктурного слоя при работе с Git CLI.

Сообщения исключений технические и на английском. Перевод в понятные
пользователю русские тексты выполняется на уровне Presentation (см. ТЗ 9.4, 9.5).

Классификация ошибок Git по тексту stderr собрана здесь же (``classify_command_error``).
Правила рассчитаны на английские сообщения: ``GitRunner`` запускает Git с ``LC_ALL=C``.
Новые виды ошибок добавляются в ``GitErrorKind`` и ``_STDERR_RULES`` вместе с тестом
на реальном сообщении Git.
"""

import shlex
from collections.abc import Sequence
from enum import Enum


class GitErrorKind(Enum):
    """Вид ошибки команды Git, определённый по тексту stderr."""

    UNKNOWN = "unknown"
    NOT_A_REPOSITORY = "not_a_repository"  # папка не является репозиторием
    UNSAFE_REPOSITORY = "unsafe_repository"  # «dubious ownership»: чужой владелец каталога
    MISSING_AUTHOR = "missing_author"  # не настроены user.name / user.email
    UNMERGED_FILES = "unmerged_files"  # коммит при неразрешённых конфликтах
    BRANCH_ALREADY_EXISTS = "branch_already_exists"  # имя ветки уже занято
    BRANCH_NOT_MERGED = "branch_not_merged"  # git branch --delete: ветка не слита
    BRANCH_IN_USE = "branch_in_use"  # ветка текущая или занята другим worktree
    INVALID_BRANCH_NAME = "invalid_branch_name"  # git check-ref-format отклонил имя
    REF_NOT_FOUND = "ref_not_found"  # ветка или коммит не найдены
    DIRTY_WORKTREE = "dirty_worktree"  # переключение перезаписало бы изменения
    OPERATION_IN_PROGRESS = "operation_in_progress"  # идёт merge/rebase/cherry-pick
    LFS_FILTER_FAILED = "lfs_filter_failed"  # не сработал фильтр Git LFS
    REPOSITORY_NOT_WRITABLE = "repository_not_writable"  # нет прав на запись в .git
    INDEX_LOCKED = "index_locked"  # index.lock занят другим Git-процессом
    REMOTE_ALREADY_EXISTS = "remote_already_exists"  # имя remote уже занято
    INVALID_REMOTE_NAME = "invalid_remote_name"  # Git отклонил имя remote
    CONFIG_WRITE_FAILED = "config_write_failed"  # не удалось записать git config
    REMOTE_NOT_CONFIGURED = "remote_not_configured"  # remote не настроен в репозитории
    REMOTE_NOT_FOUND = "remote_not_found"  # remote недоступен / не является репозиторием
    REMOTE_BRANCH_NOT_FOUND = "remote_branch_not_found"  # удалённая ветка не найдена
    REMOTE_DELETE_REJECTED = "remote_delete_rejected"  # сервер отклонил удаление ветки
    TAG_ALREADY_EXISTS = "tag_already_exists"  # тег с таким именем уже есть
    TAG_NOT_FOUND = "tag_not_found"  # локальный или удалённый тег не найден
    TAG_FETCH_CONFLICT = "tag_fetch_conflict"  # --tags не перезаписал локальный тег
    AUTHENTICATION_FAILED = "authentication_failed"  # Git не смог авторизоваться
    PERMISSION_DENIED = "permission_denied"  # remote отклонил операцию: нет прав
    NON_FAST_FORWARD = "non_fast_forward"  # fast-forward невозможен, ветки разошлись
    MERGE_CONFLICT = "merge_conflict"  # конфликт слияния, автоматически не разрешается
    NETWORK_ERROR = "network_error"  # сетевой сбой: хост, соединение, TLS
    PATCH_CONTEXT_MISMATCH = "patch_context_mismatch"  # patch не совпал с index
    PATCH_INVALID = "patch_invalid"  # Git не смог прочитать сформированный patch


# (вид ошибки, фрагмент stderr в нижнем регистре); побеждает первое совпадение.
# Порядок важен: например «does not appear to be a git repository» (remote не найден)
# содержит «not a git repository», поэтому проверяется раньше NOT_A_REPOSITORY, а
# «permission denied (publickey)» — это ошибка авторизации, а не прав на remote.
_STDERR_RULES: tuple[tuple[GitErrorKind, str], ...] = (
    (GitErrorKind.UNSAFE_REPOSITORY, "detected dubious ownership"),
    # ``git apply --cached --check`` (Partial Stage, ТЗ 25.5). Реальные сообщения
    # Git 2.56.1 (LC_ALL=C), проверены integration-тестом:
    #   устаревший patch -> "error: patch failed: file.txt:1"
    #                       "error: file.txt: patch does not apply"
    #   мусор/битый patch -> "error: No valid patches in input ..."
    #                       "error: corrupt patch at <stdin>:4"
    (GitErrorKind.PATCH_CONTEXT_MISMATCH, "patch does not apply"),
    (GitErrorKind.PATCH_CONTEXT_MISMATCH, "patch failed:"),
    (GitErrorKind.PATCH_INVALID, "no valid patches in input"),
    (GitErrorKind.PATCH_INVALID, "corrupt patch"),
    (GitErrorKind.PATCH_INVALID, "patch with only garbage"),
    # Запись конфигурации (в том числе Git Identity): реальное сообщение Git —
    # «error: could not lock config file ...: Permission denied».
    (GitErrorKind.CONFIG_WRITE_FAILED, "could not lock config file"),
    (GitErrorKind.CONFIG_WRITE_FAILED, "unable to write config"),
    (GitErrorKind.CONFIG_WRITE_FAILED, "failed to write config"),
    (GitErrorKind.REMOTE_NOT_FOUND, "does not appear to be a git repository"),
    (GitErrorKind.REMOTE_NOT_FOUND, "repository not found"),
    (GitErrorKind.AUTHENTICATION_FAILED, "authentication failed"),
    (GitErrorKind.AUTHENTICATION_FAILED, "could not read username"),
    (GitErrorKind.AUTHENTICATION_FAILED, "could not read password"),
    (GitErrorKind.AUTHENTICATION_FAILED, "terminal prompts disabled"),
    (GitErrorKind.AUTHENTICATION_FAILED, "permission denied (publickey"),
    (GitErrorKind.AUTHENTICATION_FAILED, "invalid username or password"),
    (GitErrorKind.AUTHENTICATION_FAILED, "the requested url returned error: 401"),
    (
        GitErrorKind.AUTHENTICATION_FAILED,
        "support for password authentication was removed",
    ),
    (GitErrorKind.PERMISSION_DENIED, "remote: permission to"),
    (GitErrorKind.PERMISSION_DENIED, "access denied"),
    (GitErrorKind.PERMISSION_DENIED, "the requested url returned error: 403"),
    (GitErrorKind.PERMISSION_DENIED, "pre-receive hook declined"),
    (GitErrorKind.PERMISSION_DENIED, "refusing to update checked out branch"),
    (GitErrorKind.PERMISSION_DENIED, "protected branch"),
    (GitErrorKind.PERMISSION_DENIED, "not allowed to push"),
    (GitErrorKind.PERMISSION_DENIED, "remote rejected"),
    # Удаление remote-ветки: Git сначала сообщает, что ref на сервере отсутствует,
    # и только потом общий «failed to push some refs» (он ниже и не должен победить).
    (
        GitErrorKind.REMOTE_BRANCH_NOT_FOUND,
        "remote ref does not exist",
    ),
    (GitErrorKind.NON_FAST_FORWARD, "non-fast-forward"),
    (GitErrorKind.NON_FAST_FORWARD, "not possible to fast-forward"),
    (
        GitErrorKind.NON_FAST_FORWARD,
        "updates were rejected because the tip of your current branch is behind",
    ),
    (GitErrorKind.NON_FAST_FORWARD, "failed to push some refs"),
    (GitErrorKind.NON_FAST_FORWARD, "fetch first"),
    (GitErrorKind.MERGE_CONFLICT, "automatic merge failed"),
    (GitErrorKind.MERGE_CONFLICT, "conflict (content)"),
    (GitErrorKind.MERGE_CONFLICT, "merge conflict"),
    (GitErrorKind.NETWORK_ERROR, "could not resolve host"),
    (GitErrorKind.NETWORK_ERROR, "connection timed out"),
    (GitErrorKind.NETWORK_ERROR, "connection refused"),
    (GitErrorKind.NETWORK_ERROR, "failed to connect"),
    (GitErrorKind.NETWORK_ERROR, "could not connect"),
    (GitErrorKind.NETWORK_ERROR, "network is unreachable"),
    (GitErrorKind.NETWORK_ERROR, "recv failure"),
    (GitErrorKind.NETWORK_ERROR, "rpc failed"),
    (GitErrorKind.NETWORK_ERROR, "the remote end hung up unexpectedly"),
    (GitErrorKind.NETWORK_ERROR, "ssl certificate problem"),
    (GitErrorKind.NETWORK_ERROR, "early eof"),
    (GitErrorKind.NETWORK_ERROR, "operation timed out"),
    (GitErrorKind.NETWORK_ERROR, "unable to access"),
    (GitErrorKind.NOT_A_REPOSITORY, "not a git repository"),
    (GitErrorKind.MISSING_AUTHOR, "author identity unknown"),
    (GitErrorKind.MISSING_AUTHOR, "unable to auto-detect email address"),
    (GitErrorKind.MISSING_AUTHOR, "please tell me who you are"),
    (GitErrorKind.INVALID_BRANCH_NAME, "is not a valid branch name"),
    (GitErrorKind.BRANCH_ALREADY_EXISTS, "a branch named"),
    # git branch --delete: неслитая ветка и ветка, занятая другим worktree.
    (GitErrorKind.BRANCH_NOT_MERGED, "is not fully merged"),
    (GitErrorKind.BRANCH_IN_USE, "cannot delete branch"),
    (GitErrorKind.BRANCH_IN_USE, "checked out at"),
    # Команды управления remote (git remote add/rename/set-url/remove).
    (GitErrorKind.REMOTE_ALREADY_EXISTS, "error: remote "),
    (GitErrorKind.INVALID_REMOTE_NAME, "is not a valid remote name"),
    (GitErrorKind.REMOTE_NOT_CONFIGURED, "no such remote"),
    (GitErrorKind.REF_NOT_FOUND, "invalid reference:"),
    (GitErrorKind.REF_NOT_FOUND, "not a valid object name"),
    # git tag <name> <missing> — «fatal: Failed to resolve '<x>' as a valid ref.»
    # либо «fatal: trying to write ref 'refs/tags/x' with nonexistent object ...».
    (GitErrorKind.REF_NOT_FOUND, "failed to resolve"),
    (GitErrorKind.REF_NOT_FOUND, "nonexistent object"),
    (GitErrorKind.DIRTY_WORKTREE, "would be overwritten by checkout"),
    (GitErrorKind.DIRTY_WORKTREE, "would be overwritten by merge"),
    (
        GitErrorKind.OPERATION_IN_PROGRESS,
        "cannot switch branch while ",
    ),
    (GitErrorKind.LFS_FILTER_FAILED, "error cleaning git lfs object"),
    (GitErrorKind.LFS_FILTER_FAILED, "external filter 'git-lfs filter-process' failed"),
    (GitErrorKind.LFS_FILTER_FAILED, "clean filter 'lfs' failed"),
    (
        GitErrorKind.REPOSITORY_NOT_WRITABLE,
        "index.lock': permission denied",
    ),
    (GitErrorKind.REPOSITORY_NOT_WRITABLE, "index.lock: permission denied"),
    (GitErrorKind.INDEX_LOCKED, "another git process seems to be running"),
    (GitErrorKind.INDEX_LOCKED, "index.lock': file exists"),
    (GitErrorKind.INDEX_LOCKED, "index.lock: file exists"),
    (
        GitErrorKind.UNMERGED_FILES,
        "committing is not possible because you have unmerged files",
    ),
    (GitErrorKind.UNMERGED_FILES, "exiting because of an unresolved conflict"),
    (GitErrorKind.UNMERGED_FILES, "you need to resolve your current index first"),
    # Локальный отказ файловой системы (например, git init не может создать каталог).
    # Стоит последним: специфичные сообщения remote/config/index.lock уже обработаны выше.
    (GitErrorKind.PERMISSION_DENIED, "permission denied"),
)


def classify_command_error(
    stderr: str, *, command: Sequence[str] = ()
) -> GitErrorKind:
    """Определяет вид ошибки по stderr; неопознанная ошибка — ``UNKNOWN``.

    ``command`` нужен только для случаев, когда одинаковый stderr означает разные
    ситуации в зависимости от выполняемой команды. Сейчас это ``git push
    --delete``: отказ сервера удалить ветку отличается от отказа обычного push
    (оба печатают ``remote rejected``), а FR-BRANCH-14 требует отдельного
    состояния ``REMOTE_DELETE_REJECTED``. По той же причине теговые отказы
    различаются по подкоманде: ``git tag``/``git tag --delete``/удаление
    ``:refs/tags/...`` и ``git fetch --tags``.
    """
    lowered = stderr.lower()
    # Git 2.23 emits these older spellings. Match the actual subcommand and
    # diagnostic line, not arbitrary stderr from unrelated Git operations.
    lines = lowered.splitlines()
    if tuple(command[1:3]) == ("apply", "--cached") and "error: unrecognized input" in lines:
        return GitErrorKind.PATCH_INVALID
    if tuple(command[1:3]) in (("remote", "add"), ("remote", "rename")) and any(
        line.startswith("fatal: remote ") and line.endswith(" already exists.")
        for line in lines
    ):
        return GitErrorKind.REMOTE_ALREADY_EXISTS
    if _is_remote_delete_push(command) and any(
        fragment in lowered for fragment in _REMOTE_DELETE_REJECTION_FRAGMENTS
    ):
        return GitErrorKind.REMOTE_DELETE_REJECTED
    # Теги: реальные сообщения Git (проверено на Git 2.56.1):
    #   git tag v1           -> "fatal: tag 'v1' already exists" (код 128)
    #   git tag --delete x   -> "error: tag 'x' not found." (код 1)
    #   git push <r> :refs/tags/x -> "error: unable to delete 'refs/tags/x':
    #                                remote ref does not exist"
    #   git fetch <r> --tags -> "! [rejected] x -> x (would clobber existing tag)"
    # Без проверки команды эти строки попадали бы в UNKNOWN или в веточные виды.
    if _is_tag_create(command) and "already exists" in lowered:
        return GitErrorKind.TAG_ALREADY_EXISTS
    if _is_tag_delete(command) and "not found" in lowered:
        return GitErrorKind.TAG_NOT_FOUND
    if _is_remote_tag_delete_push(command) and "remote ref does not exist" in lowered:
        return GitErrorKind.TAG_NOT_FOUND
    if _is_push_tag(command) and "already exists" in lowered:
        return GitErrorKind.TAG_ALREADY_EXISTS
    if _is_fetch(command) and "would clobber existing tag" in lowered:
        return GitErrorKind.TAG_FETCH_CONFLICT
    for kind, fragment in _STDERR_RULES:
        if fragment in lowered:
            return kind
    return GitErrorKind.UNKNOWN


# Сообщения сервера, который отклонил удаление ref (pre-receive hook, защита
# ветки, запрет удаления). Проверяются только для ``git push --delete``.
_REMOTE_DELETE_REJECTION_FRAGMENTS: tuple[str, ...] = (
    "remote rejected",
    "pre-receive hook declined",
    "deletion prohibited",
    "prohibited",
    "refusing to delete",
    "not allowed to delete",
    "cannot delete",
)


def _is_remote_delete_push(command: Sequence[str]) -> bool:
    """Является ли команда ``git push --delete`` (или ``-d``)."""
    arguments = list(command)
    return "push" in arguments and any(
        argument in ("--delete", "-d") for argument in arguments
    )


def _is_tag_create(command: Sequence[str]) -> bool:
    """Является ли команда созданием тега (``git tag <name> <commit>``)."""
    arguments = list(command)
    return "tag" in arguments and not any(
        argument in ("--delete", "-d") for argument in arguments
    )


def _is_tag_delete(command: Sequence[str]) -> bool:
    """Является ли команда удалением локального тега (``git tag --delete``)."""
    arguments = list(command)
    return "tag" in arguments and any(
        argument in ("--delete", "-d") for argument in arguments
    )


def _is_remote_tag_delete_push(command: Sequence[str]) -> bool:
    """Является ли команда удалением тега на remote (``git push <r> :refs/tags/...``)."""
    arguments = list(command)
    return "push" in arguments and any(
        argument.startswith(":refs/tags/") for argument in arguments
    )


def _is_push_tag(command: Sequence[str]) -> bool:
    """Является ли команда отправкой одного тега (``git push <r> refs/tags/...``)."""
    arguments = list(command)
    return "push" in arguments and any(
        argument.startswith("refs/tags/") for argument in arguments
    )


def _is_fetch(command: Sequence[str]) -> bool:
    """Является ли команда ``git fetch``."""
    return "fetch" in list(command)


class GitError(Exception):
    """Базовый класс всех ошибок запуска Git.

    Хранит выполнявшуюся команду; исходное исключение (если было) доступно
    через ``__cause__``.
    """

    def __init__(self, message: str, *, command: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.message = message
        self.command: tuple[str, ...] = tuple(command)

    def technical_details(self) -> str:
        """Многострочное описание для раздела «Подробнее» и журнала."""
        lines = [self.message]
        if self.command:
            # shlex.join — только для отображения; процесс запускается без shell.
            lines.append(f"Command: {shlex.join(self.command)}")
        return "\n".join(lines)


class GitNotFoundError(GitError):
    """Git не найден в системе (или указанный файл не является Git)."""

    def __init__(
        self,
        executable: str,
        *,
        command: Sequence[str] = (),
        message: str | None = None,
    ) -> None:
        super().__init__(
            message or f"Git executable not found: {executable!r}",
            command=command,
        )
        self.executable = executable


class GitLaunchError(GitError):
    """Процесс Git не удалось запустить.

    Например: недопустимый рабочий каталог, нет прав на запуск файла,
    недопустимые символы в аргументах.
    """


class GitTimeoutError(GitError):
    """Команда не завершилась за отведённое время и была прервана."""

    def __init__(
        self,
        timeout: float,
        *,
        command: Sequence[str] = (),
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(f"Git command timed out after {timeout} s", command=command)
        self.timeout = timeout
        self.stdout = stdout
        self.stderr = stderr

    def technical_details(self) -> str:
        return _append_streams(super().technical_details(), self.stdout, self.stderr)


class GitCommandError(GitError):
    """Git запустился, но завершился с ненулевым кодом."""

    def __init__(
        self,
        returncode: int,
        *,
        command: Sequence[str] = (),
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(f"Git command failed with exit code {returncode}", command=command)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.kind = classify_command_error(stderr, command=command)

    def technical_details(self) -> str:
        return _append_streams(super().technical_details(), self.stdout, self.stderr)


class ReflogCommitUnavailableError(GitError):
    """Selected object is missing or is no longer a commit."""


class GitReadLimitError(GitError):
    """Bounded read discarded output exceeding its byte/record limit."""

    def __init__(self, limit: int, unit: str, *, command=(), actual: int | None = None):
        self.limit, self.unit, self.actual = limit, unit, actual
        super().__init__(f"Git output exceeds {limit} {unit}", command=command)


class SearchPcreUnavailable(GitError):
    """This Git build lacks PCRE for literal Unicode case-insensitive search."""


class BranchPairUnavailable(GitError):
    """One of the selected full refs is missing, symbolic or not a local commit."""


class HistoricalParentUnavailable(GitError):
    """The first recorded parent is unavailable locally, not an empty tree."""


class GitLocalReadUnavailable(GitError):
    """Local-only reading cannot be guaranteed for this repository."""


class GitEnvironmentUnverified(GitLocalReadUnavailable):
    """The inherited Git environment cannot be used for a protected local action."""


class GitAutoFetchUnavailable(GitError):
    """Automatic Fetch destination or effective configuration cannot be proven safe."""


class GitAutoFetchDeferred(GitError):
    """No transport: active visible owner or operation precondition was lost."""


class GitOutputParseError(GitError):
    """Git завершился успешно, но его вывод не удалось разобрать.

    Это не ошибка пользователя: вывод не соответствует формату, который запрашивало
    приложение (повреждённый репозиторий, неожиданная версия Git, ошибка в парсере).
    Данные не «угадываются»: разбор прерывается, подробности — в ``technical_details()``.
    """


def _append_streams(text: str, stdout: str, stderr: str) -> str:
    lines = [text]
    if stdout.strip():
        lines.append(f"stdout:\n{stdout.rstrip()}")
    if stderr.strip():
        lines.append(f"stderr:\n{stderr.rstrip()}")
    return "\n".join(lines)
