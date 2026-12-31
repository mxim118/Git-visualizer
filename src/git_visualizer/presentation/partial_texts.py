"""Русские тексты Partial Stage/Unstage (FR-CHANGES-08–10, решение 50).

Причины недоступности приходят из Domain стабильными кодами и не вычисляются по
тексту diff в Presentation. Здесь же собраны подписи действий и состояний, чтобы
панель выбора hunk, строка состояния и диалоги ошибок говорили одинаково.
"""

from __future__ import annotations
from git_visualizer.localization import tr, translated_static

from git_visualizer.domain.enums import PatchDirection
from git_visualizer.domain.models.diff import (
    UNSUPPORTED_AMBIGUOUS,
    UNSUPPORTED_BINARY,
    UNSUPPORTED_DELETED,
    UNSUPPORTED_EMPTY,
    UNSUPPORTED_RENAME_OR_COPY,
    UNSUPPORTED_SUBMODULE,
    UNSUPPORTED_TRUNCATED,
    UNSUPPORTED_TYPE_CHANGED,
    UNSUPPORTED_UNBORN,
    UNSUPPORTED_UNMERGED,
    UNSUPPORTED_UNTRACKED,
)

PATCH_ACTION_TEXT = "Stage hunk"
UNPATCH_ACTION_TEXT = "Unstage hunk"
NO_HUNKS_TEXT = "В diff нет hunks для частичной индексации."

_REASON_LABELS: dict[str, str] = {
    UNSUPPORTED_BINARY: "бинарный файл",
    UNSUPPORTED_UNTRACKED: "неотслеживаемый файл",
    UNSUPPORTED_UNMERGED: "конфликтующий файл (unmerged)",
    UNSUPPORTED_DELETED: "файл удалён",
    UNSUPPORTED_RENAME_OR_COPY: "переименование или копирование файла",
    UNSUPPORTED_TYPE_CHANGED: "смена типа файла",
    UNSUPPORTED_SUBMODULE: "submodule",
    UNSUPPORTED_AMBIGUOUS: "неоднозначная структура diff",
    UNSUPPORTED_TRUNCATED: "diff обрезан по лимиту 200 000 символов",
    UNSUPPORTED_EMPTY: "в diff нет текстовых изменений",
    UNSUPPORTED_UNBORN: (
        "в репозитории нет HEAD; используйте обычный Unstage всего файла"
    ),
}


def unsupported_reason_text(reason: str | None) -> str:
    """Понятная причина отключения частичного режима по стабильному коду."""
    return translated_static(_REASON_LABELS).get(reason or "", tr('тип изменения не поддерживается'))


def partial_unavailable_text(reason: str | None) -> str:
    """Строка состояния панели, когда выбор hunks недоступен."""
    return tr('Частичная индексация недоступна: {0}.', unsupported_reason_text(reason))


def partial_action_text(direction: PatchDirection) -> str:
    """Подпись кнопки действия для выбранного направления."""
    return UNPATCH_ACTION_TEXT if direction is PatchDirection.UNSTAGE else PATCH_ACTION_TEXT


def partial_progress_text(direction: PatchDirection) -> str:
    """Текст состояния во время выполнения операции."""
    if direction is PatchDirection.UNSTAGE:
        return tr('Удаление hunk из индекса…')
    return tr('Добавление hunk в индекс…')


def partial_success_text(direction: PatchDirection, *, hunk_index: int) -> str:
    """Итог успешной операции после перечитывания status и обоих diff."""
    action = tr('убран из индекса') if direction is PatchDirection.UNSTAGE else tr('добавлен в индекс')
    return f"Hunk {hunk_index + 1} {action}."


def stale_diff_text() -> str:
    """Сообщение об устаревшем снимке: patch не применён."""
    return (
        tr('Изменения файла успели измениться. Diff обновлён: выберите hunk заново и повторите.')
    )


def refresh_after_success_error_text() -> str:
    """Операция выполнена, но интерфейс не удалось обновить."""
    return (
        tr('Операция выполнена, но обновить интерфейс не удалось. Повторять изменяющую операцию автоматически нельзя — обновите изменения.')
    )
