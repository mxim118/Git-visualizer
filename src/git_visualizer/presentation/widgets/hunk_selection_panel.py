"""Слой выбора целого hunk поверх read-only панели diff.

Виджет не рисует и не редактирует diff: ``DiffView`` остаётся read-only, а выбор
hunk живёт здесь отдельным состоянием (решение 58). Панель получает уже
разобранный ``FileDiff``, показывает список hunks и одну кнопку действия; Git не
запускает. Состояния панели — disabled/selected/running/error/success — описаны
в ТЗ 24.

Панель не знает о конкретном репозитории: нажатие сообщает только индекс hunk.
Снимок diff (путь, секция, fingerprint) сопоставляет контроллер
``PartialStageController``, который передаёт запрос MainWindow.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style

from PySide6.QtCore import Signal
from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.enums import PatchDirection
from git_visualizer.domain.models import DiffHunk, FileDiff
from git_visualizer.presentation.partial_texts import (
    NO_HUNKS_TEXT,
    partial_action_text,
    partial_progress_text,
    partial_unavailable_text,
)

_PLACEHOLDER = "Выберите hunk"
_DEFAULT_COLOR = "#475569"
_ERROR_COLOR = "#b91c1c"
_SUCCESS_COLOR = "#15803d"


class HunkSelectionPanel(QWidget):
    """Компактная панель «выберите hunk → примените к индексу».

    ``show_file_diff`` заполняет список hunks и включает выбор; для
    неподдерживаемого diff ``show_unavailable`` показывает конкретную причину и
    выключает действие. ``set_running``/``set_error``/``set_success`` описывают
    выполнение операции. Кнопка действия сообщает ``hunk_action_requested``
    индексом выбранного hunk; других сигналов панель не испускает.
    """

    snapshot_changed = Signal()
    hunk_action_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hunk_selection_panel")

        self._file_diff: FileDiff | None = None
        self._staged = False
        self._running = False
        self._supported = False

        self.title_label = QLabel("Hunk")
        self.title_label.setObjectName("hunk_selection_title")
        self.title_label.setProperty("typographyRole", "heading")
        self.title_label.setStyleSheet("font-weight: 600;")

        self.combo = QuietComboBox(self)
        self.combo.setObjectName("hunk_selection_combo")
        self.combo.setMinimumContentsLength(12)
        self.combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.combo.currentIndexChanged.connect(self._on_hunk_changed)

        self.action_button = QPushButton(self)
        self.action_button.setObjectName("hunk_selection_button")
        self.action_button.clicked.connect(self._request_action)

        self.status_label = QLabel()
        self.status_label.setObjectName("hunk_selection_status")
        self.status_label.setWordWrap(True)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(self.title_label)
        row.addWidget(self.combo, 1)
        row.addWidget(self.action_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(row)
        layout.addWidget(self.status_label)

        self.clear()

    # --- публичное состояние ---

    @property
    def file_diff(self):
        return self._file_diff

    @property
    def staged(self):
        return self._staged

    @property
    def is_supported(self) -> bool:
        """Доступен ли частичный режим для показанного diff."""
        return self._supported

    @property
    def hunk_count(self) -> int:
        return self.combo.count() if self._supported else 0

    @property
    def selected_hunk_index(self) -> int | None:
        if not self._supported:
            return None
        index = self.combo.currentIndex()
        return index if index >= 0 else None

    @property
    def is_action_enabled(self) -> bool:
        return self.action_button.isEnabled()

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def status_text(self) -> str:
        return self.status_label.text()

    @property
    def action_text(self) -> str:
        return self.action_button.text()

    @property
    def direction(self) -> PatchDirection:
        return (
            PatchDirection.UNSTAGE if self._staged else PatchDirection.STAGE
        )

    def show_file_diff(self, file_diff: FileDiff, *, staged: bool) -> None:
        """Показывает hunks поддерживаемого diff и ждёт выбора пользователя."""
        self._file_diff = file_diff
        self._staged = staged
        self._running = False
        self._supported = file_diff.is_supported_for_partial
        self.action_button.setText(partial_action_text(self.direction))

        self.combo.blockSignals(True)
        self.combo.clear()
        if self._supported:
            for index, hunk in enumerate(file_diff.hunks):
                self.combo.addItem(_hunk_label(index, hunk), index)
            self.combo.setPlaceholderText(tr(_PLACEHOLDER))
            self.combo.setCurrentIndex(-1)
        self.combo.blockSignals(False)

        if not self._supported:
            self.combo.setEnabled(False)
            self.action_button.setEnabled(False)
            self.action_button.setToolTip(
                partial_unavailable_text(file_diff.unsupported_reason)
            )
            self._set_status(
                partial_unavailable_text(file_diff.unsupported_reason),
                _ERROR_COLOR,
            )
            self.show()
            self.snapshot_changed.emit()
            return

        self.combo.setEnabled(True)
        self.action_button.setToolTip(_action_tooltip(self.direction))
        self._set_status(_selection_hint(self.direction), _DEFAULT_COLOR)
        self._update_action()
        self.show()
        self.snapshot_changed.emit()

    def show_unavailable(self, message: str = NO_HUNKS_TEXT) -> None:
        """Показывает, что структурированного diff нет, и выключает действие."""
        self._file_diff = None
        self._running = False
        self._supported = False
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.blockSignals(False)
        self.combo.setEnabled(False)
        self.action_button.setEnabled(False)
        self.action_button.setToolTip(message)
        self._set_status(message, _ERROR_COLOR)
        self.show()
        self.snapshot_changed.emit()

    def clear(self) -> None:
        """Сбрасывает панель и скрывает её (diff закрыт или ещё не загружен)."""
        self._file_diff = None
        self._staged = False
        self._running = False
        self._supported = False
        self.combo.blockSignals(True)
        self.combo.clear()
        self.combo.blockSignals(False)
        self.combo.setEnabled(False)
        self.action_button.setEnabled(False)
        self.action_button.setText(partial_action_text(self.direction))
        self._set_status("", _DEFAULT_COLOR)
        self.hide()
        self.snapshot_changed.emit()

    def set_running(self) -> None:
        """Состояние выполнения: повторный запуск заблокирован."""
        self._running = True
        self.combo.setEnabled(False)
        self.action_button.setEnabled(False)
        self._set_status(partial_progress_text(self.direction), _DEFAULT_COLOR)
        self.snapshot_changed.emit()

    def set_error(self, message: str) -> None:
        """Показывает ошибку; действие остаётся выключенным до нового diff."""
        self._running = False
        self.action_button.setEnabled(False)
        self.combo.setEnabled(self._supported)
        self._set_status(message, _ERROR_COLOR)
        self.snapshot_changed.emit()

    def set_success(self, message: str) -> None:
        """Показывает успех после перечитывания status и обоих diff."""
        self._running = False
        self._set_status(message, _SUCCESS_COLOR)
        self._update_action()

    # --- внутренняя реализация ---

    def _on_hunk_changed(self, index: int) -> None:
        if not self._supported:
            return
        if index < 0:
            self._set_status(_selection_hint(self.direction), _DEFAULT_COLOR)
        else:
            self._set_status(
                tr('Выбран hunk {0} из {1}.', index + 1, self.combo.count()),
                _DEFAULT_COLOR,
            )
        self._update_action()

    def _update_action(self) -> None:
        self.action_button.setEnabled(
            self._supported
            and not self._running
            and self.combo.currentIndex() >= 0
        )

    def _request_action(self) -> None:
        if not self.action_button.isEnabled():
            return
        index = self.selected_hunk_index
        if index is None:
            return
        self.hunk_action_requested.emit(index)

    def _set_status(self, text: str, color: str) -> None:
        self.status_label.setText(text)
        toned_style(self.status_label, f"color: {color};")


def _hunk_label(index: int, hunk: DiffHunk) -> str:
    """Подпись hunk в списке: номер и исходный заголовок ``@@``."""
    return f"Hunk {index + 1}: {hunk.header}"


def _selection_hint(direction: PatchDirection) -> str:
    action = partial_action_text(direction)
    return (
        tr('Выберите целый hunk и нажмите «{0}»; рабочая директория не изменится.', action)
    )


def _action_tooltip(direction: PatchDirection) -> str:
    if direction is PatchDirection.UNSTAGE:
        return (
            tr('Убрать выбранный hunk из индекса, сохранив изменения рабочей директории')
        )
    return tr('Добавить выбранный hunk в индекс, не меняя рабочую директорию')
