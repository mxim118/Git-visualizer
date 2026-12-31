"""Native, owner-bound view for the bounded shared worktree registry."""
from git_visualizer.localization import tr
from git_visualizer.presentation.typography import mono_font
from PySide6.QtCore import QTimer, Qt
from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox

from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFormLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem,
)

from git_visualizer.domain.models.worktree import WorktreeAddPlan, WorktreeRemovePlan, WorktreeRefusal
from git_visualizer.application.errors import ManualActionCancelled
from git_visualizer.infrastructure.git.git_errors import GitEnvironmentUnverified, GitReadLimitError, GitTimeoutError
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.window_style import style_dialog_button, large_dialog_layout

PAGE = 100


def explain_worktree(error):
    if isinstance(error, (WorktreeRefusal, ManualActionCancelled)):
        return str(error)
    if isinstance(error, GitEnvironmentUnverified):
        return tr('Среда запуска содержит неподтверждённые параметры Git. Для локальной проверки откройте приложение из обычного терминала; защита не отключается.')
    if isinstance(error, GitReadLimitError):
        return tr('Вывод Git превысил допустимый предел. Список не подтверждён, запись недоступна.')
    if isinstance(error, GitTimeoutError):
        return tr('Истекло время выполнения Git. Состояние проверяется; автоматического повтора не будет.')
    return tr('Не удалось выполнить проверку или команду Git. Обновите список; автоматического удаления или повтора не будет.')


