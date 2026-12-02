"""Русские тексты Stash: подсказки доступности, ошибки и подтверждение Drop.

Нижние слои сообщают об ошибках по-английски; перевод и понятные пользователю
подсказки собраны в Presentation. Диалог подтверждения Drop показывает сообщение
записи и короткий hash (ТЗ 24.1), рабочая директория и индекс при Drop не меняются.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from git_visualizer.application.errors import (
    STASH_UNSUPPORTED_UNBORN,
    STASH_UNSUPPORTED_UNMERGED,
    InvalidStashMessageError,
    StashApplyConflictError,
    StashEmptyError,
    StashNotFoundError,
    StashUnsupportedStateError,
    StashWorktreeNotCleanError,
)
from git_visualizer.application.services.changes_service import StashPopResult
from git_visualizer.domain.models import StashEntry
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind
from git_visualizer.presentation.error_texts import user_message

_STASH_PROGRESS: dict[str, str] = {
    "create": "Сохранение изменений в Stash…",
    "apply": "Применение Stash…",
    "pop": "Применение Stash с удалением записи…",
    "drop": "Удаление записи Stash…",
}
_STASH_ERROR_TITLES: dict[str, str] = {
    "create": "Не удалось сохранить Stash",
    "show": "Не удалось загрузить содержимое Stash",
    "apply": "Не удалось применить Stash",
    "pop": "Не удалось применить Stash с удалением",
    "drop": "Не удалось удалить запись Stash",
}


def format_stash_date(value: datetime | None) -> str:
    """Дата записи Stash в местном времени; ``None`` — «дата неизвестна»."""
    if value is None:
        return "дата неизвестна"
    return value.astimezone().strftime("%d.%m.%Y %H:%M")


def stash_progress_text(operation: str) -> str:
    """Текст хода операции Stash для статусной строки."""
    return _STASH_PROGRESS.get(operation, "Выполняется операция со Stash…")


def stash_error_title(operation: str) -> str:
    """Заголовок ошибки операции Stash."""
    return _STASH_ERROR_TITLES.get(
        operation, "Не удалось выполнить операцию со Stash"
    )


def stash_availability_hint(
    *, has_head: bool, has_changes: bool, has_unmerged: bool
) -> str:
    """Причина, по которой Create Stash недоступен (пустая строка — доступен)."""
    if not has_head:
        return "Сначала создайте первый коммит — Stash станет доступен."
    if has_unmerged:
        return (
            "Нельзя сохранить Stash, пока в репозитории есть конфликтующие "
            "файлы."
        )
    if not has_changes:
        return "Нет изменений для сохранения."
    return ""


def stash_restore_unavailable_reason(
    *,
    has_head: bool,
    has_changes: bool,
    has_unmerged: bool,
    has_selection: bool,
) -> str:
    """Причина, по которой Apply/Pop недоступны (пустая строка — доступны)."""
    if not has_selection:
        return "Выберите запись Stash."
    if not has_head:
        return "Сначала создайте первый коммит."
    if has_unmerged:
        return (
            "Сначала разрешите конфликты: пока в репозитории есть unmerged-файлы, "
            "Apply и Pop недоступны."
        )
    if has_changes:
        return (
            "Перед восстановлением Stash сохраните или уберите текущие "
            "изменения: рабочая директория и индекс должны быть чистыми."
        )
    return ""


def stash_success_text(operation: str, result: object | None = None) -> str:
    """Итог успешной операции Stash.

    Для Pop с ``entry_removed=False`` возвращается частичный успех: изменения
    применены, но запись осталась; список будет перечитан, повторный Apply не
    выполняется автоматически (FR-STASH-05).
    """
    if operation == "create":
        return "Stash сохранён."
    if operation == "apply":
        return "Stash применён. Запись оставлена в списке."
    if operation == "pop":
        if isinstance(result, StashPopResult) and not result.entry_removed:
            return (
                "Stash применён, но запись не удалена из списка. Проверьте "
                "список и не применяйте изменения повторно."
            )
        return "Stash применён и удалён из списка."
    if operation == "drop":
        return "Запись Stash удалена."
    return "Операция со Stash выполнена."


def stash_pop_is_partial(result: object | None) -> bool:
    """Pop применился, но запись не удалилась — нужен отдельный показ частичного успеха."""
    return isinstance(result, StashPopResult) and not result.entry_removed


def stash_user_message(
    error: BaseException,
    *,
    operation: str,
    entry: StashEntry | None = None,
) -> str:
    """Понятное пользователю сообщение об отказе операции Stash.

    ``operation`` — ``"create"``, ``"show"``, ``"apply"``, ``"pop"`` или
    ``"drop"``. Для неопознанной ошибки Git основной текст остаётся общим, а
    команда и stderr доступны в разделе «Подробнее».
    """
    if isinstance(error, InvalidStashMessageError):
        return (
            "Сообщение Stash обязательно: введите одну строку текста. Сообщение "
            "не может быть пустым или состоять из пробелов."
        )
    if isinstance(error, StashEmptyError):
        return "Нет изменений для сохранения: рабочий каталог и индекс уже чисты."
    if isinstance(error, StashUnsupportedStateError):
        if error.reason == STASH_UNSUPPORTED_UNBORN:
            return (
                "Stash недоступен: сначала создайте первый коммит. Git не умеет "
                "сохранять Stash в репозитории без HEAD."
            )
        if error.reason == STASH_UNSUPPORTED_UNMERGED:
            return (
                "Нельзя сохранить Stash, пока в репозитории есть конфликтующие "
                "файлы. Разрешите конфликт в Git и повторите."
            )
        return "Stash недоступен в текущем состоянии репозитория."
    if isinstance(error, StashNotFoundError):
        return (
            f"Запись Stash «{error.entry.message}» больше не существует или "
            "изменилась. Обновите список Stash и повторите: другие записи не "
            "затрагивались."
        )
    if isinstance(error, StashApplyConflictError):
        return (
            "При восстановлении Stash возник конфликт. Сохранённая запись "
            "оставлена в списке; конфликтующие файлы показаны в Changes. "
            "Разрешите конфликт в Git — приложение не выполняет Abort, Reset или "
            "автоматическое применение."
        )
    if isinstance(error, StashWorktreeNotCleanError):
        return (
            "Перед восстановлением Stash сохраните или уберите текущие "
            "изменения: Apply и Pop доступны только при чистой рабочей "
            "директории и индексе."
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.MERGE_CONFLICT:
            return (
                "При восстановлении Stash возник конфликт. Сохранённая запись "
                "оставлена в списке; конфликтующие файлы показаны в Changes."
            )
        if error.kind is GitErrorKind.UNMERGED_FILES:
            return (
                "Операция со Stash невозможна: в индексе есть неразрешённые "
                "конфликты. Разрешите их в Git и повторите."
            )
        if error.kind is GitErrorKind.DIRTY_WORKTREE:
            return (
                "Перед восстановлением Stash сохраните или уберите текущие "
                "изменения: рабочая директория и индекс должны быть чистыми."
            )
        if error.kind is GitErrorKind.INDEX_LOCKED:
            return user_message(error)
        label = {
            "create": "сохранить Stash",
            "show": "прочитать содержимое Stash",
            "apply": "применить Stash",
            "pop": "применить и удалить Stash",
            "drop": "удалить запись Stash",
        }.get(operation, "выполнить операцию со Stash")
        return (
            f"Git не смог {label} (код {error.returncode}). Технические "
            "подробности доступны в разделе «Подробнее»."
        )
    return user_message(error)


@dataclass(frozen=True, kw_only=True)
class StashDropConfirmation:
    """Тексты диалога подтверждения Drop; сам диалог показывает MainWindow."""

    title: str
    question: str
    warning: str
    details: str


def stash_drop_confirmation(entry: StashEntry) -> StashDropConfirmation:
    """Подтверждение Drop с сообщением записи и коротким hash (ТЗ 24.1).

    Подтверждение заранее не установлено. В диалоге явно сказано, что рабочая
    директория и индекс не меняются, а удаляется только выбранная запись.
    """
    message = entry.message.strip() or "без сообщения"
    return StashDropConfirmation(
        title="Удаление записи Stash",
        question=f"Удалить запись Stash «{message}» ({entry.short_hash})?",
        warning=(
            "Запись будет удалена из списка Stash без возможности восстановить её "
            "в приложении. Рабочая директория и индекс не изменятся, другие "
            "записи Stash останутся на месте."
        ),
        details="\n".join(
            [
                f"Selector: {entry.selector}",
                f"Hash: {entry.commit_hash}",
                f"Сообщение: {entry.message}",
                f"Дата: {format_stash_date(entry.created_at)}",
                "Git: git stash drop <selector>",
            ]
        ),
    )
