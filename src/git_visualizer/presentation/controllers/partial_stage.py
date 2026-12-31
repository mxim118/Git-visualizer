"""Контроллер слоя выбора hunk поверх существующего ``DiffOverlay``.

Контроллер не рисует и не меняет index: он запоминает снимок, из которого
пользователь выбирает hunk (файл, секция, fingerprint), и передаёт наружу
неизменяемое описание выбора. Git-операцию запускает MainWindow через
``RepositoryController``; панель остаётся read-only по отношению к diff.

Такое разделение не меняет read-only поведение ``DiffView``: виджет diff
по-прежнему только показывает текст, а выбор hunk живёт в отдельном состоянии
(решение 58). ``DiffOverlay`` получает лишь нейтральный слот для панели действий.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from git_visualizer.domain.models import ChangedFile, Diff, FileDiff
from git_visualizer.domain.models.diff import UNSUPPORTED_RENAME_OR_COPY
from git_visualizer.presentation.partial_texts import (
    NO_HUNKS_TEXT,
    partial_unavailable_text,
)
from git_visualizer.presentation.widgets.hunk_selection_panel import (
    HunkSelectionPanel,
)


@dataclass(frozen=True, kw_only=True)
class HunkSelection:
    """Выбранный hunk вместе со снимком diff, к которому он относится.

    ``source_fingerprint`` — отпечаток ``FileDiff``, показанного пользователю.
    Application повторно читает diff и сравнивает отпечаток: если он изменился,
    patch не применяется.
    """

    changed_file: ChangedFile
    staged: bool
    hunk_index: int
    source_fingerprint: str


class PartialStageController(QObject):
    """Связывает панель выбора hunk с текущим diff и Application-запросом.

    ``show_diff`` вызывается после загрузки worktree diff; ``clear`` — при
    закрытии панели diff или открытии другого вида. ``hunk_action_requested``
    передаёт ``HunkSelection`` подписчику (MainWindow), который запускает
    фоновую операцию через ``RepositoryController``.
    """

    hunk_action_requested = Signal(object)  # HunkSelection

    def __init__(
        self,
        panel: HunkSelectionPanel,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._panel = panel
        self._changed_file: ChangedFile | None = None
        self._staged = False
        self._file_diff: FileDiff | None = None
        panel.hunk_action_requested.connect(self._on_hunk_action_requested)

    @property
    def panel(self) -> HunkSelectionPanel:
        return self._panel

    @property
    def selection(self) -> HunkSelection | None:
        """Текущий выбранный hunk или ``None``, если выбор недоступен."""
        if self._changed_file is None or self._file_diff is None:
            return None
        index = self._panel.selected_hunk_index
        if index is None:
            return None
        return HunkSelection(
            changed_file=self._changed_file,
            staged=self._staged,
            hunk_index=index,
            source_fingerprint=self._file_diff.source_fingerprint,
        )

    def show_diff(self, changed_file: ChangedFile, staged: bool, diff: Diff) -> None:
        """Показывает hunks загруженного diff или конкретную причину отказа."""
        self._changed_file = changed_file
        self._staged = staged
        self._file_diff = diff.partial
        if diff.partial is None:
            # Переименование/копирование показываются прежним diff-путём (нужны
            # оба пути), поэтому структуры hunks у них нет, но причина известна.
            if changed_file.old_path is not None:
                self._panel.show_unavailable(
                    partial_unavailable_text(UNSUPPORTED_RENAME_OR_COPY)
                )
            else:
                self._panel.show_unavailable(tr(NO_HUNKS_TEXT))
            return
        self._panel.show_file_diff(diff.partial, staged=staged)

    def clear(self) -> None:
        """Сбрасывает выбор и скрывает панель."""
        self._changed_file = None
        self._file_diff = None
        self._panel.clear()

    def set_running(self) -> None:
        self._panel.set_running()

    def set_error(self, message: str) -> None:
        self._panel.set_error(message)

    def set_success(self, message: str) -> None:
        self._panel.set_success(message)

    def _on_hunk_action_requested(self, hunk_index: int) -> None:
        selection = self.selection
        if selection is None or selection.hunk_index != hunk_index:
            return
        self.hunk_action_requested.emit(selection)
