"""Ввод источника и назначения Clone с состоянием фоновой задачи."""

from pathlib import Path

from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.application.services.repository_service import suggest_clone_directory_name
from git_visualizer.presentation.error_texts import clone_user_message


class CloneRepositoryDialog(QDialog):
    clone_requested = Signal(str, str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("clone_repository_dialog")
        self.setWindowTitle("Клонировать репозиторий")
        self.setMinimumWidth(550)
        self._running = False
        self._selected_parent: Path | None = None

        self.source_edit = QLineEdit(self)
        self.source_edit.setObjectName("clone_source")
        self.destination_edit = QLineEdit(self)
        self.destination_edit.setObjectName("clone_destination")
        self.destination_edit.setPlaceholderText("Полный путь к новой папке")
        self.parent_button = QPushButton("Выбрать родительскую папку…", self)
        self.parent_button.clicked.connect(self._choose_parent)
        destination_row = QHBoxLayout()
        destination_row.addWidget(self.destination_edit, 1)
        destination_row.addWidget(self.parent_button)

        form = QFormLayout()
        form.addRow("URL или путь источника", self.source_edit)
        form.addRow("Папка назначения", destination_row)

        self.status_label = QLabel(self)
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.hide()

        self.progress = QProgressBar(self)
        self.progress.setRange(0, 0)
        self.progress.setAccessibleName("Клонирование репозитория")
        self.progress.hide()

        buttons = QDialogButtonBox(self)
        self.clone_button = buttons.addButton("Клонировать", QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_button = buttons.addButton("Отмена", QDialogButtonBox.ButtonRole.RejectRole)
        self.clone_button.setDefault(True)
        buttons.accepted.connect(self._request_clone)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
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
        self.status_label.setText(f"Клонирование репозитория…\n{destination}")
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
        show_action_feedback(self, "Не удалось клонировать", self.status_label.text())

    def done(self, result: int) -> None:
        if not self._running:
            super().done(result)

    def reject(self) -> None:
        if not self._running:
            super().reject()
        else:
            show_action_feedback(self, "Окно нельзя закрыть", "Дождитесь завершения клонирования.")

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self._running:
            show_action_feedback(self, "Окно нельзя закрыть", "Дождитесь завершения клонирования.")
            event.ignore()
        else:
            super().closeEvent(event)

    def _set_running(self, running: bool) -> None:
        self._running = running
        for widget in (
            self.source_edit, self.destination_edit, self.parent_button,
            self.clone_button, self.cancel_button,
        ):
            widget.setEnabled(not running)
        self.progress.setVisible(running)

    def _choose_parent(self) -> None:
        parent = QFileDialog.getExistingDirectory(
            self,
            "Выберите родительскую папку для клона",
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
                destination = str(self._selected_parent / "новая папка")
            self.destination_edit.setText(destination)

    def _destination_edited(self, _: str) -> None:
        self._selected_parent = None

    def _request_clone(self) -> None:
        if not self._running:
            self.clone_requested.emit(self.source_edit.text(), self.destination_edit.text())
