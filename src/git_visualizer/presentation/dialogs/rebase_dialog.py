"""Confirmation for an ordinary, local rebase; no automatic retries."""
from git_visualizer.localization import tr

from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from PySide6.QtCore import Qt, Signal
from git_visualizer.presentation.widgets.window_style import style_dialog_button, dialog_layout

from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton

from git_visualizer.domain.models.operation import GitOperationKind
from .reset_dialog import message


class RebaseDialog(QDialog):
    stopped = Signal()

    def __init__(self, controller, view, parent):
        super().__init__(parent)
        self.controller, self.view = controller, view
        self.preview = None
        self.writing = False
        self.notice = ""
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('Перебазировать текущую ветку'))
        self.resize(620, 250)
        layout = dialog_layout(self)
        self.details, self.status = QLabel(), QLabel()
        for label in (self.details, self.status):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        actions = QHBoxLayout()
        self.apply, self.retry, self.cancel = QPushButton(tr('Перебазировать')), QPushButton(tr('Обновить')), QPushButton(tr('Отмена'))
        style_dialog_button(self.apply, role="danger")
        for button in (self.apply, self.retry, self.cancel):
            actions.addWidget(button)
            button.setAutoDefault(False)
        layout.addLayout(actions)
        self.cancel.setDefault(True)
        self.apply.setEnabled(False)
        self.retry.clicked.connect(self.load)
        self.apply.clicked.connect(self.submit)
        self.cancel.clicked.connect(self.reject)
        controller.branch_review_ready.connect(self.ready)
        controller.branch_review_finished.connect(self.done_write)
        controller.reset_refresh.connect(self.load)
        self.finished.connect(lambda: controller.close_branch_review(view))

    def load(self, *_):
        if self.writing:
            return
        self.preview = None
        self.details.clear()
        self.apply.setEnabled(False)
        if self.controller.recovery_read_failed:
            self.status.setText(tr('Запись заблокирована. Обновите репозиторий.'))
        elif self.controller.read_branch_review(self.view):
            self.status.setText(tr('Загрузка…'))

    def ready(self, view, value, error):
        if view != self.view:
            return
        self.preview = value
        if error:
            self.status.setText(message(error))
            show_action_feedback(self, tr('Не удалось подготовить Rebase'), message(error))
            return
        self.details.setText(
            tr('Переносимая текущая ветка: {0}\n{1}\nНа выбранную базу: {2}\n{3}\n\nУ перенесённых коммитов будут новые OID. Эквивалентные изменения могут быть пропущены, а merge-коммиты — линеаризованы. Публикация не выполняется.', value.current, value.current_oid, value.onto, value.onto_oid))
        hint = tr('Перенос не требуется') if value.unnecessary else tr('Проверьте направление и обе вершины.')
        self.status.setText((self.notice + " " + hint).strip())
        self.notice = ""
        self.apply.setEnabled(not value.unnecessary)

    def submit(self):
        dispatch_dialog_action(self.controller, self, self._submit_now,
                               lambda: (self.view, self.preview, self.apply.isEnabled()))

    def _submit_now(self):
        if not self.apply.isEnabled() or not self.preview:
            return
        if not self.controller.perform_branch_rebase(self.view, self.preview):
            show_action_feedback(self, tr('Rebase не начат'), tr('Данные или доступность операции изменились. Проверьте обновлённый план.'))
            self.load()
            return
        self.writing = True
        self.status.setText(tr('Выполняется…'))
        for button in (self.apply, self.retry, self.cancel):
            button.setEnabled(False)

    def done_write(self, view, err, read_err):
        if view != self.view:
            return
        self.writing = False
        self.preview = None
        self.cancel.setEnabled(True)
        self.apply.setEnabled(False)
        self.retry.setEnabled(True)
        if read_err:
            self.status.setText((message(err) + " " if err else "") +
                tr('Не удалось перечитать результат. Запись заблокирована до обновления. ') + message(read_err))
            show_action_feedback(self, tr('Не удалось проверить результат'), self.status.text())
        elif self.controller.operation_state and self.controller.operation_state.kind is GitOperationKind.REBASE:
            # Switch to FR-GITOPS-04 even if the command timed out after starting.
            owner = self.parent()
            self.accept()
            self.stopped.emit()
            if err:
                owner.operation_dialog.set_status(message(err))
                owner.action_problem(message(err), title=tr('Rebase остановлен'))
        elif err:
            self.notice = message(err)
            self.load()
            self.status.setText(self.notice)
            show_action_feedback(self, tr('Не удалось завершить Rebase'), self.notice)
        else:
            self.status.setText(tr('Перенос завершён. Граф и журнал обновлены.'))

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
