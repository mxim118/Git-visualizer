"""Окно создания локальной tracking branch (FR-BRANCH-08).

Виджет не запускает Git: он только собирает имя новой локальной ветки.
Remote-tracking ветка и предложенное короткое имя уже известны; пользователь
может изменить имя. Проверка имени через ``git check-ref-format --branch``,
создание ветки и переключение выполняются в Application при подтверждении.
Сеть не используется: remote-tracking ref должен быть получен существующим Fetch.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style

from git_visualizer.presentation.widgets.window_style import style_dialog_button, dialog_layout

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QWidget,
)

from git_visualizer.domain.models import Branch

_INFO_COLOR = "#64748b"


class CreateTrackingBranchDialog(QDialog):
    """Имя локальной ветки, которая будет отслеживать remote-tracking ветку."""

    def __init__(
        self,
        *,
        remote_branch: Branch,
        suggested_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._remote_branch = remote_branch
        self.setObjectName("create_tracking_branch_dialog")
        self.setWindowTitle(tr('Новая tracking branch'))
        self.setModal(True)
        self.setMinimumWidth(480)

        title = QLabel(tr('Новая локальная tracking branch'), self)
        title.setObjectName("create_tracking_branch_title")
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        self.remote_label = QLabel(
            tr('Remote-tracking ветка: {0}', remote_branch.name), self
        )
        self.remote_label.setObjectName("create_tracking_branch_remote_label")
        self.remote_label.setToolTip(remote_branch.ref_name)

        name_label = QLabel(tr('Имя локальной ветки:'), self)
        name_label.setObjectName("create_tracking_branch_name_label")

        self.name_edit = QLineEdit(self)
        self.name_edit.setObjectName("create_tracking_branch_name_edit")
        self.name_edit.setPlaceholderText(tr('Например, feature/new'))
        self.name_edit.setAccessibleName(tr('Имя локальной отслеживающей ветки'))
        self.name_edit.setMaxLength(255)
        self.name_edit.setText(suggested_name)
        self.name_edit.selectAll()

        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("create_tracking_branch_hint")
        self.hint_label.setWordWrap(True)
        toned_style(self.hint_label, f"color: {_INFO_COLOR};")
        self.hint_label.setText(
            tr('Ветка будет создана от «{0}» и сразу станет текущей; эта remote-tracking ветка станет её upstream. Сеть не используется: remote-tracking ref должен быть получен Fetch — приложение Fetch не выполняет и настройки Remote не меняет. Незакоммиченные изменения не удаляются: при конфликте Git откажет в переключении, приложение не делает stash, reset или discard.', remote_branch.name)
        )

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self.buttons.setObjectName("create_tracking_branch_buttons")
        self.create_button = self.buttons.button(
            QDialogButtonBox.StandardButton.Save
        )
        style_dialog_button(self.create_button, role="primary")
        self.create_button.setText(tr('Создать и переключиться'))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            tr('Отмена')
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = dialog_layout(self)
        layout.addWidget(title)
        layout.addWidget(self.remote_label)
        layout.addWidget(name_label)
        layout.addWidget(self.name_edit)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.buttons)

        self.name_edit.textChanged.connect(self._update_actions)
        # Enter в поле имени создаёт ветку, если имя введено.
        self.name_edit.returnPressed.connect(self._accept_if_valid)
        self._update_actions()
        self.name_edit.setFocus()

    @property
    def remote_branch(self) -> Branch:
        return self._remote_branch

    @property
    def branch_name(self) -> str:
        return self.name_edit.text().strip()

    def _update_actions(self) -> None:
        self.create_button.setEnabled(bool(self.branch_name))

    def _accept_if_valid(self) -> None:
        if self.create_button.isEnabled():
            self.accept()
