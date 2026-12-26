"""Review a bounded editable pick/drop plan; all Git work stays in the controller."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QLabel, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView,
)

from git_visualizer.domain.models.interactive_rebase import (
    InteractiveRebasePlan, ReplayAction, ReplayStep,
)
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.action_feedback import show_action_feedback
from git_visualizer.presentation.widgets.window_style import large_dialog_layout, action_row
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from .reset_dialog import message


def explain(error):
    if isinstance(error, GitLocalReadUnavailable):
        value = str(error)
        if "ignored" in value or "obstruct" in value:
            return "Путь пересекается с локальным файлом или каталогом. Освободите затрагиваемый путь вручную."
        if "hook" in value or "configuration" in value or "attribute" in value or "signing" in value:
            return "Не удалось доказать безопасность настроек Git, hooks или атрибутов. Изменения не запускаются автоматически."
        if "message" in value:
            return "Нельзя гарантировать точное исходное сообщение коммита. Измените план; для объединения используйте явный Squash."
        if "linear" in value or "ancestor" in value or "range" in value:
            return "Нужен непрерывный линейный диапазон текущей ветки из 1–100 коммитов."
        if "clean" in value or "worktree changes" in value:
            return "Для интерактивного Rebase нужны чистые индекс и рабочее дерево."
        if "changed" in value or "current" in value:
            return "Контекст изменился. Обновите предпросмотр и подтвердите новый план."
        if "outcome" in value or "session" in value or "receipt" in value:
            return "Состояние операции не удалось доказать. Проверьте текущее состояние Git; автоматического повтора не будет."
        return "Не удалось безопасно проверить историю или затрагиваемые пути. Операция не запускается без подтверждённых данных."
    return message(error)


class InteractiveRebaseDialog(QDialog):
    stopped = Signal()

    def __init__(self, controller, view, parent):
        super().__init__(parent)
        self.controller, self.view = controller, view
        self.preview = None
        self.steps = []
        self.writing = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("Интерактивный Rebase")
        self.resize(840, 480)
        layout = large_dialog_layout(self)
        self.details = QLabel("Загрузка диапазона…")
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.details)
        self.table = QTableWidget(0, 4)
        self.table.setObjectName("interactive_rebase_plan")
        self.table.setHorizontalHeaderLabels(("Исходный №", "Действие", "OID", "Сообщение"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 100)
        self.table.setColumnWidth(1, 150)
        self.table.setColumnWidth(2, 285)
        layout.addWidget(self.table)
        self.up, self.down = QPushButton("Выше"), QPushButton("Ниже")
        self.toggle = QPushButton("Оставить / исключить")
        edit = action_row()
        for button in (self.up, self.down, self.toggle):
            edit.addWidget(button)
            button.setAutoDefault(False)
        layout.addLayout(edit)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = action_row()
        self.apply, self.retry, self.cancel = QPushButton("Переписать"), QPushButton("Обновить"), QPushButton("Отмена")
        for button in (self.apply, self.retry, self.cancel):
            buttons.addWidget(button)
            button.setAutoDefault(False)
        self.cancel.setDefault(True)
        layout.addLayout(buttons)
        self.up.clicked.connect(lambda: self.move(-1))
        self.down.clicked.connect(lambda: self.move(1))
        self.toggle.clicked.connect(self.flip)
        self.table.itemSelectionChanged.connect(self.update_buttons)
        self.retry.clicked.connect(self.load)
        self.apply.clicked.connect(self.submit)
        self.cancel.clicked.connect(self.reject)
        self.controller.branch_review_ready.connect(self.ready)
        self.controller.branch_review_finished.connect(self.finished_write)
        self.finished.connect(lambda: self.controller.close_branch_review(view))
        self.update_buttons()

    def load(self):
        if self.writing:
            return
        self.preview = None
        self.steps = []
        self.table.setRowCount(0)
        self.details.setText("Проверка локальной истории…")
        self.status.clear()
        self.update_buttons()
        if not self.controller.read_branch_review(self.view):
            self.status.setText("Предпросмотр недоступен. Повторите после загрузки.")

    def ready(self, view, value, error):
        if view != self.view or self.writing:
            return
        if error is not None:
            self.details.setText("Диапазон недоступен")
            self.status.setText(explain(error))
            self.update_buttons()
            return
        if value is None:
            return
        self.preview = value
        self.steps = [ReplayStep(oid=row.oid, action=ReplayAction.PICK) for row in value.rows]
        self.details.setText(f"Ветка: {value.branch.removeprefix('refs/heads/')}\n"
                             f"База (не включена): {value.base}\nHEAD: {value.head}")
        self.render(0)

    def plan(self):
        if self.preview is None:
            return None
        value = InteractiveRebasePlan(preview=self.preview, steps=tuple(self.steps))
        try:
            value.validate()
        except ValueError:
            return None
        return value

    def render(self, selected):
        if self.preview is None:
            return
        source = {r.oid: (i+1, r.subject, r.message_safe) for i, r in enumerate(self.preview.rows)}
        self.table.setRowCount(len(self.steps))
        for i, entry in enumerate(self.steps):
            number, subject, safe = source[entry.oid]
            action = "Оставить" if entry.action is ReplayAction.PICK else "Исключить"
            if not safe and entry.action is ReplayAction.PICK:
                action = "Оставить (нельзя)"
            for j, text in enumerate((str(number), action, entry.oid, subject)):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(i, j, item)
        self.table.selectRow(selected)
        self.update_buttons()

    def move(self, offset):
        index = self.table.currentRow()
        target = index + offset
        if self.writing or index < 0 or not 0 <= target < len(self.steps):
            return
        self.steps[index], self.steps[target] = self.steps[target], self.steps[index]
        self.render(target)

    def flip(self):
        index = self.table.currentRow()
        if self.writing or not 0 <= index < len(self.steps):
            return
        row = self.steps[index]
        self.steps[index] = ReplayStep(oid=row.oid, action=(
            ReplayAction.DROP if row.action is ReplayAction.PICK else ReplayAction.PICK))
        self.render(index)

    def update_buttons(self):
        selected = self.table.currentRow()
        live = self.preview is not None and not self.writing
        self.up.setEnabled(live and selected > 0)
        self.down.setEnabled(live and 0 <= selected < len(self.steps)-1)
        self.toggle.setEnabled(live and selected >= 0)
        self.apply.setEnabled(live and self.plan() is not None)
        if live:
            kept = sum(row.action is ReplayAction.PICK for row in self.steps)
            unsafe = {r.oid for r in self.preview.rows if not r.message_safe}
            if any(s.oid in unsafe and s.action is ReplayAction.PICK for s in self.steps):
                self.status.setText("Git не гарантирует точность исходного сообщения отмеченного коммита. "
                                    "Измените план или исключите этот коммит явно. Репозиторий не изменён.")
            else:
                self.status.setText(f"Сохраняются: {kept}; исключаются: {len(self.steps)-kept}. "
                                    "Коммиты могут получить новые OID. Изменения ещё не выполнены.")

    def submit(self):
        if self.plan() is not None:
            dispatch_dialog_action(self.controller, self, self._submit_now,
                lambda: (self.view, self.preview, tuple(self.steps)), require_tree=True)

    def _submit_now(self):
        plan = self.plan()
        if plan is None or self.writing:
            return
        kept = sum(step.action is ReplayAction.PICK for step in plan.steps)
        question = (f"Переписать {plan.preview.branch.removeprefix('refs/heads/')}?\n"
                    f"В новом порядке останется {kept} из {len(plan.steps)} коммитов. "
                    "OID изменённых коммитов могут измениться; прежние подписи могут не сохраниться. Это может затронуть ссылки коллег. "
                    "Приложение не отправляет историю в remote.")
        if QMessageBox.question(self, "Подтвердите изменение истории", question,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if plan.preview.published and QMessageBox.warning(
                self, "Есть remote-tracking ссылки",
                "Часть исходных коммитов достижима из remote-tracking веток. "
                "Вы подтверждаете переписывание локальной истории?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not self.controller.perform_interactive_rebase(self.view, plan):
            show_action_feedback(self, "Rebase не начат", "Контекст изменился. Перечитайте диапазон.")
            self.load()
            return
        self.writing = True
        self.status.setText("Git выполняется. Дождитесь проверки результата.")
        self.retry.setEnabled(False)
        self.cancel.setEnabled(False)
        self.table.setEnabled(False)
        self.update_buttons()

    def finished_write(self, view, error, read_error):
        if view != self.view:
            return
        self.writing = False
        self.table.setEnabled(True)
        self.cancel.setEnabled(True)
        self.retry.setEnabled(True)
        self.preview = None
        self.update_buttons()
        state = self.controller.operation_state
        if read_error:
            self.status.setText("Не удалось подтвердить результат. " + explain(read_error))
            show_action_feedback(self, "Проверьте состояние Git", self.status.text())
        elif state is not None and state.kind is GitOperationKind.REBASE and state.rebase:
            owner = self.parent()
            self.accept()
            self.stopped.emit()
            if error is not None:
                owner.operation_dialog.set_status(explain(error))
        elif error:
            self.status.setText(explain(error or read_error))
            show_action_feedback(self, "Проверьте состояние Git", self.status.text())
        else:
            self.status.setText("История переписана, граф и Changes обновлены.")

    def reject(self):
        if not self.writing:
            super().reject()

    def closeEvent(self, event):
        if self.writing:
            event.ignore()
        else:
            super().closeEvent(event)
