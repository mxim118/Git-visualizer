"""Explicit mode and single-use confirmation for Reset."""
from git_visualizer.localization import tr

from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from PySide6.QtCore import Qt
from git_visualizer.presentation.widgets.window_style import style_dialog_button, dialog_layout

from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox

from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QPushButton)

from git_visualizer.domain.models.reset import ResetMode
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.presentation.error_texts import user_message


def message(error):
    if isinstance(error, GitTimeoutError):
        return tr('Превышено время ожидания Git')
    return str(error) if type(error) is ValueError else user_message(error)


class ResetDialog(QDialog):
    def __init__(self, controller, view, oid, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('Сброс текущей ветки'))
        self.resize(650, 400)
        self.controller, self.view, self.oid = controller, view, oid
        self.preview = None
        self.writing = False
        self.notice = ""
        layout = dialog_layout(self)
        self.mode = QuietComboBox()
        for title, mode in ((tr('Выберите режим…'), None), ("Soft", ResetMode.SOFT),
                            ("Mixed", ResetMode.MIXED), ("Hard", ResetMode.HARD)):
            self.mode.addItem(title, mode)
        layout.addWidget(self.mode)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setPlainText(tr('Цель: {0}', oid))
        layout.addWidget(self.details)
        self.word = QLineEdit()
        self.word.setPlaceholderText(tr('Для Hard введите HARD'))
        self.word.setVisible(False)
        layout.addWidget(self.word)
        self.status = QLabel(tr('Выберите режим сброса.'))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.retry = QPushButton(tr('Обновить'))
        self.apply = QPushButton(tr('Подтвердить…'))
        style_dialog_button(self.apply, role="danger")
        self.cancel = QPushButton(tr('Закрыть'))
        for button in (self.retry, self.apply, self.cancel):
            buttons.addWidget(button)
            button.setAutoDefault(False)
        layout.addLayout(buttons)
        self.apply.setEnabled(False)
        self.cancel.setDefault(True)
        self.mode.currentIndexChanged.connect(self.load)
        self.retry.clicked.connect(self.load)
        self.word.textChanged.connect(self.update_buttons)
        self.apply.clicked.connect(self.submit)
        self.cancel.clicked.connect(self.reject)
        controller.reset_prepared.connect(self.ready)
        controller.reset_finished.connect(self.finished_write)
        controller.reset_refresh.connect(self.load)
        self.finished.connect(lambda: controller.close_reset(view))

    def load(self, *_):
        if self.writing:
            return
        self.preview = None
        self.word.clear()
        mode = self.mode.currentData()
        self.word.setVisible(mode is ResetMode.HARD)
        self.update_buttons()
        self.details.setPlainText(tr('Цель: {0}', self.oid))
        if self.controller.recovery_read_failed:
            self.status.setText(tr('Запись заблокирована. Обновите репозиторий.'))
            return
        if self.controller.request_reset(self.view, mode):
            self.status.setText(tr('Загрузка…'))
        else:
            self.status.setText(tr('Выберите режим сброса.'))

    def ready(self, view, preview, error):
        if view != self.view:
            return
        self.preview = preview
        if error:
            self.status.setText(message(error))
            show_action_feedback(self, tr('Не удалось подготовить Reset'), message(error))
        else:
            p = preview
            groups = (("Staged", [c.path for c in p.changes if c.is_staged]),
                      ("Unstaged", [c.path for c in p.changes if c.is_unstaged]),
                      ("Untracked", [c.path for c in p.changes if c.is_untracked]))
            effects = {ResetMode.SOFT: tr('Индекс и рабочие файлы сохранятся.'),
                       ResetMode.MIXED: tr('Индекс заменится деревом цели. Рабочие файлы сохранятся.'),
                       ResetMode.HARD: tr('Индекс и рабочие файлы заменятся. Мешающие неотслеживаемые и игнорируемые файлы могут быть удалены.')}
            self.details.setPlainText(tr('Ветка: {0}\nHEAD: {1}\nЦель: {2}\n', p.branch, p.head, p.oid)
                + "\n".join(f"{title} ({len(paths)}): " + ", ".join(paths) for title, paths in groups)
                + "\n\n" + effects[p.mode] + tr('\nReflog не восстанавливает незакоммиченные данные. Рабочие деревья подмодулей не изменяются.'))
            hint = (tr('Soft недоступен: цель совпадает с HEAD.')
                    if p.mode is ResetMode.SOFT and p.head == p.oid else tr('Проверьте данные перед подтверждением.'))
            self.status.setText((self.notice + " " + hint).strip())
            self.notice = ""
        self.update_buttons()

    def update_buttons(self, *_):
        p = self.preview
        self.apply.setEnabled(bool(p and not self.writing
            and not (p.mode is ResetMode.SOFT and p.head == p.oid)
            and (p.mode is not ResetMode.HARD or self.word.text() == "HARD")))

    def confirm(self, p):
        box = QMessageBox(QMessageBox.Icon.Warning, tr('Подтвердить сброс'),
                          tr('Сбросить ветку {0} с {1} на {2}?\nРежим: {3}. Reflog не восстановит незакоммиченные данные.', p.branch, p.head, p.oid, p.mode.value.upper()),
                          QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        style_dialog_button(box.button(QMessageBox.StandardButton.Ok), role="danger")
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.setEscapeButton(QMessageBox.StandardButton.Cancel)
        return box.exec() == QMessageBox.StandardButton.Ok

    def submit(self):
        dispatch_dialog_action(self.controller, self, self._submit_now,
                               lambda: (self.view, self.preview, self.word.text(), self.apply.isEnabled()))

    def _submit_now(self):
        p = self.preview
        if not self.apply.isEnabled() or not p or not self.confirm(p):
            return
        if self.controller.perform_reset(self.view, p, self.word.text()):
            self.writing = True
            self.status.setText(tr('Выполняется…'))
            for widget in (self.mode, self.retry, self.apply, self.cancel, self.word):
                widget.setEnabled(False)
        else:
            self.load()
            show_action_feedback(self, tr('Reset не начат'), tr('Проверьте обновлённое состояние и подтвердите операцию заново.'))

    def finished_write(self, view, err, read_err):
        if view != self.view:
            return
        self.writing = False
        self.preview = None
        self.word.clear()
        for widget in (self.mode, self.retry, self.cancel, self.word):
            widget.setEnabled(True)
        self.update_buttons()
        if read_err:
            prefix = message(err) if err else tr('Сброс выполнен.')
            self.status.setText(prefix + tr(' Запись заблокирована до обновления. ') + message(read_err))
            show_action_feedback(self, tr('Не удалось проверить результат'), self.status.text())
        elif err:
            self.notice = message(err)
            self.load()
            self.status.setText(self.notice)
            show_action_feedback(self, tr('Не удалось завершить Reset'), self.notice)
        else:
            self.status.setText(tr('Сброс выполнен. Граф, изменения и журнал обновлены.'))

    def reject(self):
        if not self.writing:
            super().reject()
        else:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения операции и обновления данных.'))

    def closeEvent(self, event):
        if self.writing:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения операции и обновления данных.'))
            event.ignore()
        else:
            super().closeEvent(event)
