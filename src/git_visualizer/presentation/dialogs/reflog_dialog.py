"""Modeless HEAD journal. The confirmed target is an OID, never a row index."""
from git_visualizer.localization import tr

from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.window_style import ResponsiveActions, large_dialog_layout

from git_visualizer.presentation.widgets.action_feedback import show_action_feedback

from git_visualizer.presentation.typography import mono_font
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHeaderView, QInputDialog,
    QLabel, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
)

from git_visualizer.domain.models.reflog import validate_recovery_target
from git_visualizer.presentation.error_texts import branch_user_message, user_message
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError, ReflogCommitUnavailableError


def _message(error, name=""):
    if isinstance(error, ReflogCommitUnavailableError):
        return tr('Коммит больше недоступен')
    if isinstance(error, GitTimeoutError):
        return tr('Превышено время ожидания Git')
    if isinstance(error, ValueError) and type(error) is ValueError:
        return str(error)
    return branch_user_message(error, operation="create", branch_name=name) if name else user_message(error)


class ReflogDialog(QDialog):
    def __init__(self, controller, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('Журнал HEAD'))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(790, 440)
        self.controller = controller
        self.view = controller.open_reflog()
        self.writing = self.loading = self.has_more = False
        layout = large_dialog_layout(self)
        self.table = QTreeWidget()
        self.table.setHeaderLabels([tr('Селектор'), "OID", tr('Время изменения ссылки'), tr('Описание')])
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.copy = QPushButton(tr('Копировать полный OID'))
        self.recover = QPushButton(tr('Восстановить в новой ветке…'))
        self.more = QPushButton(tr('Ещё 100'))
        self.refresh = QPushButton(tr('Обновить'))
        self.actions = ResponsiveActions((self.copy, self.recover, self.more, self.refresh))
        layout.addWidget(self.actions)
        self.copy.clicked.connect(self._copy)
        self.recover.clicked.connect(self._restore)
        self.more.clicked.connect(lambda: controller.request_reflog(self.view, more=True))
        self.refresh.clicked.connect(lambda: controller.request_reflog(self.view))
        self.table.itemSelectionChanged.connect(self._buttons)
        self.table.itemActivated.connect(lambda *_: self._restore())
        shortcut = QShortcut(QKeySequence.StandardKey.Copy, self.table)
        shortcut.activated.connect(self._copy)
        controller.reflog_loading.connect(self._loading)
        controller.reflog_page.connect(self._page)
        controller.reflog_failed.connect(self._failed)
        controller.recovery_started.connect(self._writing)
        controller.recovery_finished.connect(self._finished)
        controller.operation_state_changed.connect(self._buttons)
        self.finished.connect(lambda: controller.close_reflog(self.view))
        self._buttons()

    def start(self):
        self.show()
        self.table.setFocus()
        self.controller.request_reflog(self.view)

    def _oid(self):
        row = self.table.currentItem()
        return row.data(1, Qt.ItemDataRole.UserRole) if row and row.isSelected() else None

    def _buttons(self, *_):
        selected = self._oid() is not None
        allowed = (not self.loading and not self.writing and selected
                   and not self.controller.recovery_read_failed and self.controller.operation_state is None
                   and self.controller.displayed_operation is not None)
        self.copy.setEnabled(selected and not self.writing)
        self.recover.setEnabled(allowed)
        self.recover.setToolTip("" if allowed else tr('Выберите запись и дождитесь чтения. Во время Git-операции запись недоступна.'))
        self.more.setEnabled(self.has_more and not self.writing and not self.loading)
        self.refresh.setEnabled(not self.writing)

    def _copy(self):
        if (oid := self._oid()) is not None:
            QApplication.clipboard().setText(oid)

    def _loading(self, view):
        if view == self.view:
            self.loading = True
            self.status.setText(tr('Загрузка…'))
            self._buttons()

    def _page(self, view, page):
        if view != self.view:
            return
        if not page.offset:
            self.table.clear()
        for n, entry in enumerate(page.entries, page.offset):
            selector = f"HEAD@{{{n}}}"
            timestamp = entry.timestamp.isoformat(sep=" ") if entry.timestamp else entry.selector
            row = QTreeWidgetItem([selector, entry.oid[:12], timestamp, entry.subject])
            row.setFont(1, mono_font(row.font(1)))
            row.setData(1, Qt.ItemDataRole.UserRole, entry.oid)
            row.setToolTip(1, entry.oid)
            self.table.addTopLevelItem(row)
        self.loading, self.has_more = False, page.has_more
        count = self.table.topLevelItemCount()
        self.status.setText(tr('Записей показано: {0}', count) if count else tr('Журнал пуст'))
        self._buttons()

    def _failed(self, view, error):
        if view == self.view:
            self.loading = False
            self.status.setText(_message(error))
            show_action_feedback(self, tr('Не удалось прочитать журнал HEAD'), self.status.text())
            self._buttons()

    def _writing(self, view):
        if view == self.view:
            self.writing = True
            self.status.setText(tr('Выполняется…'))
            self._buttons()

    def _finished(self, view, name, error, read_error):
        if view != self.view:
            return
        self.writing = self.loading = False
        result = _message(error, name) if error else (tr('Создана ветка «{0}».', name) if name else tr('Состояние обновлено.'))
        if read_error:
            result += tr(' Запись заблокирована до обновления. ') + _message(read_error)
        self.status.setText(result)
        if error or read_error:
            show_action_feedback(self, tr('Проверьте результат восстановления'), result)
        self._buttons()

    def _confirm(self, name, oid):
        box = QMessageBox(QMessageBox.Icon.Question, tr('Восстановление коммита'),
                          tr('Создать ветку «{0}» на коммите {1}?\nТекущая ветка, индекс и файлы останутся на месте.', name, oid),
                          QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.button(QMessageBox.StandardButton.Cancel).setFocus()
        return box.exec() == QMessageBox.StandardButton.Ok

    def _restore(self):
        dispatch_dialog_action(self.controller, self, self._restore_now,
                               lambda: (self.view, self._oid(), self.recover.isEnabled()))

    def _restore_now(self):
        if not self.recover.isEnabled():
            return
        oid = self._oid()
        if not self.controller.prepare_recovery(self.view, oid):
            self.status.setText(tr('Запись недоступна. Обновите журнал и проверьте состояние Git.'))
            show_action_feedback(self, tr('Восстановление не начато'), self.status.text())
            return
        name, ok = QInputDialog.getText(self, tr('Восстановление коммита'), tr('Имя новой локальной ветки:'))
        if not ok:
            return
        try:
            validate_recovery_target(name, oid)
        except ValueError as exc:
            self.status.setText(str(exc))
            show_action_feedback(self, tr('Ветка не создана'), self.status.text())
            return
        if self._confirm(name, oid) and not self.controller.recover_reflog(self.view, name, oid):
            self.status.setText(tr('Операция недоступна. Обновите журнал и повторите.'))
            show_action_feedback(self, tr('Восстановление не начато'), self.status.text())

    def reject(self):
        if not self.writing:
            super().reject()
        else:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения создания ветки и обновления состояния.'))

    def closeEvent(self, event):
        if self.writing:
            show_action_feedback(self, tr('Окно нельзя закрыть'), tr('Дождитесь завершения создания ветки и обновления состояния.'))
            event.ignore()
        else:
            super().closeEvent(event)
