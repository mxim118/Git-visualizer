"""Немодальное окно Git Identity: Local, Global и Effective.

Виджет не запускает Git. Он показывает прочитанные значения, проверяет поля до
отправки и только испускает запросы ``local_save_requested``/
``global_save_requested``; чтение и запись выполняет Application Service через
порт. Effective-значения только для чтения, System scope не показывается.
Сохранение Global требует отдельного подтверждения о влиянии на другие
репозитории пользователя.
"""

from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models import GitIdentity

_EMPTY_VALUE = "Не задано"
_INFO_COLOR = "#64748b"
_OPERATION_COLOR = "#2563eb"
_RESULT_COLOR = "#15803d"
_ERROR_COLOR = "#b91c1c"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class IdentityDialog(QDialog):
    """Окно просмотра и изменения Local/Global Git Identity."""

    local_save_requested = Signal(str, str)  # имя, email
    global_save_requested = Signal(str, str)  # имя, email

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("identity_dialog")
        self.setWindowTitle("Git Identity")
        self.setModal(False)
        self.resize(640, 600)

        self._busy = False
        self._identity: GitIdentity | None = None

        title = QLabel("Git Identity", self)
        title.setObjectName("identity_title")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        hint = QLabel(
            "Local хранится в текущем репозитории и имеет приоритет над Global. "
            "Effective — значения, которые Git применит при создании коммита; "
            "они только для чтения. System scope приложение не показывает и не "
            "изменяет.",
            self,
        )
        hint.setObjectName("identity_hint")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {_INFO_COLOR};")

        self.local_group = QGroupBox("Local (текущий репозиторий)", self)
        self.local_group.setObjectName("identity_local_group")
        self.local_name_edit = self._make_edit(
            "identity_local_name", _EMPTY_VALUE
        )
        self.local_email_edit = self._make_edit(
            "identity_local_email", _EMPTY_VALUE
        )
        self.local_save_button = self._make_save_button(
            "Сохранить Local", "identity_local_save_button"
        )
        self.local_save_button.clicked.connect(self._on_local_save)
        _fill_identity_group(
            self.local_group,
            self.local_name_edit,
            self.local_email_edit,
            self.local_save_button,
            hint=(
                "Изменяет user.name и user.email только для открытого "
                "репозитория и не затрагивает Global."
            ),
        )

        self.global_group = QGroupBox(
            "Global (все репозитории пользователя)", self
        )
        self.global_group.setObjectName("identity_global_group")
        self.global_name_edit = self._make_edit(
            "identity_global_name", _EMPTY_VALUE
        )
        self.global_email_edit = self._make_edit(
            "identity_global_email", _EMPTY_VALUE
        )
        self.global_save_button = self._make_save_button(
            "Сохранить Global", "identity_global_save_button"
        )
        self.global_save_button.clicked.connect(self._on_global_save)
        _fill_identity_group(
            self.global_group,
            self.global_name_edit,
            self.global_email_edit,
            self.global_save_button,
            hint=(
                "Изменение затронет другие репозитории пользователя: они будут "
                "использовать новые значения, если у них не задан Local. "
                "Потребуется отдельное подтверждение."
            ),
        )

        self.effective_group = QGroupBox("Effective (только чтение)", self)
        self.effective_group.setObjectName("identity_effective_group")
        self.effective_name_edit = self._make_edit(
            "identity_effective_name", _EMPTY_VALUE
        )
        self.effective_email_edit = self._make_edit(
            "identity_effective_email", _EMPTY_VALUE
        )
        for edit in (self.effective_name_edit, self.effective_email_edit):
            edit.setReadOnly(True)
            edit.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            edit.setText(_EMPTY_VALUE)
        effective_form = QFormLayout(self.effective_group)
        effective_form.setContentsMargins(12, 18, 12, 12)
        effective_form.setSpacing(8)
        effective_form.addRow("Имя (user.name):", self.effective_name_edit)
        effective_form.addRow("Email (user.email):", self.effective_email_edit)
        effective_hint = QLabel(
            "Значения вычисляет Git с учётом приоритетов областей; изменить их "
            "нельзя.",
            self.effective_group,
        )
        effective_hint.setObjectName("identity_effective_hint")
        effective_hint.setWordWrap(True)
        effective_hint.setStyleSheet(f"color: {_INFO_COLOR};")
        effective_form.addRow(effective_hint)

        self.status_label = QLabel(self)
        self.status_label.setObjectName("identity_status")
        self.status_label.setWordWrap(True)
        self.status_label.hide()

        self.close_button = QPushButton("Закрыть", self)
        self.close_button.setObjectName("identity_close_button")
        self.close_button.clicked.connect(self.reject)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.addStretch(1)
        actions.addWidget(self.close_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(12)
        layout.addWidget(title)
        layout.addWidget(hint)
        layout.addWidget(self.local_group)
        layout.addWidget(self.global_group)
        layout.addWidget(self.effective_group)
        layout.addWidget(self.status_label)
        layout.addLayout(actions)

        for edit in (
            self.local_name_edit,
            self.local_email_edit,
            self.global_name_edit,
            self.global_email_edit,
        ):
            edit.textChanged.connect(self._update_actions)

        self._update_actions()

    # --- публичный интерфейс ---

    def set_identity(self, identity: GitIdentity) -> None:
        """Показывает прочитанные значения; отсутствующий ключ — «Не задано»."""
        self._identity = identity
        self._set_optional(self.local_name_edit, identity.local.name)
        self._set_optional(self.local_email_edit, identity.local.email)
        self._set_optional(
            self.global_name_edit, identity.global_scope.name
        )
        self._set_optional(
            self.global_email_edit, identity.global_scope.email
        )
        self.effective_name_edit.setText(
            identity.effective.name or _EMPTY_VALUE
        )
        self.effective_email_edit.setText(
            identity.effective.email or _EMPTY_VALUE
        )
        self._update_actions()

    def set_busy(self, busy: bool, message: str | None = None) -> None:
        """Блокирует поля и действия на время чтения/сохранения."""
        self._busy = busy
        for group in (
            self.local_group,
            self.global_group,
            self.effective_group,
        ):
            group.setEnabled(not busy)
        self.close_button.setEnabled(not busy)
        if busy:
            self._set_status(message or "Выполняется операция Git…", color=_OPERATION_COLOR)
        self._update_actions()

    def show_status(self, text: str, *, error: bool = False) -> None:
        """Показывает итог операции или её ошибку."""
        self._set_status(text, color=_ERROR_COLOR if error else _RESULT_COLOR)

    def clear_status(self) -> None:
        self.status_label.clear()
        self.status_label.hide()

    @property
    def identity(self) -> GitIdentity | None:
        """Последние показанные значения (None, пока окно не загружено)."""
        return self._identity

    @property
    def is_busy(self) -> bool:
        return self._busy

    # --- действия ---

    def _on_local_save(self) -> None:
        if self._busy or not self._local_values_valid():
            return
        self.local_save_requested.emit(
            self.local_name_edit.text().strip(),
            self.local_email_edit.text().strip(),
        )

    def _on_global_save(self) -> None:
        if self._busy or not self._global_values_valid():
            return
        if not self._confirm_global_save():
            return
        self.global_save_requested.emit(
            self.global_name_edit.text().strip(),
            self.global_email_edit.text().strip(),
        )

    def _confirm_global_save(self) -> bool:
        """Подтверждение влияния Global-изменения на другие репозитории."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Изменение Global Git Identity")
        box.setText("Сохранить Global user.name и user.email?")
        box.setInformativeText(
            "Изменение Global Git Identity затронет другие репозитории "
            "пользователя: они будут использовать новые значения, если у них "
            "не задан Local. Local-значения открытого репозитория не изменятся "
            "и продолжат иметь приоритет.\n\n"
            f"Имя: {self.global_name_edit.text().strip()}\n"
            f"Email: {self.global_email_edit.text().strip()}"
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        # По умолчанию — «Нет»: случайный Enter не меняет global config.
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    # --- внутренняя реализация ---

    def _make_edit(self, object_name: str, placeholder: str) -> QLineEdit:
        edit = QLineEdit(self)
        edit.setObjectName(object_name)
        edit.setPlaceholderText(placeholder)
        return edit

    def _make_save_button(self, text: str, object_name: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(object_name)
        return button

    @staticmethod
    def _set_optional(edit: QLineEdit, value: str | None) -> None:
        edit.setText(value or "")

    def _local_values_valid(self) -> bool:
        return self._is_valid(self.local_name_edit.text()) and self._is_valid(
            self.local_email_edit.text()
        )

    def _global_values_valid(self) -> bool:
        return self._is_valid(
            self.global_name_edit.text()
        ) and self._is_valid(self.global_email_edit.text())

    @staticmethod
    def _is_valid(value: str) -> bool:
        """Пустые/пробельные значения и управляющие символы недопустимы."""
        if _CONTROL_CHARS.search(value):
            return False
        return bool(value.strip())

    def _update_actions(self) -> None:
        ready = not self._busy
        local_valid = self._local_values_valid()
        global_valid = self._global_values_valid()
        self.local_save_button.setEnabled(ready and local_valid)
        self.global_save_button.setEnabled(ready and global_valid)
        self.local_save_button.setToolTip(
            "Сохранить user.name и user.email только для текущего репозитория."
            if local_valid
            else "Заполните имя и email: пустые значения и переводы строк недопустимы."
        )
        self.global_save_button.setToolTip(
            "Сохранить user.name и user.email для всех репозиториев пользователя. "
            "Потребуется подтверждение."
            if global_valid
            else "Заполните имя и email: пустые значения и переводы строк недопустимы."
        )
        self.close_button.setEnabled(ready)

    def _set_status(self, text: str, *, color: str) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color};")
        self.status_label.setToolTip(text)
        self.status_label.show()


def _fill_identity_group(
    group: QGroupBox,
    name_edit: QLineEdit,
    email_edit: QLineEdit,
    save_button: QPushButton,
    *,
    hint: str,
) -> None:
    """Создаёт форму группы Local/Global: поля, подсказку и кнопку сохранения."""
    layout = QVBoxLayout(group)
    layout.setContentsMargins(12, 18, 12, 12)
    layout.setSpacing(8)

    hint_label = QLabel(hint, group)
    hint_label.setWordWrap(True)
    hint_label.setStyleSheet(f"color: {_INFO_COLOR};")
    layout.addWidget(hint_label)

    form = QFormLayout()
    form.setSpacing(8)
    form.addRow("Имя (user.name):", name_edit)
    form.addRow("Email (user.email):", email_edit)
    layout.addLayout(form)
    layout.addWidget(save_button, 0, Qt.AlignmentFlag.AlignRight)
