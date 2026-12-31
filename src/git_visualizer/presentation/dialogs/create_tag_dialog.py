"""Окно создания локального тега (FR-TAG-02, FR-TAG-03).

Виджет не запускает Git: он только собирает имя тега, тип (lightweight или
annotated) и сообщение аннотации. Целевой коммит приходит из выбранного узла
графа; проверка имени, существования тега/коммита и сама Git-команда выполняются
в Application. Для annotated-тега сообщение обязательно: пустое или состоящее из
пробелов не принимается. Текст сообщения не обрезается и передаётся в Git через
stdin дословно.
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
    QPlainTextEdit,
    QWidget,
)

from git_visualizer.domain.models import Commit

_INFO_COLOR = "#64748b"


class CreateTagDialog(QDialog):
    """Поля «Имя тега», тип тега и сообщение annotated-тега."""

    def __init__(
        self,
        *,
        commit: Commit,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._commit = commit
        self.setObjectName("create_tag_dialog")
        self.setWindowTitle(tr('Новый тег'))
        self.setModal(True)
        self.setMinimumWidth(520)

        title = QLabel(tr('Имя тега'), self)
        title.setObjectName("create_tag_title")
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-size: 16px; font-weight: 600;")

        target = QLabel(
            tr('Коммит: {0} — {1}', commit.short_hash, commit.subject or tr('без сообщения')),
            self,
        )
        target.setObjectName("create_tag_target_label")
        target.setWordWrap(True)
        target.setToolTip(f"{commit.hash}\n{commit.subject}")
        self.target_label = target

        self.name_edit = QLineEdit(self)
        self.name_edit.setObjectName("create_tag_name_edit")
        self.name_edit.setPlaceholderText(tr('Например, v1.0.0'))
        self.name_edit.setAccessibleName(tr('Имя нового тега'))
        self.name_edit.setMaxLength(255)

        self.annotated_checkbox = QuietCheckBox(
            tr('Annotated-тег с сообщением'), self
        )
        self.annotated_checkbox.setObjectName("create_tag_annotated_checkbox")
        self.annotated_checkbox.setToolTip(
            tr('Annotated tag — отдельный объект Git с сообщением. Lightweight tag — просто ref на коммит.')
        )

        self.message_label = QLabel(tr('Сообщение annotated-тега:'), self)
        self.message_label.setObjectName("create_tag_message_label")

        self.message_edit = QPlainTextEdit(self)
        self.message_edit.setObjectName("create_tag_message_edit")
        self.message_edit.setPlaceholderText(
            tr('Текст аннотации сохраняется дословно, включая переводы строк.')
        )
        self.message_edit.setAccessibleName(tr('Сообщение annotated-тега'))
        self.message_edit.setFixedHeight(130)

        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("create_tag_hint")
        self.hint_label.setWordWrap(True)
        toned_style(self.hint_label, f"color: {_INFO_COLOR};")

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        self.buttons.setObjectName("create_tag_buttons")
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
        layout.addWidget(target)
        layout.addWidget(title)
        layout.addWidget(self.name_edit)
        layout.addWidget(self.annotated_checkbox)
        layout.addWidget(self.message_label)
        layout.addWidget(self.message_edit)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.buttons)

        self.name_edit.textChanged.connect(self._update_actions)
        self.annotated_checkbox.toggled.connect(self._update_actions)
        self.message_edit.textChanged.connect(self._update_actions)
        self._update_actions()
        self.name_edit.setFocus()

    @property
    def tag_name(self) -> str:
        return self.name_edit.text().strip()

    @property
    def annotated(self) -> bool:
        return self.annotated_checkbox.isChecked()

    @property
    def message(self) -> str:
        """Сообщение аннотации без обрезки: сохраняется дословно."""
        return self.message_edit.toPlainText()

    def _update_actions(self, *_args: object) -> None:
        annotated = self.annotated
        self.message_label.setVisible(annotated)
        self.message_edit.setVisible(annotated)
        enabled = bool(self.tag_name) and (not annotated or bool(self.message.strip()))
        self.create_button.setEnabled(enabled)
        if annotated:
            self.hint_label.setText(
                tr('Будет создан объект аннотированного тега. Сообщение обязательно; подпись GPG/SSH не выполняется.')
            )
        else:
            self.hint_label.setText(
                tr('Lightweight-тег — просто ссылка на выбранный коммит, без отдельного сообщения.')
            )
