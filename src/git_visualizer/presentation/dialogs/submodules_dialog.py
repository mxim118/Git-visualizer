"""Bounded modeless module browser, with explicit detail/confirmation."""
from git_visualizer.localization import tr
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem,
)

from git_visualizer.application.errors import ManualActionCancelled
from git_visualizer.domain.models.submodule import SubmoduleRefusal, SubmoduleState
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.window_style import large_dialog_layout

PAGE = 100


def _explain(error):
    if isinstance(error, (SubmoduleRefusal, ManualActionCancelled)):
        return str(error)
    return tr('Проверка Git не завершилась. Обновите список; автоматического повтора не будет.')


class SubmodulesDialog(QDialog):
    def __init__(self, pane, view):
        super().__init__(pane)
        self.pane, self.controller, self.view = pane, pane.controller, view
        self.snapshot = self.detail = None
        self.page = 0
        self._busy = self._writing = self._retired = False
        self.setObjectName("submodules_dialog")
        self.setWindowTitle(tr('Подмодули'))
        self.resize(1040, 620)
        layout = large_dialog_layout(self)
        self.status = QLabel(tr('Загрузка списка…'), self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 5, self)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setObjectName("submodule_table")
        self.table.setHorizontalHeaderLabels((tr('Путь'), tr('OID в HEAD'), tr('OID индекса'), tr('HEAD подмодуля'), tr('Состояние')))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for i in range(1, 4):
            self.table.setColumnWidth(i, 125)
        self.table.setColumnWidth(4, 195)
        layout.addWidget(self.table, 1)
        navigation = QHBoxLayout()
        self.prev = QPushButton(tr('Назад'), self)
        self.more = QPushButton(tr('Далее'), self)
        self.page_label = QLabel(self)
        self.reload = QPushButton(tr('Обновить список'), self)
        for widget in (self.prev, self.page_label, self.more):
            navigation.addWidget(widget)
        navigation.addStretch()
        navigation.addWidget(self.reload)
        layout.addLayout(navigation)
        self.info = QLabel(tr('Выберите строку и проверьте её. Список сам не запускает проверку каждого подмодуля.'), self)
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        actions = QHBoxLayout()
        self.inspect_button = QPushButton(tr('Проверить выбранный'), self)
        self.open_button = QPushButton(tr('Открыть'), self)
        self.checkout_button = QPushButton(tr('Перейти к закреплённому коммиту'), self)
        self.inspect_button.setDefault(True)
        for button in (self.prev, self.more, self.reload, self.open_button, self.checkout_button):
            button.setAutoDefault(False)
        actions.addWidget(self.inspect_button)
        actions.addWidget(self.open_button)
        actions.addStretch()
        actions.addWidget(self.checkout_button)
        layout.addLayout(actions)
        self.prev.clicked.connect(lambda: self._page(-1))
        self.more.clicked.connect(lambda: self._page(1))
        self.reload.clicked.connect(self.load)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.cellDoubleClicked.connect(lambda *_: self.open_selected() if self.open_button.isEnabled() else self.inspect())
        self.inspect_button.clicked.connect(self.inspect)
        self.open_button.clicked.connect(self.open_selected)
        self.checkout_button.clicked.connect(self.checkout)
        self._controls()

    def _active(self):
        return (not self._retired and self.isVisible() and self.pane._active_tab()
                and self.view == self.controller._submodule_view)

    def _selected(self):
        if self.snapshot is None or self.table.currentRow() < 0:
            return None
        n = self.page * PAGE + self.table.currentRow()
        return self.snapshot.entries[n] if n < len(self.snapshot.entries) else None

    def _controls(self):
        ready = self._active() and not self._busy
        row = self._selected()
        detail = self.detail if self.detail and self.detail.entry == row else None
        self.table.setEnabled(not self._busy)
        self.reload.setEnabled(ready)
        self.prev.setEnabled(ready and self.page > 0)
        self.more.setEnabled(bool(ready and self.snapshot and (self.page + 1) * PAGE < len(self.snapshot.entries)))
        self.inspect_button.setEnabled(bool(ready and row))
        self.open_button.setEnabled(bool(ready and detail and detail.location))
        self.checkout_button.setEnabled(bool(ready and detail and detail.plan
            and detail.plan.old_oid != detail.plan.target_oid and self.controller.operation_state is None))

    def _selection(self):
        if self.detail and self.detail.entry != self._selected():
            self.detail = None
            self.info.setText(tr('Проверьте выбранный подмодуль.'))
        self._controls()

    def _row_values(self, entry):
        detail = self.detail if self.detail and self.detail.entry == entry else None
        state = detail.state if detail else SubmoduleState.CONFLICT if entry.unmerged or not entry.index_oid else SubmoduleState.UNKNOWN
        return entry.path, entry.head_oid, entry.index_oid, detail.oid if detail else None, tr(state.value)

    def _render(self, selected=None):
        rows = self.snapshot.entries if self.snapshot else ()
        self.table.blockSignals(True)
        self.table.clearContents()
        page = rows[self.page * PAGE:(self.page + 1) * PAGE]
        self.table.setRowCount(len(page))
        for i, entry in enumerate(page):
            for col, value in enumerate(self._row_values(entry)):
                shown = value[:12] if value and col in (1, 2, 3) else value or "—"
                item = QTableWidgetItem(shown)
                item.setToolTip(value or "—")
                self.table.setItem(i, col, item)
            if entry == selected:
                self.table.selectRow(i)
        self.table.blockSignals(False)
        self.page_label.setText(f"{self.page + 1} / {max(1, (len(rows)+PAGE-1)//PAGE)}")
        self._controls()

    def _page(self, delta):
        if not self._busy:
            self.page += delta
            self.detail = None
            self._render()
            self.info.setText(tr('Проверьте выбранный подмодуль.'))

    def load(self):
        if not self._active() or self._busy:
            return
        self._busy = True
        self.snapshot = self.detail = None
        self.page = 0
        self.status.setText(tr('Загрузка списка…'))
        self._render()
        if not self.controller.load_submodules(self.view, self._loaded):
            self._busy = False
            self.status.setText(tr('Репозиторий занят. Повторите после завершения операции.'))
            self._controls()
        elif self.controller.submodule_list_waiting:
            self.status.setText(tr('Ожидание текущего локального чтения. Список загрузится автоматически…'))

    def _loaded(self, snapshot, error):
        if self._retired:
            return
        self._busy = False
        self.snapshot = snapshot
        self.status.setText(_explain(error) if error else tr('Найдено подмодулей: {0}.', len(snapshot.entries)) +
                            (" " + snapshot.warning if snapshot.warning else ""))
        self.info.setText(tr('Выберите строку и проверьте её. Сеть и рекурсивное обновление не используются.'))
        self._render()

    def inspect(self):
        row = self._selected()
        if not self._active() or self._busy or row is None:
            return
        self._busy = True
        self.detail = None
        self.info.setText(tr('Проверяется только выбранный подмодуль…'))
        self._controls()
        if not self.controller.inspect_submodule(self.view, self.snapshot, row, self._inspected):
            self._busy = False
            self.info.setText(tr('Репозиторий занят или список устарел. Обновите и повторите.'))
            self._controls()

    def _inspected(self, detail, error):
        if self._retired:
            return
        self._busy = False
        self.detail = detail
        if error or detail is None:
            self.info.setText(_explain(error))
        else:
            text = (tr('{0}. HEAD: {1}; ветка: {2}.', tr(detail.state.value), detail.oid or '—', detail.branch or tr('detached / не определена')))
            if detail.reason:
                text += "\n" + detail.reason
            self.info.setText(text)
        self._render(selected=detail.entry if detail else self._selected())

    def open_selected(self):
        row = self._selected()
        detail = self.detail
        if not self._active() or self._busy or not detail or detail.entry != row or detail.location is None:
            return
        host = self.pane._tab_host
        self._busy = True
        self._controls()
        def checked(location, error):
            self._busy = False
            if not self._active():
                return
            if error or location != detail.location:
                self.detail = None
                self.info.setText(_explain(error))
                self._controls()
                return
            self._controls()
            # Same guarded opening pipeline as Worktrees; exact own root only.
            host.request_open(str(location.worktree.path), expected_location=location,
                origin_guard=lambda: self._active() and self.detail is detail and self._selected() == row)
        if not self.controller.verify_submodule_open(self.view, self.snapshot, detail, checked):
            self._busy = False
            self.detail = None
            self.info.setText(tr('Репозиторий занят или проверка устарела. Проверьте снова.'))
            self._controls()

    def checkout(self):
        if not self.checkout_button.isEnabled() or not self._active():
            return
        plan = self.detail.plan
        text = (tr('Подмодуль: {0}\nТекущий HEAD: {1}\nТекущая ветка: {2}\nЦелевой stage 0: {3}\n\nПерейти в detached HEAD только в локальном подмодуле?\nИндекс, HEAD и файлы суперрепозитория вне этого подмодуля не меняются. Git не скачивает объекты и не обновляет другие подмодули.', plan.entry.path, plan.old_oid, plan.branch or 'detached', plan.target_oid))
        if QMessageBox.question(self, tr('Подтвердите локальный checkout'), text,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not self._active() or not self.detail or self.detail.plan is not plan:
            return
        def submit():
            if not self._active() or not self.detail or self.detail.plan is not plan:
                return False
            self._busy = self._writing = True
            self.info.setText(tr('Повторная проверка и локальный checkout…'))
            self._controls()
            if self.controller.perform_submodule(self.view, plan, self._finished):
                return True
            self._busy = self._writing = False
            self.info.setText(tr('Другая операция с родителем или подмодулем уже выполняется. Повторите после проверки.'))
            self._controls()
            return False
        dispatch_dialog_action(self.controller, self, submit, lambda: (self.view, self.snapshot, self.detail))

    def _finished(self, snapshot, detail, error, current, child, projected):
        self._busy = self._writing = False
        host = self.pane._tab_host
        if host is not None:
            host.submodule_checkout_finished(self.pane, child, projected=projected, confirmed=error is None)
        if self._retired or not current:
            if not self.pane._closing:
                text = _explain(error) if error else tr('Локальный checkout подмодуля подтверждён.')
                if self.pane._active_tab():
                    self.pane.action_problem(text, title=tr('Подмодули')) if error else self.pane.statusBar().showMessage(text)
                else:
                    self.pane._defer_tab_message(lambda: self.pane.statusBar().show_important_message(text))
            self.close()
            return
        self.snapshot = snapshot
        self.detail = detail
        self.status.setText(_explain(error) if error else tr('Локальный checkout подтверждён. Индекс и HEAD родителя сохранены.'))
        if error:
            self.info.setText(tr('Состояние не подтверждено. Обновите список и проверьте фактический HEAD.'))
            self.page = 0
            self._render()
        else:
            self._inspected(detail, None)

    def deactivate(self):
        self._retired = True
        self.controller.cancel_submodule_view(self.view)
        if self._writing:
            self.hide()
        else:
            self.close()

    def closeEvent(self, event):
        if self._writing and not self._retired:
            self.status.setText(tr('Дождитесь завершения операции.'))
            event.ignore()
            return
        self._retired = True
        self.controller.cancel_submodule_view(self.view)
        super().closeEvent(event)

    def reject(self):
        if self._writing and not self._retired:
            self.status.setText(tr('Дождитесь завершения операции.'))
            return
        self._retired = True
        self.controller.cancel_submodule_view(self.view)
        super().reject()
