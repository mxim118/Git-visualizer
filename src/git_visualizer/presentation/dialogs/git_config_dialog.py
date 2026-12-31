"""Two and only two Git settings; local and effective provenance stay separate."""
from git_visualizer.localization import tr
from PySide6.QtCore import Qt
from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox

from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem,
)

from git_visualizer.application.errors import ManualActionCancelled
from git_visualizer.domain.models.git_config import (
    ConfigKey, ConfigKind, ConfigPlan, ConfigRefusal, LogDate, native_value,
)
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.window_style import large_dialog_layout


def _description(key, item):
    if item.kind is ConfigKind.VALID:
        return native_value(key, item.value)
    if item.kind is ConfigKind.DUPLICATE:
        return tr('Несколько локальных значений ({0})', item.count)
    if item.kind is ConfigKind.EMPTY:
        return tr('Пустая строка (вне набора)')
    return tr(item.kind.value)


def _relation(row):
    if row.local.kind is ConfigKind.ABSENT:
        return tr('Наследование') if row.effective.count else tr('Нет явного значения')
    if row.local.kind is ConfigKind.DUPLICATE:
        return tr('Дубликаты Local: исправьте вручную')
    if row.local.kind is not ConfigKind.VALID:
        return tr('Local вне набора: исправьте вручную')
    if row.effective.kind is ConfigKind.VALID and row.effective.value == row.local.value:
        return tr('Совпадает с Local') + (tr('; несколько записей effective') if row.effective.count > 1 else "")
    return tr('Эффективное отличается от Local (другая область / include)')


def _explain(error):
    if isinstance(error, (ConfigRefusal, ManualActionCancelled)):
        return str(error)
    return tr('Git Config не подтверждён. Перечитайте значения; автоматического повтора не будет.')


