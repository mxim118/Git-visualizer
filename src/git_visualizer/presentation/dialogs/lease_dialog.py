"""Explicit lease confirmation, local refresh only, no automatic send/retry."""
from git_visualizer.localization import tr

from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from PySide6.QtCore import Qt
from git_visualizer.presentation.widgets.window_style import style_dialog_button, dialog_layout

from PySide6.QtWidgets import QDialog,QHBoxLayout,QLabel,QLineEdit,QPushButton

from git_visualizer.domain.models.lease import LeasePushOutcome
from git_visualizer.infrastructure.git.git_errors import GitCommandError,GitErrorKind,GitOutputParseError,GitTimeoutError
from git_visualizer.infrastructure.git.git_logging import redact
from .reset_dialog import message


def send_error(err):
    if isinstance(err, GitTimeoutError) or isinstance(err,GitCommandError) and err.kind is GitErrorKind.NETWORK_ERROR:
        return (tr('Превышено время ожидания Git. ') if isinstance(err,GitTimeoutError) else tr('Связь прервана. ')) + (
            tr('Исход отправки неизвестен. Проверьте remote вручную; автоматического повтора нет.'))
    if isinstance(err,GitOutputParseError):
        return tr('Ответ Git неоднозначен. Исход отправки неизвестен. Проверьте историю remote вручную.')
    if isinstance(err,GitCommandError) and err.kind is GitErrorKind.UNKNOWN:
        detail = redact(err.stderr).splitlines()
        return tr('Git отклонил отправку (код {0}). Проверьте историю. ', err.returncode) + (detail[0][:240] if detail else "")
    return message(err) + tr(' Проверьте историю; при необходимости выполните Fetch вручную.')


class LeaseDialog(QDialog):
    def __init__(self,controller,view,parent):
        super().__init__(parent)
        self.controller,self.view=controller,view
        self.writing=False
        self.preview=None
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('Принудительно отправить с проверкой'))
        self.resize(650,300)
        layout = dialog_layout(self)
        self.details=QLabel()
        self.status=QLabel()
        self.word=QLineEdit()
        self.word.setPlaceholderText(tr('Точное имя целевой ветки'))
        for label in (self.details,self.status):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.details)
        layout.addWidget(self.word)
        layout.addWidget(self.status)
        row=QHBoxLayout()
        self.apply,self.retry,self.cancel=QPushButton(tr('Отправить с проверкой')),QPushButton(tr('Обновить предпросмотр')),QPushButton(tr('Отмена'))
        style_dialog_button(self.apply, role="danger")
        for b in (self.apply,self.retry,self.cancel):
            b.setAutoDefault(False)
            row.addWidget(b)
        layout.addLayout(row)
        self.cancel.setDefault(True)
        self.apply.setEnabled(False)
        self.word.textChanged.connect(self.buttons)
        self.apply.clicked.connect(self.submit)
        self.retry.clicked.connect(self.load)
        self.cancel.clicked.connect(self.reject)
        controller.branch_review_ready.connect(self.ready)
        controller.lease_finished.connect(self.done_write)
        controller.reset_refresh.connect(self.load)
        self.finished.connect(lambda:controller.close_branch_review(view))

    def buttons(self,*_):
        self.apply.setEnabled(bool(self.preview and not self.writing and self.word.text()==self.preview.branch))

    def load(self,*_):
        if self.writing:
            return
        self.preview=None
        self.word.clear()
        self.details.clear()
        self.buttons()
        if self.controller.recovery_read_failed:
            self.status.setText(tr('Запись заблокирована. Обновите репозиторий.'))
        elif self.controller.read_branch_review(self.view):
            self.status.setText(tr('Загрузка…'))

    def ready(self,view,value,error):
        if view!=self.view:
            return
        self.preview=value
        if error:
            self.status.setText(message(error))
            show_action_feedback(self, tr('Не удалось подготовить Push с lease'), message(error))
        else:
            self.details.setText(
                tr('Локальная ветка: {0}\nЛокальный OID: {1}\nRemote: {2}\nЦелевая ветка: {3}\nОжидаемый удалённый OID (из tracking ref): {4}\n\nОтправка может удалить чужие коммиты из истории ветки. Fetch не выполнялся.', value.current, value.source_oid, value.remote, value.branch, value.expected_oid))
            self.status.setText(tr('Проверьте оба OID и введите точное имя целевой ветки.'))
        self.buttons()

    def submit(self):
        dispatch_dialog_action(self.controller, self, self._submit_now,
                               lambda: (self.view, self.preview, self.word.text(), self.apply.isEnabled()))

    def _submit_now(self):
        if not self.apply.isEnabled() or not self.preview:
            return
        if self.controller.perform_lease_push(self.view,self.preview,self.word.text()):
            self.writing=True
            self.status.setText(tr('Выполняется…'))
            for w in (self.word,self.apply,self.retry,self.cancel):
                w.setEnabled(False)
        else:
            self.load()
            show_action_feedback(self, tr('Отправка не начата'), tr('Проверьте обновлённые данные и подтвердите отправку заново.'))

    def done_write(self,view,outcome,err,read_err):
        if view!=self.view:
            return
        self.writing=False
        self.preview=None
        self.word.clear()
        self.buttons()
        for w in (self.word,self.cancel,self.retry):
            w.setEnabled(True)
        if err:
            text=send_error(err)
        elif outcome is LeasePushOutcome.UP_TO_DATE:
            text=tr('На удалённой ветке уже этот коммит; ничего не отправлено.')
        elif outcome is LeasePushOutcome.UPDATED:
            text=tr('Удалённая ветка обновлена.')
        else:
            text=tr('Исход отправки неизвестен. Проверьте историю remote вручную.')
        if read_err:
            text+=tr(' Не удалось перечитать локальное состояние. Запись заблокирована до обновления.')
        self.status.setText(text)
        if err or read_err or outcome not in (LeasePushOutcome.UPDATED, LeasePushOutcome.UP_TO_DATE):
            show_action_feedback(self, tr('Проверьте результат отправки'), text)

    def reject(self):
        if not self.writing:
            super().reject()
        else:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения операции и обновления данных.'))

    def closeEvent(self,event):
        if self.writing:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения операции и обновления данных.'))
            event.ignore()
        else:
            super().closeEvent(event)