class WorktreesDialog(QDialog):
    def __init__(self, pane, view):
        super().__init__(pane)
        self.pane, self.controller, self.view = pane, pane.controller, view
        self.snapshot = self.preview = None
        self.page = 0
        self._busy = self._writing = self._retired = False
        self.setObjectName("worktrees_dialog")
        self.setWindowTitle(tr('Рабочие деревья'))
        self.resize(900, 600)
        layout = large_dialog_layout(self)
        self.status = QLabel(tr('Загрузка списка…'), self)
        self.status.setObjectName("worktree_status")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 4, self)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setObjectName("worktree_table")
        self.table.setHorizontalHeaderLabels((tr('Путь'), tr('Ветка'), tr('Коммит'), tr('Состояние')))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 150)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(3, 250)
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

        form = QFormLayout()
        self.branch = QuietComboBox(self)
        self.branch.setObjectName("worktree_branch")
        self.oid = QLineEdit(self)
        self.oid.setObjectName("worktree_oid")
        self.oid.setPlaceholderText(tr('Полный OID локального коммита (40 hex)'))
        self.target = QLineEdit(self)
        self.target.setObjectName("worktree_target")
        self.target.setPlaceholderText(tr('Абсолютный путь к новой, ещё не созданной папке'))
        form.addRow(tr('Ветка / detached:'), self.branch)
        form.addRow(tr('Коммит detached:'), self.oid)
        form.addRow(tr('Новая папка:'), self.target)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.open_button = QPushButton(tr('Открыть'), self)
        self.open_button.setObjectName("worktree_open")
        self.add_button = QPushButton(tr('Добавить рабочее дерево'), self)
        self.add_button.setObjectName("worktree_add")
        self.remove_button = QPushButton(tr('Удалить выбранное дерево'), self)
        style_dialog_button(self.remove_button, role="danger")
        self.remove_button.setObjectName("worktree_remove")
        self.open_button.setDefault(True)
        for button in (self.prev, self.more, self.reload, self.add_button, self.remove_button):
            button.setAutoDefault(False)
        actions.addWidget(self.open_button)
        actions.addStretch()
        actions.addWidget(self.add_button)
        actions.addWidget(self.remove_button)
        layout.addLayout(actions)
        self.prev.clicked.connect(lambda: self._page(-1))
        self.more.clicked.connect(lambda: self._page(1))
        self.reload.clicked.connect(self.load)
        self.table.itemSelectionChanged.connect(self._controls)
        self.table.cellDoubleClicked.connect(lambda *_: self.open_selected())
        self.branch.currentIndexChanged.connect(self._controls)
        self.oid.textChanged.connect(self._controls)
        self.target.textChanged.connect(self._controls)
        self.open_button.clicked.connect(self.open_selected)
        self.add_button.clicked.connect(self.prepare_add)
        self.remove_button.clicked.connect(self.prepare_remove)
        self._controls()

    def _active(self):
        return (not self._retired and self.isVisible() and self.pane._active_tab()
                and self.view == self.controller._worktree_view)

    def _selected(self):
        index = self.table.currentRow()
        if self.snapshot is None or index < 0:
            return None
        number = self.page * PAGE + index
        return self.snapshot.entries[number] if number < len(self.snapshot.entries) else None

    def _closed_target(self, entry):
        return bool(entry and entry.location and self.pane._tab_host
                    and self.pane._tab_host.can_remove_worktree(entry.location))

    def _controls(self):
        ready = bool(self.snapshot is not None and not self._busy and not self._retired)
        writable = bool(ready and self.snapshot.complete and self.controller.operation_state is None)
        entry = self._selected()
        self.table.setEnabled(ready)
        self.prev.setEnabled(ready and self.page > 0)
        self.more.setEnabled(ready and (self.page + 1) * PAGE < len(self.snapshot.entries))
        self.reload.setEnabled(not self._busy and not self._retired)
        self.branch.setEnabled(writable)
        detached = self.branch.currentData() is None
        self.oid.setEnabled(writable and detached)
        self.target.setEnabled(writable)
        self.open_button.setEnabled(bool(ready and entry and entry.location))
        self.add_button.setEnabled(bool(writable and self.target.text() and
                                        (self.branch.currentData() is not None or self.oid.text())))
        allowed = bool(writable and entry and entry.removable
                       and entry.location != self.snapshot.source and self._closed_target(entry))
        self.remove_button.setEnabled(allowed)
        self.remove_button.setToolTip(tr('Удалить только закрытое, чистое и проверенное связанное дерево; ветка сохранится.')
                                      if allowed else tr('Удаление недоступно: дерево основное, открыто, заблокировано или не проверено.'))

    def _page(self, direction):
        if self._busy or self.snapshot is None:
            return
        self.page = max(0, min((len(self.snapshot.entries) - 1) // PAGE, self.page + direction))
        self._show_entries()

    def _show_entries(self):
        entries = self.snapshot.entries if self.snapshot else ()
        self.table.setRowCount(0)
        for i, entry in enumerate(entries[self.page * PAGE:(self.page + 1) * PAGE]):
            self.table.insertRow(i)
            kinds = [tr('Основное') if entry.main else tr('Связанное')]
            if self.snapshot and entry.location == self.snapshot.source:
                kinds.append(tr('текущее'))
            if entry.locked is True:
                kinds.append(tr('заблокировано'))
            elif entry.locked is None:
                kinds.append(tr('блокировка не проверена'))
            if entry.prunable:
                kinds.append(tr('недоступно (prunable)'))
            if entry.reason:
                kinds.append(entry.reason)
            elif entry.location and self.pane._tab_host and not self._closed_target(entry):
                kinds.append(tr('открыто'))
            values = (str(entry.path), entry.branch.removeprefix("refs/heads/") if entry.branch
                      else "detached" if entry.detached else "—", entry.oid[:12] if entry.oid else "—",
                      "; ".join(kinds))
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 2:
                    item.setFont(mono_font(item.font()))
                item.setToolTip(entry.oid if col == 2 and entry.oid else value)
                self.table.setItem(i, col, item)
        self.page_label.setText(f"{self.page + 1} / {max(1, (len(entries) + PAGE - 1) // PAGE)}")
        if self.table.rowCount():
            self.table.selectRow(0)
        self._controls()

    def load(self):
        if self._busy or not self._active():
            return
        self._busy = True
        self.snapshot = self.preview = None
        self.page = 0
        self.table.setRowCount(0)
        self.branch.clear()
        self.status.setText(tr('Загрузка и проверка списка…'))
        self._controls()
        if not self.controller.load_worktrees(self.view, self._loaded):
            self._busy = False
            self.status.setText(tr('Репозиторий занят. Повторите обновление списка.'))
            self._controls()
        elif self.controller.worktree_list_waiting:
            self.status.setText(tr('Ожидание текущего локального чтения. Список загрузится автоматически…'))

    def _publish(self, snapshot, error=None):
        self.snapshot = snapshot
        self.page = 0
        self.branch.clear()
        if snapshot is not None:
            for branch in snapshot.branches:
                self.branch.addItem(branch.name, branch)
            self.branch.addItem(tr('Detached — указать полный OID'), None)
        if error is not None:
            self.status.setText(explain_worktree(error) + (tr(' Список перечитан.') if snapshot else tr(' Список не подтверждён.')))
        elif snapshot and snapshot.warning:
            self.status.setText(snapshot.warning)
        elif snapshot:
            self.status.setText(tr('Рабочих деревьев: {0}.', len(snapshot.entries)) if snapshot.entries else tr('Список пуст.'))
        self._show_entries()

    def _loaded(self, snapshot, error):
        if self._retired:
            return
        self._busy = False
        self._publish(snapshot, error)

    def open_selected(self):
        row = self._selected()
        if not self._active() or self._busy or not row or not row.location or self.pane._tab_host is None:
            return
        host, pane, source = self.pane._tab_host, self.pane, self.snapshot.source
        self.close()
        host.request_open(str(row.path), expected_location=row.location,
                          origin_guard=lambda: host.active_pane is pane and pane.controller.location == source)

    def prepare_add(self):
        if not self._active() or not self.add_button.isEnabled():
            return
        branch = self.branch.currentData()
        self._prepare(target=self.target.text(), branch=branch.name if branch else None,
                      oid=branch.oid if branch else self.oid.text().strip())

    def prepare_remove(self):
        entry = self._selected()
        if not self._active() or not self.remove_button.isEnabled() or not self._closed_target(entry):
            return
        self._prepare(entry=entry)

    def _prepare(self, **args):
        self._busy = True
        self.preview = None
        self.status.setText(tr('Проверка выбранного действия…'))
        self._controls()
        if not self.controller.prepare_worktree(self.view, self.snapshot, self._prepared, **args):
            self._busy = False
            self.status.setText(tr('Не удалось начать проверку. Обновите список.'))
            self._controls()

    def _prepared(self, plan, error):
        if not self._active():
            return
        if error is not None:
            self._busy = False
            self.status.setText(explain_worktree(error))
            self._controls()
            return
        self.preview = plan
        self.status.setText(tr('Ожидается подтверждение действия.'))
        # TaskRunner releases the preview reservation after succeeded returns.
        QTimer.singleShot(0, self._offer_confirmation)

    def _offer_confirmation(self):
        if not self._active() or self.preview is None:
            return
        plan = self.preview
        self._busy = False
        self._controls()
        dispatch_dialog_action(self.controller, self, lambda: self._confirm(plan),
                               lambda: (self.view, self.preview, self._selected(),
                                        self.target.text(), self.branch.currentData(), self.oid.text()))

    def _confirm(self, plan):
        if not self._active() or self.preview is not plan:
            return
        if isinstance(plan, WorktreeRemovePlan):
            if not self._closed_target(plan.entry):
                self.status.setText(tr('Рабочее дерево открыто или открывается. Закройте вкладку.'))
                return
            title = tr('Удалить связанное рабочее дерево?')
            text = (tr('Папка будет удалена:\n{0}\n\nВетка / коммит: {1}\nЛокальная ветка не удаляется. Данные не должны быть изменены.', plan.entry.path, plan.entry.branch or plan.entry.oid))
        elif isinstance(plan, WorktreeAddPlan):
            title = tr('Добавить рабочее дерево?')
            text = tr('Создать рабочее дерево:\n{0}\n\nВетка / коммит: {1}\n{2}', plan.target, plan.branch or 'detached', plan.oid)
        else:
            return
        if QMessageBox.question(self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            self.status.setText(tr('Действие отменено.'))
            self.preview = None
            self._controls()
            return
        if not self._active() or self.preview is not plan or (
                isinstance(plan, WorktreeRemovePlan) and not self._closed_target(plan.entry)):
            self.status.setText(tr('Контекст изменился. Обновите список.'))
            return
        self._writing = self._busy = True
        self.status.setText(tr('Выполняется поздняя проверка и операция Git…'))
        self._controls()
        if not self.controller.perform_worktree(self.view, plan, self._finished):
            self._writing = self._busy = False
            self.status.setText(tr('Действие не начато: контекст изменился или репозиторий занят.'))
            self._controls()

    def _finished(self, snapshot, error, current):
        self._writing = self._busy = False
        self.preview = None
        host = self.pane._tab_host
        if host is not None:
            host.invalidate_worktree_views(self.pane)
        if not current or self._retired:
            text = explain_worktree(error) if error else tr('Операция с рабочим деревом завершена. Обновите список.')
            if not self.pane._closing:
                if self.pane._active_tab():
                    self.pane.action_problem(text, title=tr('Рабочие деревья')) if error else self.pane.statusBar().showMessage(text)
                else:
                    self.pane._defer_tab_message(lambda: self.pane.statusBar().show_important_message(text))
            self.close()
            return
        self._publish(snapshot, error)
        if error is None:
            self.status.setText(tr('Операция завершена. Список подтверждён.'))
            self.target.clear()

    def deactivate(self):
        self._retired = True
        self.controller.cancel_worktree_view(self.view)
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
        self.controller.cancel_worktree_view(self.view)
        super().closeEvent(event)

    def reject(self):
        if self._writing and not self._retired:
            self.status.setText(tr('Дождитесь завершения операции.'))
            return
        self._retired = True
        self.controller.cancel_worktree_view(self.view)
        super().reject()
