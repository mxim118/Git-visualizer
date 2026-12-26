"""Ошибки сценариев использования (Application).

Сообщения технические, на английском; русские тексты формирует Presentation по типу
исключения. Технические подробности для раздела «Подробнее» — ``technical_details()``;
исходная ошибка Git (если была) доступна через ``__cause__``.
"""

from pathlib import Path

from git_visualizer.domain.enums import IdentityField, IdentityScope, PatchDirection
from git_visualizer.domain.models import GitIdentity, GitOperationState, StashEntry


class RepositoryOpenError(Exception):
    """Базовый класс отказов при открытии репозитория."""

    def __init__(self, message: str, *, path: Path, details: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.path = path
        self._details = details

    def technical_details(self) -> str:
        lines = [self.message, f"Path: {self.path}"]
        if self._details:
            lines.append(self._details)
        return "\n".join(lines)


# Причины, по которым Init Repository требует явного подтверждения (ТЗ 25.2).
INIT_CONFIRMATION_DIRECTORY_MISSING = "missing"
INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY = "not_empty"


class RepositoryLocationChangedError(RepositoryOpenError):
    """The selected path no longer identifies the confirmed worktree."""


class AmendUnavailableError(ValueError):
    """Предусловие изменения текущего HEAD не выполнено."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Amend unavailable: {reason}")


class RevertUnavailableError(ValueError):
    """Предусловие отмены выбранного коммита не выполнено."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Revert unavailable: {reason}")


class CherryPickUnavailableError(ValueError):
    """Предусловие переноса выбранного коммита не выполнено."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Cherry-pick unavailable: {reason}")


class MergeUnavailableError(ValueError):
    """Предусловие слияния в текущую локальную ветку не выполнено."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"Merge unavailable: {reason}")


