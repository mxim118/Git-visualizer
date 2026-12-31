"""Editor of the root .gitignore. Text remains available on every refusal."""
from git_visualizer.localization import tr

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton)
from git_visualizer.domain.models.worktree_file import ProtectedFileError
from git_visualizer.presentation.controllers.ignore_flow import IgnorePermit
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.lossless_text import display_text, source_text
from git_visualizer.presentation.widgets.window_style import style_dialog_button, action_row, large_dialog_layout


class RootIgnoreDialog(QDialog):
    def __init__(self, pane):
        super().__init__(pane)
        self.pane, self.controller = pane, pane.controller
        self.session = self.controller.ignore_session
        self.doc = None
        self.busy = False
        self.close_after_save = False
        self.retired = False
        self.permit = IgnorePermit()
        self.setWindowTitle(tr('Редактор .gitignore'))
        self.setObjectName("root_ignore_editor")
        self.resize(760, 500)
        layout = large_dialog_layout(self)
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        self.edit = QPlainTextEdit(self)
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.edit.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self.edit, 1)
        self.path = QLineEdit(self)
        self.path.setPlaceholderText(tr('Один путь относительно корня, например logs/app.log'))
        self.check_button = QPushButton(tr('Проверить путь'), self)
        row = action_row()
        row.addWidget(self.path, 1)
        row.addWidget(self.check_button)
        layout.addLayout(row)
        self.rule = QLabel(tr('Проверяется сохранённое состояние Git, а не черновик.'), self)
        self.rule.setWordWrap(True)
        self.rule.setTextFormat(Qt.TextFormat.PlainText)
        self.rule.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.rule)
        row = action_row()
        self.reload_button = QPushButton(tr('Перечитать'), self)
        self.save_button = QPushButton(tr('Сохранить'), self)
        row.addWidget(self.reload_button)
        row.addStretch(1)
        row.addWidget(self.save_button)
        layout.addLayout(row)
        for b in (self.check_button, self.reload_button, self.save_button):
            b.setAutoDefault(False)
        self.check_button.clicked.connect(self.check)
        self.path.returnPressed.connect(self.check)
        self.reload_button.clicked.connect(self.reload)
        self.save_button.clicked.connect(lambda: self.save(close_after=False))
        self._actions()

    def dirty(self):
        return self.doc is not None and source_text(self.edit) != self.doc.content.text

    def _active(self):
        return not self.retired and self.isVisible() and self.pane._active_tab()

    def _actions(self):
        self.edit.setReadOnly(self.doc is None or self.busy)
        self.save_button.setEnabled(not self.busy and self.doc is not None)
        self.check_button.setEnabled(not self.busy and self.doc is not None)
        self.reload_button.setEnabled(not self.busy)
        self.path.setReadOnly(self.busy)

    def deactivate(self):
        self.permit.clear()
        self.close_after_save = False

    def _request(self, kind, text=""):
        if not self._active() or self.busy:
            return
        self.permit = IgnorePermit()
        self.busy = True
        self.message.setText(tr('Выполняется…'))
        self._actions()

        def done(value, error):
            if self.retired:
                return
            self.busy = False
            if error is not None:
                self.close_after_save = False
                reason = (str(error) if isinstance(error, (ProtectedFileError, ValueError))
                          else tr('Git или Windows не подтвердили безопасную операцию.'))
                self.message.setText(tr('{0} Черновик остался в окне.', reason))
            elif kind == "check":
                state = {"tracked": tr('Отслеживается в индексе; правила не снимают файл с учёта.'),
                         "none": tr('Нет совпадения.'), "ignored": tr('Игнорируется.'),
                         "included": tr('Не игнорируется: отрицательное правило.')}[value.kind]
                source = f" {value.source}:{value.line} · {value.pattern}" if value.source else ""
                self.rule.setText(tr('Сохранённое состояние: {0}{1}', state, source))
                self.message.setText(self.doc.content.format_label)
            else:
                refreshed = True
                self.doc, refreshed = value if kind == "save" else (value, True)
                self.edit.setPlainText(display_text(self.doc.content.text))
                new = self.doc.file is None
                self.save_button.setText(tr('Создать .gitignore') if new else tr('Сохранить'))
                info = (tr('Файла пока нет. Создание только по кнопке. ') if new else
                        tr('Сохранено. ') if kind == "save" else "")
                self.message.setText(info + self.doc.content.format_label +
                    ("" if refreshed else tr('. Изменения не обновлены; проверьте состояние вручную.')))
                self.rule.setText(tr('Проверяется сохранённое состояние Git, а не черновик.'))
            self._actions()
            if kind == "save" and error is None and self.close_after_save:
                self.close_after_save = False
                if refreshed:
                    self.close()
        if not self.controller.request_ignore(kind, self.session, self.permit, done,
                                              document=self.doc, text=text):
            done(None, ValueError(tr('Другая операция выполняется или просмотр устарел.')))

    def reload(self):
        if self.dirty() and QMessageBox.question(self, tr('Перечитать файл?'),
                 tr('Отбросить черновик и перечитать .gitignore?')) != QMessageBox.StandardButton.Yes:
            return
        self._request("open")

    def check(self):
        self._request("check", self.path.text())

    def save(self, *, close_after=False):
        if not self._active() or self.busy or self.doc is None:
            return
        self.close_after_save = close_after
        dispatch_dialog_action(self.controller, self, lambda: self._request("save", source_text(self.edit)),
                               lambda: (self.session, id(self.doc), self.edit.document().revision()))

    def _close_choice(self):
        box = QMessageBox(QMessageBox.Icon.Question, tr('Несохранённый .gitignore'),
                          tr('Что сделать с черновиком?'), parent=self)
        save = box.addButton(tr('Сохранить'), QMessageBox.ButtonRole.AcceptRole)
        discard = box.addButton(tr('Отбросить'), QMessageBox.ButtonRole.DestructiveRole)
        style_dialog_button(discard, role="danger")
        stay = box.addButton(tr('Остаться'), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(stay)
        box.exec()
        return "save" if box.clickedButton() is save else "discard" if box.clickedButton() is discard else "stay"

    def retire(self):
        # The tab shell has already received explicit consent to discard drafts.
        self.retired = True
        self.permit.clear()
        self.done(QDialog.DialogCode.Rejected)

    def closeEvent(self, event):
        if self.busy:
            self.message.setText(tr('Дождитесь завершения операции.'))
            event.ignore()
            return
        choice = self._close_choice() if self.dirty() else "discard"
        if choice != "discard":
            event.ignore()
            if choice == "save":
                self.save(close_after=True)
            return
        self.retired = True
        self.permit.clear()
        super().closeEvent(event)

    def reject(self):
        if self.retired:
            super().reject()
        else:
            self.close()