class GitConfigDialog(QDialog):
    def __init__(self, pane, view):
        super().__init__(pane)
        self.pane, self.controller, self.view = pane, pane.controller, view
        self.snapshot = None
        self._busy = self._writing = self._retired = False
        self.setObjectName("git_config_dialog")
        self.setWindowTitle("Git Config")
        self.resize(880, 440)
        layout = large_dialog_layout(self)
        hint = QLabel(tr('Local — только общий физический config этого репозитория и связанных рабочих деревьев. Effective — фактическое последнее значение Git с учётом наследования и переопределений. Экраны, передающие явные флаги, могут выглядеть иначе.'), self)
        hint.setWordWrap(True)
        hint.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(hint)
        self.status = QLabel(tr('Загрузка…'), self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 4, self)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setObjectName("git_config_table")
        self.table.setHorizontalHeaderLabels((tr('Ключ'), tr('Local (общий)'), tr('Effective (последнее)'), tr('Состояние / область')))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 130)
        self.table.setColumnWidth(1, 200)
        self.table.setColumnWidth(2, 200)
        layout.addWidget(self.table, 1)
        choice = QHBoxLayout()
        self.value = QuietComboBox(self)
        self.value.setObjectName("git_config_value")
        choice.addWidget(QLabel(tr('Новое локальное значение:'), self))
        choice.addWidget(self.value, 1)
        self.save_button = QPushButton(tr('Изменить'), self)
        self.save_button.setObjectName("git_config_set")
        self.unset_button = QPushButton(tr('Снять локальное значение'), self)
        self.unset_button.setObjectName("git_config_unset")
        choice.addWidget(self.save_button)
        choice.addWidget(self.unset_button)
        layout.addLayout(choice)
        actions = QHBoxLayout()
        self.identity_button = QPushButton(tr('Имя и email (Git Identity)…'), self)
        self.identity_button.setObjectName("git_config_identity")
        self.reload = QPushButton(tr('Обновить'), self)
        self.reload.setDefault(True)
        for button in (self.identity_button, self.save_button, self.unset_button):
            button.setAutoDefault(False)
        actions.addWidget(self.identity_button)
        actions.addStretch()
        actions.addWidget(self.reload)
        layout.addLayout(actions)
        self.table.itemSelectionChanged.connect(self._selection)
        self.value.currentIndexChanged.connect(self._controls)
        self.reload.clicked.connect(self.load)
        self.identity_button.clicked.connect(self._identity)
        self.save_button.clicked.connect(lambda: self._confirm(self.value.currentData()))
        self.unset_button.clicked.connect(lambda: self._confirm(None))
        self._controls()

    def _active(self):
        return (not self._retired and self.isVisible() and self.pane._active_tab()
                and self.view == self.controller._config_view)

    def _row(self):
        n = self.table.currentRow()
        if self.snapshot is None or n < 0 or n >= len(self.snapshot.rows):
            return None
        return self.snapshot.rows[n]

    def _controls(self):
        ready = self._active() and not self._busy
        row = self._row()
        editable = bool(ready and row and row.editable and not self.snapshot.locked
                        and self.controller.operation_state is None)
        self.table.setEnabled(not self._busy)
        self.value.setEnabled(editable)
        self.reload.setEnabled(ready)
        self.identity_button.setEnabled(ready)
        self.save_button.setText(tr('Добавить') if row and row.local.kind is ConfigKind.ABSENT else tr('Изменить'))
        self.save_button.setEnabled(bool(editable and self.value.currentIndex() >= 0
                                    and (row.local.kind is ConfigKind.ABSENT or self.value.currentData() != row.local.value)))
        self.unset_button.setEnabled(bool(editable and row.local.kind is ConfigKind.VALID))

    def _selection(self):
        row = self._row()
        self.value.blockSignals(True)
        self.value.clear()
        if row:
            values = range(100) if row.key is ConfigKey.DIFF_CONTEXT else tuple(LogDate)
            for value in values:
                self.value.addItem(native_value(row.key, value), value)
            preferred = row.local.value if row.local.kind is ConfigKind.VALID else row.effective.value
            if preferred is None:
                preferred = 3 if row.key is ConfigKey.DIFF_CONTEXT else LogDate.SHORT
            for i in range(self.value.count()):
                if self.value.itemData(i) == preferred:
                    self.value.setCurrentIndex(i)
                    break
        self.value.blockSignals(False)
        self._controls()

    def _render(self, key=None):
        self.table.blockSignals(True)
        self.table.clearContents()
        rows = self.snapshot.rows if self.snapshot else ()
        self.table.setRowCount(len(rows))
        selected = 0
        for n, row in enumerate(rows):
            effective = _description(row.key, row.effective)
            if row.effective.count > 1:
                effective += tr(' ({0} записей)', row.effective.count)
            values = (row.key.value, _description(row.key, row.local), effective, _relation(row))
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(n, col, item)
            if row.key is key:
                selected = n
        if rows:
            self.table.selectRow(selected)
        self.table.blockSignals(False)
        self._selection()

    def load(self):
        if not self._active() or self._busy:
            return
        row = self._row()
        key = row.key if row else None
        self.snapshot = None
        self._busy = True
        self.status.setText(tr('Чтение двух разрешённых ключей…'))
        self._render()
        if not self.controller.load_git_config(self.view, lambda value, error: self._loaded(value, error, key)):
            self._busy = False
            self.status.setText(tr('Репозиторий занят. Повторите после завершения операции.'))
            self._controls()

    def _loaded(self, value, error, key=None):
        if self._retired:
            return
        self._busy = False
        self.snapshot = value
        self.status.setText(_explain(error) if error else
                            tr('Обнаружен config.lock; запись недоступна.') if value.locked else
                            tr('Локальные и эффективные значения перечитаны.'))
        self._render(key)

    def _identity(self):
        if self._active() and not self._busy:
            self.close()
            self.pane._open_identity_dialog()

    def _confirm(self, value):
        row = self._row()
        if not self._active() or self._busy or row is None:
            return
        if value is None and not self.unset_button.isEnabled() or value is not None and not self.save_button.isEnabled():
            return
        plan = ConfigPlan(snapshot=self.snapshot, key=row.key, value=value)
        label = tr('Снять локальное значение') if value is None else tr('Установить {0}', native_value(plan.key, value))
        message = (tr('{0} для {1}?\n\nБудет изменён только общий локальный config этого репозитория и связанных рабочих деревьев. Глобальные и worktree-specific настройки не меняются. Effective может по-прежнему отличаться из-за переопределения.', label, plan.key.value))
        if QMessageBox.question(self, tr('Подтвердите Git Config'), message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not self._active() or self.snapshot is not plan.snapshot or self._row() != row:
            return

        def submit():
            if not self._active() or self.snapshot is not plan.snapshot or self._row() != row:
                return False
            self._busy = self._writing = True
            self.status.setText(tr('Повторная проверка и локальная запись…'))
            self._controls()
            if self.controller.apply_git_config(self.view, plan, lambda result, error, current, location:
                                                self._finished(plan, result, error, current, location)):
                return True
            self._busy = self._writing = False
            self.status.setText(tr('Репозиторий или общий config занят. Проверьте значения и повторите.'))
            self._controls()
            return False
        dispatch_dialog_action(self.controller, self, submit,
                               lambda: (self.view, self.snapshot, self._row(), self.value.currentData()))

    def _finished(self, plan, result, error, current, location):
        self._busy = self._writing = False
        if result is not None and result.writer_attempted and self.pane._tab_host is not None:
            self.pane._tab_host.invalidate_common_config_views(self.pane, location)
        text = _explain(error) if error else result.message
        if self._retired or not current:
            if not self.pane._closing:
                if self.pane._active_tab():
                    self.pane.action_problem(text, title="Git Config") if error or not result.verified else self.pane.statusBar().showMessage(text)
                else:
                    self.pane._defer_tab_message(lambda: self.pane.statusBar().show_important_message(text))
            self.close()
            return
        self.snapshot = result.snapshot if result else None
        self.status.setText(text)
        self._render(plan.key)

    def deactivate(self):
        self._retired = True
        self.controller.cancel_git_config_view(self.view)
        if self._writing:
            self.hide()
        else:
            self.close()

    def closeEvent(self, event):
        if self._writing and not self._retired:
            self.status.setText(tr('Дождитесь завершения записи.'))
            event.ignore()
            return
        self._retired = True
        self.controller.cancel_git_config_view(self.view)
        super().closeEvent(event)

    def reject(self):
        if self._writing and not self._retired:
            self.status.setText(tr('Дождитесь завершения записи.'))
            return
        self._retired = True
        self.controller.cancel_git_config_view(self.view)
        super().reject()
