"""Ввод источника и назначения Clone с состоянием фоновой задачи."""
from git_visualizer.localization import tr

from pathlib import Path

from git_visualizer.presentation.widgets.action_feedback import show_action_feedback
from git_visualizer.presentation.widgets.action_menu import command_icon

from git_visualizer.presentation.widgets.window_style import style_dialog_button, dialog_layout

from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox, QuietSpinBox

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QToolButton,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QWidget,
)

from git_visualizer.application.services.repository_service import suggest_clone_directory_name
from git_visualizer.presentation.error_texts import clone_user_message
from git_visualizer.domain.models.clone import CloneOptions, CloneScope


class CloneRepositoryDialog(QDialog):
    clone_requested = Signal(str, str)
    advanced_clone_requested = Signal(str, str, object)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("clone_repository_dialog")
        self.setWindowTitle(tr('Клонировать репозиторий'))
        self.setMinimumWidth(550)
        self._running = False
        self._selected_parent: Path | None = None

        self.source_edit = QLineEdit(self)
        self.source_edit.setObjectName("clone_source")
        self.destination_edit = QLineEdit(self)
        self.destination_edit.setObjectName("clone_destination")
        self.destination_edit.setPlaceholderText(tr('Полный путь к новой папке'))
        self.parent_button = QPushButton(tr('Выбрать родительскую папку…'), self)
        self.parent_button.clicked.connect(self._choose_parent)
        destination_row = QHBoxLayout()
        destination_row.addWidget(self.destination_edit, 1)
        destination_row.addWidget(self.parent_button)

        form = QFormLayout()
        form.addRow(tr('URL или путь источника'), self.source_edit)
        form.addRow(tr('Папка назначения'), destination_row)

        self.status_label = QLabel(self)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.hide()

        self.progress = QProgressBar(self)
        self.progress.setRange(0, 0)
        self.progress.setAccessibleName(tr('Клонирование репозитория'))
        self.progress.hide()

        buttons = QDialogButtonBox(self)
        self.clone_button = buttons.addButton(tr('Клонировать'), QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_button = buttons.addButton(tr('Отмена'), QDialogButtonBox.ButtonRole.RejectRole)
        style_dialog_button(self.clone_button, role="primary")
        self.clone_button.setDefault(True)
        buttons.accepted.connect(self._request_clone)
        buttons.rejected.connect(self.reject)

        layout = dialog_layout(self)
        layout.addLayout(form)
        self.options_toggle = QToolButton(self)
        self.options_toggle.setText(tr('Параметры'))
        self.options_toggle.setCheckable(True)
        self.options_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.refresh_appearance()
        layout.addWidget(self.options_toggle)
        self.options_panel = QWidget(self)
        option_form = QFormLayout(self.options_panel)
        self.branch_edit = QLineEdit(self)
        self.branch_edit.setPlaceholderText(tr('HEAD источника'))
        self.depth_spin = QuietSpinBox(self)
        self.depth_spin.setRange(0, 10000)
        self.depth_spin.setSpecialValueText(tr('Полная история'))
        self.scope_combo = QuietComboBox(self)
        self.scope_combo.addItem(tr('По умолчанию Git'), CloneScope.DEFAULT)
        self.scope_combo.addItem(tr('Только одна ветка'), CloneScope.SINGLE)
        self.scope_combo.addItem(tr('Все ветки'), CloneScope.ALL)
        option_form.addRow(tr('Имя ветки'), self.branch_edit)
        option_form.addRow(tr('Глубина'), self.depth_spin)
        option_form.addRow(tr('Область веток'), self.scope_combo)
        self.options_panel.hide()
        layout.addWidget(self.options_panel)
        self.advanced_note = QLabel(self)
        self.advanced_note.setWordWrap(True)
        self.advanced_note.setTextFormat(Qt.TextFormat.PlainText)
        self.advanced_note.hide()
        layout.addWidget(self.advanced_note)
        self.options_toggle.toggled.connect(self._toggle_options)
        self.branch_edit.textChanged.connect(self._update_options_note)
        self.depth_spin.valueChanged.connect(self._update_options_note)
        self.scope_combo.currentIndexChanged.connect(self._update_options_note)
        layout.addWidget(self.status_label)
        layout.addWidget(self.progress)
        layout.addWidget(buttons)
        self.source_edit.textChanged.connect(self._suggest_destination)
        self.destination_edit.textEdited.connect(self._destination_edited)

    @property
    def is_running(self) -> bool:
        return self._running

    def start_clone(self, destination: str) -> None:
        self._set_running(True)
        self.status_label.setText(tr('Клонирование репозитория…\n{0}', destination))
        self.status_label.show()

    def clone_succeeded(self) -> None:
        self._set_running(False)
        self.accept()

    def clone_failed(self, error: BaseException) -> None:
        self._set_running(False)
        self.status_label.setText(
            clone_user_message(error, destination=self.destination_edit.text())
        )
        self.status_label.show()
        show_action_feedback(self, tr('Не удалось клонировать'), self.status_label.text())

    def done(self, result: int) -> None:
        if not self._running:
            super().done(result)

    def reject(self) -> None:
        if not self._running:
            super().reject()
        else:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения клонирования.'))

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self._running:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения клонирования.'))
            event.ignore()
        else:
            super().closeEvent(event)

    def _set_running(self, running: bool) -> None:
        self._running = running
        for widget in (
            self.source_edit, self.destination_edit, self.parent_button,
            self.clone_button, self.cancel_button, self.options_toggle,
            self.branch_edit, self.depth_spin, self.scope_combo,
        ):
            widget.setEnabled(not running)
        self.progress.setVisible(running)

    def _choose_parent(self) -> None:
        parent = QFileDialog.getExistingDirectory(
            self,
            tr('Выберите родительскую папку для клона'),
            str(self._selected_parent or Path.home()),
        )
        if parent:
            self._selected_parent = Path(parent)
            self._suggest_destination(self.source_edit.text())
            self.destination_edit.setFocus()
            destination = self.destination_edit.text()
            name = Path(destination).name
            self.destination_edit.setSelection(len(destination) - len(name), len(name))

    def _suggest_destination(self, source: str) -> None:
        if self._selected_parent is not None:
            name = suggest_clone_directory_name(source)
            if name:
                destination = str(self._selected_parent / name)
            else:
                destination = str(self._selected_parent / tr('новая папка'))
            self.destination_edit.setText(destination)

    def _destination_edited(self, _: str) -> None:
        self._selected_parent = None

    def _toggle_options(self, opened):
        self.options_panel.setVisible(opened)
        self.refresh_appearance()

    def refresh_appearance(self):
        glyph = "chevron-down" if self.options_toggle.isChecked() else "chevron-right"
        self.options_toggle.setIcon(command_icon(glyph))

    def options(self):
        return CloneOptions(branch=self.branch_edit.text() or None,
                            depth=self.depth_spin.value() or None,
                            scope=self.scope_combo.currentData())

    def _update_options_note(self, *_):
        opts=self.options()
        self.options_toggle.setText(tr('Параметры (заданы)') if opts.advanced else tr('Параметры'))
        scope = (tr('Только одна ветка (в том числе при глубине по умолчанию Git).') if opts.single
                 else tr('Все ветки.'))
        self.advanced_note.setText(
            scope+tr(' Расширенное клонирование: только Git-данные. LFS-указатели останутся указателями; содержимое LFS не скачивается. Без импорта Git-шаблонов; неизвестные hooks/filters отклоняются. При невозможности безопасной проверки новая папка может остаться неполной.'))
        self.advanced_note.setVisible(opts.advanced)

    def _request_clone(self) -> None:
        if not self._running:
            self.depth_spin.interpretText()
            opts=self.options()
            source,destination=self.source_edit.text(),self.destination_edit.text()
            if opts.advanced:
                self.advanced_clone_requested.emit(source,destination,opts)
            else:
                self.clone_requested.emit(source,destination)
