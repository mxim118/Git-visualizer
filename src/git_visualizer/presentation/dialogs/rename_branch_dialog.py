"""Окно переименования локальной ветки (FR-BRANCH-12).

Виджет не запускает Git: он только собирает новое имя. Старое имя показывается
пользователю до выполнения; подтверждение для переименования не требуется
(ТЗ 24.1, п. 5). Проверка имени через ``git check-ref-format --branch``,
существование ветки и сама операция ``git branch --move`` выполняются в
Application при подтверждении.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style

from git_visualizer.presentation.widgets.window_style import dialog_layout

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QWidget,
)

from git_visualizer.domain.models import Branch

_INFO_COLOR = "#64748b"


class RenameBranchDialog(QDialog):
    """Поле нового имени локальной ветки с показом старого имени."""

    def __init__(
        self,
        *,
        branch: Branch,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._branch = branch
        self.setObjectName("rename_branch_dialog")
        self.setWindowTitle(tr('Переименование ветки'))
        self.setModal(True)
        self.setMinimumWidth(480)

        title = QLabel(tr('Переименование локальной ветки'), self)
        title.setObjectName("rename_branch_title")
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        self.old_name_label = QLabel(tr('Текущее имя: {0}', branch.name), self)
        self.old_name_label.setObjectName("rename_branch_old_name_label")
        self.old_name_label.setToolTip(branch.ref_name)

        name_label = QLabel(tr('Новое имя ветки:'), self)
        name_label.setObjectName("rename_branch_name_label")

        self.name_edit = QLineEdit(self)
        self.name_edit.setObjectName("rename_branch_name_edit")
        self.name_edit.setPlaceholderText(tr('Например, feature/renamed'))
        self.name_edit.setAccessibleName(tr('Новое имя локальной ветки'))
        self.name_edit.setMaxLength(255)
        self.name_edit.setText(branch.name)
        self.name_edit.selectAll()

        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("rename_branch_hint")
        self.hint_label.setWordWrap(True)
        toned_style(self.hint_label, f"color: {_INFO_COLOR};")
        self.hint_label.setText(
            tr('Ветка «{0}» будет переименована. Upstream и HEAD сохраняются по правилам Git; remote-ветка не переименовывается. Незакоммиченные изменения не затрагиваются.', branch.name)
        )

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self.buttons.setObjectName("rename_branch_buttons")
        self.rename_button = self.buttons.button(
            QDialogButtonBox.StandardButton.Save
        )
        self.rename_button.setText(tr('Переименовать'))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            tr('Отмена')
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = dialog_layout(self)
        layout.addWidget(title)
        layout.addWidget(self.old_name_label)
        layout.addWidget(name_label)
        layout.addWidget(self.name_edit)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.buttons)

        self.name_edit.textChanged.connect(self._update_actions)
        self.name_edit.returnPressed.connect(self._accept_if_valid)
        self._update_actions()
        self.name_edit.setFocus()

    @property
    def branch(self) -> Branch:
        return self._branch

    @property
    def branch_name(self) -> str:
        return self.name_edit.text().strip()

    def _update_actions(self) -> None:
        new_name = self.branch_name
        enabled = bool(new_name) and new_name != self._branch.name
        self.rename_button.setEnabled(enabled)

    def _accept_if_valid(self) -> None:
        if self.rename_button.isEnabled():
            self.accept()
