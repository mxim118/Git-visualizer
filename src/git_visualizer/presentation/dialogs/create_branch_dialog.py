"""Диалог создания локальной ветки.

Виджет не запускает Git: он только собирает имя ветки и начальную точку.
``None`` в качестве начальной точки означает текущий ``HEAD``; выбранный в
графе коммит можно указать явно. Значения передаются в MainWindow/Application,
где имя проверяется, а ветку создаёт ``git switch -c``.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style

from git_visualizer.presentation.widgets.window_style import style_dialog_button, dialog_layout

from git_visualizer.presentation.widgets.quiet_inputs import QuietCheckBox

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QWidget,
)

from git_visualizer.domain.models import Commit

_INFO_COLOR = "#64748b"


class CreateBranchDialog(QDialog):
    """Поля «Имя новой ветки» и выбор коммита, от которого её создать."""

    def __init__(
        self,
        *,
        commit: Commit | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._commit = commit
        self.setObjectName("create_branch_dialog")
        self.setWindowTitle(tr('Новая ветка'))
        self.setModal(True)
        self.setMinimumWidth(480)

        title = QLabel(tr('Имя новой ветки'), self)
        title.setObjectName("create_branch_title")
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        self.name_edit = QLineEdit(self)
        self.name_edit.setObjectName("create_branch_name_edit")
        self.name_edit.setPlaceholderText(tr('Например, feature/new'))
        self.name_edit.setAccessibleName(tr('Имя новой ветки'))
        self.name_edit.setMaxLength(255)

        self.from_commit_checkbox = QuietCheckBox(
            tr('Создать от выбранного коммита'), self
        )
        self.from_commit_checkbox.setObjectName("create_branch_from_commit")
        if commit is not None:
            self.from_commit_checkbox.setText(
                tr('Создать от коммита {0}', commit.short_hash)
            )
            self.from_commit_checkbox.setToolTip(
                f"{commit.hash}\n{commit.subject}"
            )
        else:
            self.from_commit_checkbox.setEnabled(False)
            self.from_commit_checkbox.setToolTip(
                tr('Сначала выберите коммит в графе истории.')
            )

        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("create_branch_hint")
        self.hint_label.setWordWrap(True)
        toned_style(self.hint_label, f"color: {_INFO_COLOR};")

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self.buttons.setObjectName("create_branch_buttons")
        self.create_button = self.buttons.button(
            QDialogButtonBox.StandardButton.Save
        )
        style_dialog_button(self.create_button, role="primary")
        self.create_button.setText(tr('Создать'))
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            tr('Отмена')
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = dialog_layout(self)
        layout.addWidget(title)
        layout.addWidget(self.name_edit)
        layout.addWidget(self.from_commit_checkbox)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.buttons)

        self.name_edit.textChanged.connect(self._update_actions)
        self.from_commit_checkbox.toggled.connect(self._update_hint)
        # Enter в поле имени создаёт ветку, если имя введено.
        self.name_edit.returnPressed.connect(self._accept_if_valid)
        self._update_actions()
        self._update_hint()
        self.name_edit.setFocus()

    @property
    def branch_name(self) -> str:
        return self.name_edit.text().strip()

    @property
    def start_point(self) -> str | None:
        """Hash коммита, если выбрано создание от него, иначе текущий ``HEAD``."""
        if self._commit is None or not self.from_commit_checkbox.isChecked():
            return None
        return self._commit.hash

    def _update_actions(self) -> None:
        self.create_button.setEnabled(bool(self.branch_name))

    def _update_hint(self, *_args: object) -> None:
        safety = (
            tr('Незакоммиченные изменения не удаляются: при конфликте Git откажет в создании ветки.')
        )
        if self._commit is None:
            self.hint_label.setText(
                tr('Ветка создаётся от текущего HEAD и сразу становится текущей. {0}', safety)
            )
        elif self.from_commit_checkbox.isChecked():
            self.hint_label.setText(
                tr('Ветка будет создана от коммита {0} и сразу станет текущей. {1}', self._commit.short_hash, safety)
            )
        else:
            self.hint_label.setText(
                tr('Ветка создаётся от текущего HEAD. Отметьте пункт выше, чтобы создать её от коммита {0}. {1}', self._commit.short_hash, safety)
            )

    def _accept_if_valid(self) -> None:
        if self.create_button.isEnabled():
            self.accept()
