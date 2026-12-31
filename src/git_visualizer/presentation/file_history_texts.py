"""Русские тексты истории одного файла (FR-HIST-10).

История файла показывает записи от нового коммита к старому: дату, автора,
subject, статус и путь в соответствующей версии. Запись без определённого
изменения (``change_type=None``) отображается как «изменение при слиянии», и diff
для неё не предлагается. Подписи статусов и отображение пути общие с списком
файлов сравнения и diff, чтобы формулировки не расходились.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from datetime import datetime

from git_visualizer.domain.models import Commit, FileHistoryEntry
from git_visualizer.presentation.comparison_texts import change_label

MERGE_CHANGE_TEXT = "изменение при слиянии"
EMPTY_HISTORY_TEXT = (
    "У файла нет истории в доступной части ancestry выбранного коммита."
)
NO_DIFF_FOR_MERGE_TEXT = (
    "Для изменения при слиянии diff не предлагается: Git не сообщил изменение "
    "пути относительно первого родителя."
)


def file_history_overlay_title() -> str:
    """Заголовок окна истории файла."""
    return tr('История файла')


def file_history_path_text(path: str) -> str:
    """Строка с путём файла, для которого запрошена история."""
    return tr('Файл: {0}', path)


def file_history_start_text(commit: Commit) -> str:
    """Стартовый коммит истории: короткий hash и subject."""
    return tr('Стартовый коммит: {0} — {1}', commit.short_hash, commit.subject)


def file_history_status_text(entry: FileHistoryEntry) -> str:
    """Статус изменения записи; без изменения — «изменение при слиянии»."""
    if entry.change_type is None:
        return tr(MERGE_CHANGE_TEXT)
    return change_label(entry.change_type)


def file_history_entry_path_text(entry: FileHistoryEntry) -> str:
    """Путь в соответствующей версии; для rename/copy — «старый → новый»."""
    if entry.old_path:
        return f"{entry.old_path} → {entry.path}"
    return entry.path


def file_history_date_text(value: datetime) -> str:
    """Дата записи истории файла в местном времени."""
    return value.astimezone().strftime("%d.%m.%Y %H:%M")


def file_history_count_text(count: int) -> str:
    """Строка о количестве загруженных записей."""
    return tr('Записей: {0}', count)
