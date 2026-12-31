"""Bounded local LFS list and explicit per-file verification/restore."""
from git_visualizer.localization import tr
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHeaderView, QLabel, QMessageBox,
                              QPushButton,QTableWidget,QTableWidgetItem)
from git_visualizer.domain.models.worktree_file import ProtectedFileError
from git_visualizer.infrastructure.git.git_errors import GitEnvironmentUnverified
from git_visualizer.presentation.controllers.ignore_flow import IgnorePermit
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.window_style import action_row, large_dialog_layout

PAGE=100


def explain_lfs_error(error):
    if isinstance(error, GitEnvironmentUnverified):
        return tr('Среда запуска содержит неподтверждённые параметры Git. Для локальной проверки откройте приложение из обычного терминала; защита не отключается.')
    if isinstance(error, (ProtectedFileError, ValueError)):
        return str(error)
    return tr('Безопасная локальная проверка не подтверждена.')


class LFSDialog(QDialog):
    def __init__(self,pane):
        super().__init__(pane)
        self.pane,self.controller=pane,pane.controller
        self.session=self.controller.lfs_session
        self.overview=None
        self.detail=None
        self.page=0
        self.details={}
        self.busy=False
        self.retired=False
        self.permit=IgnorePermit()
        self.setWindowTitle("Git LFS")
        self.setObjectName("lfs_dialog")
        self.resize(880,490)
        layout=large_dialog_layout(self)
        self.client=QLabel(tr('Проверка отдельного клиента…'), self)
        self.client.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.client)
        self.message=QLabel(self)
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.message)
        self.table=QTableWidget(0,4,self)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setHorizontalHeaderLabels([tr('Путь'),"SHA-256",tr('Байты'),tr('Состояние')])
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header=self.table.horizontalHeader()
        header.setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1,QHeaderView.ResizeMode.Interactive)
        header.resizeSection(1,180)
        layout.addWidget(self.table,1)
        row=action_row()
        self.refresh_button=QPushButton(tr('Обновить список'),self)
        self.previous=QPushButton(tr('Назад'),self)
        self.next=QPushButton(tr('Ещё'),self)
        self.counter=QLabel(self)
        self.inspect_button=QPushButton(tr('Проверить выбранный файл'),self)
        self.restore_button=QPushButton(tr('Восстановить из локального LFS'),self)
        self.cancel_button=QPushButton(tr('Отменить запрос'),self)
        for w in (self.refresh_button,self.previous,self.next,self.counter,self.inspect_button,self.restore_button,self.cancel_button):
            row.addWidget(w)
        layout.addLayout(row)
        for button in (self.refresh_button,self.previous,self.next,self.inspect_button,self.restore_button,self.cancel_button):
            button.setAutoDefault(False)
        self.refresh_button.clicked.connect(self.refresh)
        self.previous.clicked.connect(lambda:self._page(-1))
        self.next.clicked.connect(lambda:self._page(1))
        self.inspect_button.clicked.connect(self.inspect)
        self.restore_button.clicked.connect(self.restore)
        self.cancel_button.clicked.connect(self.deactivate)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.cellDoubleClicked.connect(lambda *_:self.inspect())
        self._actions()

    def _active(self):
        return not self.retired and self.isVisible() and self.pane._active_tab()

    def _selected(self):
        if self.overview is None or self.table.currentRow()<0:
            return None
        index=self.page*PAGE+self.table.currentRow()
        return self.overview.entries[index] if index<len(self.overview.entries) else None

    def _actions(self):
        entry=self._selected()
        self.table.setEnabled(not self.busy)
        self.refresh_button.setEnabled(not self.busy)
        self.inspect_button.setEnabled(not self.busy and entry is not None)
        self.restore_button.setEnabled(bool(not self.busy and self.detail and self.detail.ready and self.detail.entry==entry))
        self.cancel_button.setEnabled(self.busy and self.permit.is_set())
        self.previous.setEnabled(not self.busy and self.page>0)
        self.next.setEnabled(bool(not self.busy and self.overview and (self.page+1)*PAGE<len(self.overview.entries)))

    def _selection(self):
        self.detail=self.details.get(self._selected())
        if self.detail is not None:
            self.message.setText(f"{self.detail.state}. {self.detail.reason}")
        self._actions()

    def _render(self):
        entries=self.overview.entries if self.overview else ()
        shown=entries[self.page*PAGE:(self.page+1)*PAGE]
        self.table.setRowCount(len(shown))
        for index,entry in enumerate(shown):
            detail=self.details.get(entry)
            state=detail.state if detail else (tr('Не проверено') if not entry.issue else entry.issue)
            values=(entry.path,entry.pointer.oid if entry.pointer else "",str(entry.pointer.size) if entry.pointer else "",state)
            for column,text in enumerate(values):
                item=QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(index,column,item)
        self.counter.setText(f"{self.page*PAGE+1 if shown else 0}–{self.page*PAGE+len(shown)} / {len(entries)}")
        self._actions()

    def _page(self,delta):
        if not self.busy:
            self.page+=delta
            self.detail=None
            self.table.clearSelection()
            self._render()

    def deactivate(self):
        self.permit.clear()
        if self.busy:
            self.message.setText(tr('Запрос отменён до публикации; ожидание результата.'))
        self._actions()

    def invalidate(self):
        self.deactivate()
        self.details.clear()
        self.detail=None
        self.message.setText(tr('Настройки изменились. Обновите список и повторите проверку файла.'))
        self._render()

    def _request(self,kind,entry=None,detail=None):
        if not self._active() or self.busy:
            return
        self.permit=IgnorePermit()
        self.busy=True
        self.message.setText(tr('Локальная проверка…'))
        self._actions()
        def done(value,error):
            if self.retired:
                return
            self.busy=False
            if error is not None:
                if entry is not None:
                    self.details.pop(entry,None)
                self.detail=None
                self.message.setText(explain_lfs_error(error))
            elif kind=="list":
                self.overview=value
                self.details.clear()
                self.detail=None
                self.page=0
                client=value.client
                self.client.setText(("Git LFS "+client.version if client.version else tr('Git LFS не найден'))+
                                    (tr(' · совместим') if client.compatible else tr(' · только обзор. ')+client.reason))
                self.message.setText(tr('Данные из индекса. Для файла выполните отдельную проверку.') if value.entries
                                     else tr('В индексе нет файлов с filter=lfs.'))
            else:
                self.detail=value
                self.details[entry]=value
                self.message.setText(f"{value.state}. {value.reason}"+
                    (tr(' Изменения Git проверьте вручную; внешний filter автоматически не запускается.')
                     if kind=="restore" else ""))
            self._render()
        if not self.controller.request_lfs(kind,self.session,self.permit,done,entry=entry,detail=detail):
            done(None,ValueError(tr('Другая операция выполняется или просмотр устарел.')))

    def refresh(self):
        self._request("list")

    def inspect(self):
        if (entry:=self._selected()) is not None:
            self._request("detail",entry)

    def restore(self):
        detail=self.detail
        if detail is None or not detail.ready or not self._active() or self.busy:
            return
        def confirm():
            pointer=detail.entry.pointer
            if QMessageBox.question(self,tr('Восстановить только локальный файл?'),
                    tr('{0}\nSHA-256: {1}\nРазмер: {2} байт\n\nБудет заменён только исходный pointer проверенным локальным payload. Загрузки из сети и Stage не будет.', detail.entry.path, pointer.oid, pointer.size)) != QMessageBox.StandardButton.Yes:
                return
            if self.detail is detail and self._selected()==detail.entry:
                self._request("restore",detail.entry,detail)
        dispatch_dialog_action(self.controller,self,confirm,lambda:(self.session,self.detail,self._selected()))

    def retire(self):
        self.retired=True
        self.permit.clear()
        self.done(QDialog.DialogCode.Rejected)

    def closeEvent(self,event):
        if self.busy:
            self.deactivate()
            event.ignore()
            return
        self.retired=True
        self.permit.clear()
        super().closeEvent(event)

    def reject(self):
        if self.retired:
            super().reject()
        else:
            self.close()
