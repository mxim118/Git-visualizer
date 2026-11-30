"""Ошибки сценариев использования (Application).

Сообщения технические, на английском; русские тексты формирует Presentation по типу
исключения. Технические подробности для раздела «Подробнее» — ``technical_details()``;
исходная ошибка Git (если была) доступна через ``__cause__``.
"""

from pathlib import Path

from git_visualizer.domain.enums import IdentityField, IdentityScope
from git_visualizer.domain.models import GitIdentity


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
    """У текущей ветки нет настроенного upstream."""

    def __init__(self, branch_name: str) -> None:
        super().__init__(f"Branch has no configured upstream: {branch_name!r}")
        self.branch_name = branch_name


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