class CloneValidationError(ValueError):
    """Проверка входных данных Clone до запуска команды клонирования."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class RepositoryCloneError(Exception):
    """Отказ Clone или открытия результата с путём для ручной проверки."""

    def __init__(self, reason: str, *, path: Path, target_exists: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.path = path
        self.target_exists = target_exists


class RepositoryInitError(Exception):
    """Базовый класс отказов при создании нового репозитория (FR-REPO-08).

    Сообщения технические, на английском; русские тексты формирует Presentation.
    ``path`` — абсолютный нормализованный целевой путь, который пользователь
    должен увидеть при отказе. При частичном отказе Git ``.git`` не удаляется:
    ошибка только сообщает путь и технические подробности.
    """

    def __init__(self, message: str, *, path: Path, details: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.path = path
        self._details = details

    def technical_details(self) -> str:
        lines = [self.message, f"Path: {self.path}"]
        if self._details:
            lines.append(self._details)
        return "\n".join(lines)


class InitPathInvalidError(RepositoryInitError):
    """Целевой путь не годится для создания репозитория.

    Например, выбран файл, промежуточный компонент пути — файл, путь пуст или
    недоступен для чтения.
    """


class InitAlreadyRepositoryError(RepositoryInitError):
    """Нельзя инициализировать репозиторий внутри/поверх существующего.

    ``repository_path`` — найденный корень существующего репозитория или
    вложенный репозиторий внутри целевого каталога; ``None``, если точный путь
    определить нельзя (например, Git отказался из-за владельца). ``is_bare``
    отмечает bare-репозиторий.
    """

    def __init__(
        self,
        message: str,
        *,
        path: Path,
        repository_path: Path | None = None,
        is_bare: bool = False,
        details: str = "",
    ) -> None:
        super().__init__(message, path=path, details=details)
        self.repository_path = repository_path
        self.is_bare = is_bare


class InitPermissionDeniedError(RepositoryInitError):
    """Нет прав на создание каталога или запись в него."""


class InitFailedError(RepositoryInitError):
    """Git не смог создать репозиторий по иной причине.

    ``partial`` — в целевом каталоге уже есть ``.git`` (Git успел создать его до
    отказа). Приложение не удаляет ``.git`` автоматически: пользователь видит
    путь и сам решает, что делать дальше.
    """

    def __init__(
        self,
        message: str,
        *,
        path: Path,
        partial: bool = False,
        details: str = "",
    ) -> None:
        super().__init__(message, path=path, details=details)
        self.partial = partial


class InitConfirmationRequiredError(Exception):
    """Создание репозитория требует подтверждения пользователя.

    Не является отказом: Presentation показывает полный путь и спрашивает
    разрешение, после чего повторяет вызов с ``confirmed=True``. До
    подтверждения Git не запускается и файловая система не меняется.
    """

    def __init__(self, *, path: Path, reason: str) -> None:
        super().__init__(
            f"Repository initialization requires confirmation: {path} ({reason})"
        )
        self.path = path
        self.reason = reason


class PathDoesNotExistError(RepositoryOpenError):
    """Указанный путь не существует (или пуст)."""


class PathIsNotDirectoryError(RepositoryOpenError):
    """Указанный путь существует, но это не каталог (например, файл)."""


class NotAGitRepositoryError(RepositoryOpenError):
    """Каталог не находится внутри рабочей директории Git-репозитория.

    В том числе когда выбран служебный каталог ``.git``.
    """


class BareRepositoryNotSupportedError(RepositoryOpenError):
    """Bare-репозиторий не поддерживается: нужен репозиторий с рабочей директорией."""


class UnsafeRepositoryError(RepositoryOpenError):
    """Git отказался работать с каталогом из-за владельца (safe.directory, «dubious ownership»)."""


class UntrackedFileDeleteError(Exception):
    """Не удалось удалить неотслеживаемый файл при отмене изменений.

    Оборачивает ошибку файловой системы (``OSError``) из Infrastructure: у
    неотслеживаемого файла нет Git-команды отмены, поэтому Presentation получает
    отдельный тип, а не общий текст неожиданной ошибки.
    """

    def __init__(self, message: str, *, path: str, details: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.path = path
        self._details = details

    def technical_details(self) -> str:
        lines = [self.message, f"Path: {self.path}"]
        if self._details:
            lines.append(self._details)
        return "\n".join(lines)


class ManualActionCancelled(ValueError):
    """The deferred foreground action was revoked before any write."""


class RemoteOperationValidationError(ValueError):
    """Операция с remote отклонена до запуска Git: состояние не менялось."""


class InvalidRemoteNameError(RemoteOperationValidationError):
    """Имя remote заведомо недопустимо (пустое или содержит управляющие символы)."""


class InvalidRemoteUrlError(RemoteOperationValidationError):
    """URL remote заведомо недопустим (пустой или имеет неполную схему)."""


class UnknownRemoteError(RemoteOperationValidationError):
    """Запрошенный remote не настроен в репозитории."""

    def __init__(self, remote_name: str) -> None:
        super().__init__(f"Remote is not configured: {remote_name!r}")
        self.remote_name = remote_name


class NoCurrentBranchError(RemoteOperationValidationError):
    """HEAD не указывает на локальную ветку (detached HEAD или нет коммитов)."""

    def __init__(
        self, message: str = "Current HEAD does not point to a local branch"
    ) -> None:
        super().__init__(message)


class UpstreamNotConfiguredError(RemoteOperationValidationError):
    """У ветки нет настроенного upstream.

    Используется сетевыми сценариями (Pull/Push текущей ветки) и снятием
    upstream у выбранной локальной ветки.
    """

    def __init__(self, branch_name: str) -> None:
        super().__init__(f"Branch has no configured upstream: {branch_name!r}")
        self.branch_name = branch_name


class BranchNotFoundError(ValueError):
    """Выбранная локальная ветка отсутствует в репозитории.

    Состояние проверяется до запуска Git: если ветку удалили снаружи, команда
    не выполняется и tracking-конфигурация других веток не меняется.
    """

    def __init__(self, branch_name: str) -> None:
        super().__init__(f"Local branch not found: {branch_name!r}")
        self.branch_name = branch_name


class UpstreamBranchNotFoundError(ValueError):
    """Выбранная remote-tracking ветка отсутствует среди refs репозитория.

    Upstream назначается только из уже известных локальному Git refs; сеть и
    автоматический Fetch не выполняются. Ошибка возникает до запуска Git, поэтому
    прежняя настройка upstream не очищается и не заменяется.
    """

    def __init__(self, upstream: str) -> None:
        super().__init__(f"Upstream branch not found: {upstream!r}")
        self.upstream = upstream


class RemoteTrackingBranchNotFoundError(ValueError):
    """Remote-tracking ветка, от которой создаётся tracking branch, не найдена.

    Проверяется по уже известным локальному Git refs до запуска Git: приложение
    не выполняет Fetch автоматически. Состояние репозитория не меняется.
    """

    def __init__(self, remote_branch: str) -> None:
        super().__init__(f"Remote-tracking branch not found: {remote_branch!r}")
        self.remote_branch = remote_branch


class BranchAlreadyExistsError(ValueError):
    """Локальная ветка с выбранным именем уже существует.

    Проверяется до запуска Git: существующая ветка не перезаписывается, а
    создание tracking branch не меняет HEAD и рабочую директорию.
    """

    def __init__(self, branch_name: str) -> None:
        super().__init__(f"Local branch already exists: {branch_name!r}")
        self.branch_name = branch_name


class BranchInUseError(ValueError):
    """Локальную ветку нельзя удалить: она текущая или занята worktree.

    Текущую ветку приложение блокирует до запуска Git. Ветку, занятую другим
    worktree, отклоняет сам Git (``GitErrorKind.BRANCH_IN_USE``); этот тип
    используется только для проверки Application, чтобы UI мог показать причину
    без запуска команды.
    """

    def __init__(self, branch_name: str, *, reason: str) -> None:
        super().__init__(f"Local branch is in use: {branch_name!r} ({reason})")
        self.branch_name = branch_name
        self.reason = reason


class InvalidTagNameError(ValueError):
    """Имя тега недопустимо по правилам Git.

    ``git check-ref-format refs/tags/<name>`` при недопустимом имени завершается
    кодом 1 с пустыми stdout/stderr (решение 59), поэтому отказ переводится в
    типизированную ошибку Application, а не в ``GitErrorKind``. До этой проверки
    отсекаются пустое имя, имя из ASCII-пробелов, ведущий дефис и управляющие
    символы, которые нельзя безопасно передать процессу.
    """

    def __init__(self, tag_name: str) -> None:
        super().__init__(f"Invalid tag name: {tag_name!r}")
        self.tag_name = tag_name


class TagAlreadyExistsError(ValueError):
    """Локальный тег с выбранным именем уже существует.

    Проверяется по актуальному ``git for-each-ref refs/tags`` до запуска Git:
    существующий тег не перезаписывается, в том числе если он указывает на другой
    объект.
    """

    def __init__(self, tag_name: str) -> None:
        super().__init__(f"Local tag already exists: {tag_name!r}")
        self.tag_name = tag_name


class TagNotFoundError(ValueError):
    """Выбранный локальный тег отсутствует в репозитории.

    Проверяется до запуска Git: тег могли удалить снаружи. Ref остаётся
    неизменным, повторная команда автоматически не выполняется.
    """

    def __init__(self, tag_name: str) -> None:
        super().__init__(f"Local tag not found: {tag_name!r}")
        self.tag_name = tag_name


class InvalidTagMessageError(ValueError):
    """Annotated-тег нельзя создать без непустого сообщения (FR-TAG-03).

    Git с ``--cleanup=verbatim`` принимает пустое сообщение и создаёт тег, поэтому
    обязательность сообщения проверяет Application до запуска Git. Текст
    сообщения не обрезается: переводы строк и отступы сохраняются дословно.
    """

    def __init__(self, tag_name: str) -> None:
        super().__init__(f"Annotated tag message is empty: {tag_name!r}")
        self.tag_name = tag_name


# Причины отклонения запроса поиска коммитов до запуска Git (FR-HIST-09).
SEARCH_QUERY_EMPTY = "empty"
SEARCH_QUERY_MULTILINE = "multiline"
SEARCH_QUERY_TOO_LONG = "too_long"
SEARCH_QUERY_NUL = "nul"
SEARCH_QUERY_DATES = "dates"
SEARCH_QUERY_BRANCH = "branch"
SEARCH_QUERY_INVALID = "invalid"



class InvalidSearchQueryError(ValueError):
    """Запрос поиска коммитов отклонён до запуска Git (FR-HIST-09, ТЗ 39.1 п. 5–6).

    Проверка выполняется в Application: пустой или пробельный запрос, ввод с CR/LF
    и длина больше ``MAX_SEARCH_QUERY_LENGTH`` не доходят до Git, поэтому процесс
    не запускается и состояние репозитория не меняется. ``reason`` — один из
    ``SEARCH_QUERY_*``; ``max_length`` заполнен для ``SEARCH_QUERY_TOO_LONG``.
    """

    def __init__(self, reason: str, *, max_length: int | None = None) -> None:
        super().__init__(f"Search query is not acceptable: {reason}")
        self.reason = reason
        self.max_length = max_length



# Причины недоступности создания Stash (FR-STASH-01).
STASH_UNSUPPORTED_UNBORN = "unborn"
STASH_UNSUPPORTED_UNMERGED = "unmerged"


class InvalidStashMessageError(ValueError):
    """Сообщение Stash обязательно, непустое после trim и однострочное (FR-STASH-01).

    ``git stash`` не читает сообщение из stdin, поэтому оно передаётся через
    ``--message``. CR/LF и управляющие символы нельзя безопасно передать как
    одну строку argv; пустое сообщение не подставляется автоматически.
    """

    def __init__(self, message: str) -> None:
        super().__init__(
            "Stash message must not be empty and must be a single line: "
            f"{message!r}"
        )
        self.message = message


class StashEmptyError(Exception):
    """Сохранять нечего: в рабочей директории и индексе нет изменений."""

    def __init__(self) -> None:
        super().__init__("No local changes to save to Stash")


class StashUnsupportedStateError(Exception):
    """Stash недоступен в текущем состоянии репозитория.

    ``reason`` — ``STASH_UNSUPPORTED_UNBORN`` (нет первого коммита) или
    ``STASH_UNSUPPORTED_UNMERGED`` (есть конфликтующие файлы). До запуска Git
    состояние проверяется по ``git status``/HEAD, поэтому команда не выполняется.
    """

    def __init__(self, *, reason: str) -> None:
        super().__init__(f"Stash is not supported in this repository state: {reason}")
        self.reason = reason


class StashNotFoundError(Exception):
    """Запись Stash больше не существует или её selector устарел (FR-STASH-02).

    Перед действием Application заново читает список и ищет запись по commit hash,
    а не по ``stash@{n}``. Если hash не найден, Git не запускается: приложение не
    может применить или удалить другую запись.
    """

    def __init__(self, entry: StashEntry) -> None:
        super().__init__(
            "Stash entry is no longer present: "
            f"{entry.selector} ({entry.commit_hash})"
        )
        self.entry = entry
        self.selector = entry.selector
        self.commit_hash = entry.commit_hash


class StashApplyConflictError(Exception):
    """Apply/Pop создал конфликт: stash сохраняется, разрешение не выполняется.

    Git мог оставить unmerged-состояние. Приложение перечитывает status и
    показывает конфликтные файлы существующим механизмом Changes; автоматический
    Abort/Reset и повторное применение не выполняются.
    """

    def __init__(self, entry: StashEntry) -> None:
        super().__init__(
            "Stash apply produced conflicts; the stash entry is kept: "
            f"{entry.selector} ({entry.commit_hash})"
        )
        self.entry = entry


class StashWorktreeNotCleanError(Exception):
    """Apply/Pop запрещён: рабочая директория или индекс не пусты (FR-STASH-04).

    Проверка выполняется по актуальному ``git status`` до запуска Git, чтобы не
    смешивать сохранённые изменения с незакоммиченными.
    """

    def __init__(self) -> None:
        super().__init__(
            "Stash apply/pop requires a clean working tree and index"
        )


class RemoteBranchCleanupError(Exception):
    """Ветка на remote удалена, но локальный remote-tracking ref остался.

    ``git push --delete`` обычно сам удаляет remote-tracking ref. Если этого не
    произошло и ``git update-ref -d`` завершился ошибкой, серверная ветка уже
    удалена: повторять сетевую операцию нельзя. Presentation показывает
    частичный успех и предлагает обновить refs.
    """

    def __init__(self, *, remote_name: str, branch_name: str) -> None:
        super().__init__(
            "Remote branch was deleted, but the local tracking ref could not "
            f"be removed: {remote_name}/{branch_name}"
        )
        self.remote_name = remote_name
        self.branch_name = branch_name

    def technical_details(self) -> str:
        lines = [
            str(self),
            f"Remote: {self.remote_name}",
            f"Branch: {self.branch_name}",
            "Server branch was deleted; no repeated remote delete is performed.",
        ]
        cause = self.__cause__
        if cause is not None:
            details = getattr(cause, "technical_details", None)
            if callable(details):
                try:
                    lines.append(str(details()))
                except Exception:  # noqa: BLE001 - форматирование не должно скрывать сбой
                    pass
            else:
                lines.append(f"{type(cause).__name__}: {cause}")
        return "\n".join(lines)


class IdentityValueInvalidError(ValueError):
    """Недопустимое имя или email Git Identity: запись не выполнялась."""

    def __init__(self, field: IdentityField) -> None:
        super().__init__(
            f"Git Identity {field.value} must not be empty or contain "
            "control characters"
        )
        self.field = field


class IdentityWriteError(Exception):
    """Запись Git Identity не удалась; частичный успех не откатывается.

    ``saved_fields`` — поля, которые уже записаны до отказа. ``identity`` —
    значения Local/Global/Effective, перечитанные после отказа; ``None``, если
    перечитать не удалось (``refresh_error``). Автоматический rollback не
    выполняется: вызывающий показывает частичный успех и свежие значения.
    """

    def __init__(
        self,
        message: str,
        *,
        scope: IdentityScope,
        saved_fields: tuple[IdentityField, ...],
        failed_field: IdentityField,
        identity: GitIdentity | None,
        refresh_error: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.scope = scope
        self.saved_fields = saved_fields
        self.failed_field = failed_field
        self.identity = identity
        self.refresh_error = refresh_error

    def technical_details(self) -> str:
        lines = [
            str(self),
            f"Scope: {self.scope.value}",
            "Saved fields: "
            + (", ".join(field.value for field in self.saved_fields) or "none"),
            f"Failed field: {self.failed_field.value}",
        ]
        cause = self.__cause__
        details = getattr(cause, "technical_details", None)
        if callable(details):
            try:
                lines.append(str(details()))
            except Exception:  # noqa: BLE001 - форматирование не должно скрывать сбой
                pass
        elif cause is not None:
            lines.append(f"{type(cause).__name__}: {cause}")
        if self.refresh_error is not None:
            lines.append(
                "Failed to re-read identity: "
                f"{type(self.refresh_error).__name__}: {self.refresh_error}"
            )
        return "\n".join(lines)


class IdentityRefreshError(Exception):
    """Git Identity записан, но перечитать Local/Global/Effective не удалось."""

    def __init__(
        self,
        message: str,
        *,
        scope: IdentityScope,
        saved_fields: tuple[IdentityField, ...],
    ) -> None:
        super().__init__(message)
        self.scope = scope
        self.saved_fields = saved_fields

    def technical_details(self) -> str:
        lines = [
            str(self),
            f"Scope: {self.scope.value}",
            "Saved fields: "
            + (", ".join(field.value for field in self.saved_fields) or "none"),
        ]
        cause = self.__cause__
        details = getattr(cause, "technical_details", None)
        if callable(details):
            try:
                lines.append(str(details()))
            except Exception:  # noqa: BLE001
                pass
        elif cause is not None:
            lines.append(f"{type(cause).__name__}: {cause}")
        return "\n".join(lines)


class PartialPatchError(ValueError):
    """Ограниченный patch нельзя построить из текущего diff или выбора hunks.

    ``reason`` — код из ``domain.models.diff``, если причина в неподдерживаемом
    diff (binary, rename, truncated и т. п.); при некорректном выборе hunk он
    остаётся ``None``. Ошибка не запускает Git и не меняет индекс.
    """

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason


class PartialDiffStaleError(Exception):
    """Снимок diff устарел: source_fingerprint не совпал перед применением patch.

    Application заново читает diff непосредственно перед ``git apply`` и
    сравнивает отпечаток с тем, из которого пользователь выбирал hunk. При
    расхождении patch не применяется: Presentation обновляет diff и сообщает,
    что файл изменился. Index и рабочая директория остаются прежними.
    """

    def __init__(self, *, path: str) -> None:
        super().__init__(f"Diff source changed before applying patch: {path!r}")
        self.path = path

    def technical_details(self) -> str:
        return _partial_technical_details(self, path=self.path)


class PartialStageUnsupportedError(Exception):
    """Partial Stage/Unstage недоступен для этого файла или состояния.

    ``reason`` — стабильный код причины из ``domain.models.diff`` (binary,
    untracked, unmerged, ...). Ошибка возникает до запуска применяющей команды;
    полный Stage/Unstage остаётся доступен отдельно.
    """

    def __init__(self, *, path: str, reason: str) -> None:
        super().__init__(
            f"Partial stage is not supported for {path!r}: {reason}"
        )
        self.path = path
        self.reason = reason

    def technical_details(self) -> str:
        return _partial_technical_details(
            self, path=self.path, extra=(f"Reason: {self.reason}",)
        )


class PartialStageRefreshError(Exception):
    """Patch применён, но перечитать status и оба diff не удалось.

    Операция с индексом уже выполнена, поэтому повторять её автоматически
    запрещено. Presentation показывает «Операция выполнена, но обновить интерфейс
    не удалось» и предлагает перечитать изменения вручную (ТЗ 24).
    """

    def __init__(self, *, path: str, direction: PatchDirection) -> None:
        super().__init__(
            "Partial patch was applied, but status/diff refresh failed: "
            f"{direction.value} {path!r}"
        )
        self.path = path
        self.direction = direction

    def technical_details(self) -> str:
        return _partial_technical_details(
            self,
            path=self.path,
            extra=(f"Direction: {self.direction.value}",),
        )


def _partial_technical_details(
    error: BaseException, *, path: str, extra: tuple[str, ...] = ()
) -> str:
    """Технические подробности Partial Stage: путь, причина и исходный отказ Git."""
    lines = [str(error), f"Path: {path}", *extra]
    cause = error.__cause__
    if cause is not None:
        details = getattr(cause, "technical_details", None)
        if callable(details):
            try:
                lines.append(str(details()))
            except Exception:  # noqa: BLE001 - форматирование не должно скрывать сбой
                pass
        else:
            lines.append(f"{type(cause).__name__}: {cause}")
    return "\n".join(lines)


# --- Незавершённые Git-операции (FR-GITOPS-01–03, решение 79) ---


class OperationWriteBlockedError(Exception):
    """Действие записи отклонено: обнаружена незавершённая Git-операция.

    Проверка выполняется в фоновом worker непосредственно перед Git, а не
    только по состоянию UI. ``state`` — свежее обнаруженное состояние.
    """

    def __init__(self, state: GitOperationState) -> None:
        super().__init__(
            f"Git operation is in progress, write actions are blocked: "
            f"{state.kind.value}"
        )
        self.state = state

    def technical_details(self) -> str:
        lines = [
            str(self),
            f"Kind: {self.state.kind.value}",
            f"Conflicted paths: {len(self.state.conflicted_paths)}",
        ]
        if self.state.reason:
            lines.append(f"Reason: {self.state.reason}")
        return "\n".join(lines)


class OperationNotAvailableError(Exception):
    """Continue/Skip/Abort недоступны для текущего состояния операции.

    ``reason`` — стабильный код (``domain.models.operation.REASON_*``).
    До запуска Git состояние перечитывается, поэтому устаревшая кнопка не
    выполняет команду.
    """

    def __init__(self, *, reason: str) -> None:
        super().__init__(f"Git operation action is not available: {reason}")
        self.reason = reason

    def technical_details(self) -> str:
        return f"{self}\nReason: {self.reason}"


class OperationIncompleteError(Exception):
    """Git завершился, но операция осталась активной.

    Приложение не показывает успех: marker-файлы перечитаны, состояние
    остаётся блокирующим. ``state`` — фактическое состояние после команды.
    """

    def __init__(self, state: GitOperationState) -> None:
        super().__init__(
            "Git did not complete the operation: "
            f"{state.kind.value}, conflicts: {len(state.conflicted_paths)}"
        )
        self.state = state

    def technical_details(self) -> str:
        lines = [
            str(self),
            f"Kind: {self.state.kind.value}",
            f"Conflicted paths: {len(self.state.conflicted_paths)}",
        ]
        if self.state.reason:
            lines.append(f"Reason: {self.state.reason}")
        return "\n".join(lines)


class ConflictPathNotUnmergedError(ValueError):
    """Путь больше не входит в актуальный список unmerged-записей.

    Действие «Отметить разрешённым» разрешено только для пути из свежего
    ``git status``; произвольные и обычные файлы не индексируются.
    """

    def __init__(self, path: str) -> None:
        super().__init__(f"Path is not an unmerged conflict: {path!r}")
        self.path = path
