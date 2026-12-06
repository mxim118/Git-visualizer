"""Модели истории одного файла (FR-HIST-10).

``FileHistoryEntry`` описывает одну запись истории файла: коммит, изменение
относительно его первого родителя и путь в этой версии. ``change_type=None``
означает, что Git не сообщил изменение пути для этого коммита (merge-коммит без
блока статусов): интерфейс показывает такую запись как «изменение при слиянии» и
не предлагает diff.

Модель лежит в Domain, потому что её возвращает порт ``GitRepositoryPort``, а
Infrastructure не может импортировать Application (ТЗ §41, решение 76).
"""

from dataclasses import dataclass

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models.commit import Commit


@dataclass(frozen=True, kw_only=True)
class FileHistoryEntry:
    """Одна запись истории файла от нового коммита к старому.

    * ``commit`` — коммит, в котором файл менялся;
    * ``change_type`` — изменение относительно первого родителя коммита;
      ``None`` — Git не сообщил изменение (merge-коммит без блока статусов);
    * ``path`` — путь файла в этой версии (для rename — имя после переименования);
    * ``old_path`` — путь до переименования/копирования, если Git его сообщил.
    """

    commit: Commit
    change_type: FileChangeType | None
    path: str
    old_path: str | None = None
