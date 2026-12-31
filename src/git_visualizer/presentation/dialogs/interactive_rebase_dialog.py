"""Review an explicit grouped replay plan; all Git work stays in the controller."""
from git_visualizer.localization import tr, translated_static
from git_visualizer.presentation.typography import mono_font
from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QDialog, QLabel, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView,
)

from git_visualizer.domain.models.interactive_rebase import (
    InteractiveRebasePlan, ReplayAction, ReplayStep, ReplayGroupMessage,
    replay_groups, native_fixup_message_safe,
)
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.action_feedback import show_action_feedback
from git_visualizer.presentation.widgets.window_style import style_dialog_button, large_dialog_layout, ResponsiveActions
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from .reset_dialog import message
from .replay_group_message_dialog import GroupMessageDialog, TAIL_WARNING

_LABELS = {ReplayAction.PICK: "Оставить", ReplayAction.DROP: "Исключить",
           ReplayAction.SQUASH: "Squash · объединить, выбрать текст",
           ReplayAction.FIXUP: "Fixup · объединить, отбросить сообщение"}


def explain(error):
    if isinstance(error, GitLocalReadUnavailable):
        value = str(error)
        if "ignored" in value or "obstruct" in value:
            return tr('Путь пересекается с локальным файлом или каталогом. Освободите затрагиваемый путь вручную.')
        if "hook" in value or "configuration" in value or "attribute" in value or "signing" in value:
            return tr('Не удалось доказать безопасность настроек Git, hooks или атрибутов. Изменения не запускаются автоматически.')
        if "Fixup" in value and "conflict" in value:
            return tr(TAIL_WARNING)
        if "message" in value:
            return tr('Нельзя гарантировать точное исходное сообщение коммита. Измените план; для объединения используйте явный Squash.')
        if "linear" in value or "ancestor" in value or "range" in value:
            return tr('Нужен непрерывный линейный диапазон текущей ветки из 1–100 коммитов.')
        if "clean" in value or "worktree changes" in value:
            return tr('Для интерактивного Rebase нужны чистые индекс и рабочее дерево.')
        if "changed" in value or "current" in value:
            return tr('Контекст изменился. Обновите предпросмотр и подтвердите новый план.')
        if "outcome" in value or "session" in value or "receipt" in value:
            return tr('Состояние операции не удалось доказать. Проверьте текущее состояние Git; автоматического повтора не будет.')
        return tr('Не удалось безопасно проверить историю или затрагиваемые пути. Операция не запускается без подтверждённых данных.')
    return message(error)


class InteractiveRebaseDialog(QDialog):
    stopped = Signal()

    def __init__(self, controller, view, parent):
        super().__init__(parent)
        self.controller, self.view = controller, view
        self.preview = None
        self.steps = []
        self.confirmed = {}
        self.writing = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('Интерактивный Rebase'))
        self.resize(930, 565)
        self.apply, self.retry, self.cancel = QPushButton(tr('Переписать')), QPushButton(tr('Обновить')), QPushButton(tr('Отмена'))
        style_dialog_button(self.apply, role="danger")
        footer = ResponsiveActions((self.apply, self.retry, self.cancel))
        self.cancel.setDefault(True)
        layout = large_dialog_layout(self, scrollable=True, footer=footer)
        self.details = QLabel(tr('Загрузка диапазона…'))
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.details)
        self.table = QTableWidget(0, 5)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setObjectName("interactive_rebase_plan")
        self.table.setHorizontalHeaderLabels((tr('Исходный №'), tr('Группа'), tr('Действие'), "OID", tr('Сообщение')))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 95)
        self.table.setColumnWidth(1, 60)
        self.table.setColumnWidth(2, 205)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)
        self.up, self.down = QPushButton(tr('Выше')), QPushButton(tr('Ниже'))
        self.toggle = QPushButton(tr('Оставить / исключить'))
        self.squash = QPushButton("Squash")
        self.fixup = QPushButton("Fixup")
        self.reset = QPushButton(tr('Сбросить план'))
        layout.addWidget(ResponsiveActions((self.up, self.down, self.toggle, self.squash, self.fixup, self.reset)))
        self.group_details = QLabel()
        self.group_details.setTextFormat(Qt.TextFormat.PlainText)
        self.group_details.setWordWrap(True)
        layout.addWidget(self.group_details)
        self.edit_message = QPushButton(tr('Сообщение группы…'))
        self.edit_message.setAutoDefault(False)
        layout.addWidget(self.edit_message)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.up.clicked.connect(lambda: self.move_plan_row(-1))
        self.down.clicked.connect(lambda: self.move_plan_row(1))
        self.toggle.clicked.connect(self.flip)
        self.squash.clicked.connect(lambda: self.set_action(ReplayAction.SQUASH))
        self.fixup.clicked.connect(lambda: self.set_action(ReplayAction.FIXUP))
        self.reset.clicked.connect(self.reset_plan)
        self.edit_message.clicked.connect(self.open_group_message)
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
        self.confirmed.clear()
        self.table.setRowCount(0)
        self.details.setText(tr('Проверка локальной истории…'))
        self.status.clear()
        self.update_buttons()
        if not self.controller.read_branch_review(self.view):
            self.status.setText(tr('Предпросмотр недоступен. Повторите после загрузки.'))

    def ready(self, view, value, error):
        if view != self.view or self.writing:
            return
        if error is not None:
            self.details.setText(tr('Диапазон недоступен'))
            self.status.setText(explain(error))
            self.update_buttons()
            return
        if value is None:
            return
        self.preview = value
        self.steps = [ReplayStep(oid=row.oid, action=ReplayAction.PICK) for row in value.rows]
        self.confirmed.clear()
        self.details.setText(tr('Ветка: {0}\nБаза (не включена): {1}\nHEAD: {2}', value.branch.removeprefix('refs/heads/'), value.base, value.head))
        self.render(0)

    def groups(self):
        try:
            return replay_groups(tuple(self.steps))
        except ValueError:
            return ()

    def plan(self):
        if self.preview is None:
            return None
        messages = tuple(ReplayGroupMessage(steps=group.steps, text=self.confirmed[group.steps])
                         for group in self.groups() if group.steps in self.confirmed)
        value = InteractiveRebasePlan(preview=self.preview, steps=tuple(self.steps), messages=messages)
        try:
            value.validate()
        except (ValueError, UnicodeError):
            return None
        return value

    def render(self, selected):
        if self.preview is None:
            return
        groups = self.groups()
        valid = {g.steps for g in groups if g.has_squash}
        # Different membership or action requires fresh confirmation.
        self.confirmed = {key: value for key, value in self.confirmed.items() if key in valid}
        by_oid = {step.oid: (i+1, group) for i, group in enumerate(groups) for step in group.steps}
        source = {r.oid: (i+1, r) for i, r in enumerate(self.preview.rows)}
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.steps))
            for i, entry in enumerate(self.steps):
                number, row = source[entry.oid]
                action = translated_static(_LABELS)[entry.action]
                number_group, group = by_oid.get(entry.oid, ("—", None))
                if entry.action is ReplayAction.PICK and group is not None:
                    if (group.combined and not group.has_squash and not row.fixup_safe
                            or not group.combined and not row.message_safe):
                        action += tr(' (нельзя)')
                for j, text in enumerate((str(number), str(number_group), action, entry.oid, row.subject)):
                    item = QTableWidgetItem(text)
                    if j == 3:
                        item.setFont(mono_font(item.font()))
                    item.setToolTip(text)
                    self.table.setItem(i, j, item)
            if self.steps:
                self.table.selectRow(selected)
        self.update_buttons()

    def move_plan_row(self, offset):
        index = self.table.currentRow()
        target = index + offset
        if self.writing or index < 0 or not 0 <= target < len(self.steps):
            return
        self.steps[index], self.steps[target] = self.steps[target], self.steps[index]
        self.render(target)

    def set_action(self, action):
        index = self.table.currentRow()
        if self.writing or not 0 <= index < len(self.steps):
            return
        self.steps[index] = ReplayStep(oid=self.steps[index].oid, action=action)
        self.render(index)

    def flip(self):
        index = self.table.currentRow()
        if self.writing or not 0 <= index < len(self.steps):
            return
        row = self.steps[index]
        self.set_action(ReplayAction.DROP if row.action is ReplayAction.PICK else ReplayAction.PICK)

    def reset_plan(self):
        if self.preview is None or self.writing:
            return
        if self.confirmed and QMessageBox.question(self, tr('Сбросить план'),
                tr('Вернуть порядок, действия и сбросить подтверждённые сообщения?'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.confirmed.clear()
        self.steps = [ReplayStep(oid=row.oid, action=ReplayAction.PICK) for row in self.preview.rows]
        self.render(0)

    def selected_group(self):
        row = self.table.currentRow()
        if not 0 <= row < len(self.steps):
            return None
        return next((g for g in self.groups() if self.steps[row] in g.steps), None)

    def open_group_message(self):
        group = self.selected_group()
        if not group or not group.combined or not self.preview or self.writing:
            return
        source = {row.oid: row for row in self.preview.rows}
        dialog = GroupMessageDialog(group, source, self.confirmed.get(group.steps), self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.confirmed_text is not None:
            if group in self.groups():
                self.confirmed[group.steps] = dialog.confirmed_text
        dialog.deleteLater()
        self.update_buttons()

    def update_buttons(self):
        selected = self.table.currentRow()
        live = self.preview is not None and not self.writing
        self.up.setEnabled(live and selected > 0)
        self.down.setEnabled(live and 0 <= selected < len(self.steps)-1)
        for button in (self.toggle, self.squash, self.fixup):
            button.setEnabled(live and selected >= 0)
        self.reset.setEnabled(live)
        group = self.selected_group() if live else None
        self.edit_message.setEnabled(bool(group and group.combined))
        self.group_details.clear()
        plan = self.plan() if live else None
        self.apply.setEnabled(plan is not None)
        if not live:
            return
        rows = {r.oid: r for r in self.preview.rows}
        groups = self.groups()
        if group:
            ids = " → ".join(step.oid[:10] for step in group.steps)
            detail = tr('Выбранная группа: {0}. ', ids)
            if group.has_squash:
                detail += (tr('Итоговый текст подтверждён.') if group.steps in self.confirmed else tr('Нужно подтвердить итоговый текст.'))
            elif group.combined:
                detail += tr('Fixup сохранит изменения всех членов и исходное сообщение первого.')
            else:
                detail += tr('Оставить отдельным коммитом.')
            self.group_details.setText(detail)
            self.group_details.setToolTip("\n".join(step.oid for step in group.steps))
        if not groups:
            self.status.setText(tr('Первая сохраняемая строка должна быть «Оставить»; нельзя исключить все коммиты.'))
        elif any(g.combined and not g.has_squash and not rows[g.anchor].fixup_safe for g in groups):
            self.status.setText(tr('Git этой версии не гарантирует точность исходного сообщения Fixup. Выберите явный Squash и вставьте точный исходный текст либо измените план. Репозиторий не изменён.'))
        elif any(not g.combined and not rows[g.anchor].message_safe for g in groups):
            self.status.setText(tr('Git не гарантирует точность исходного сообщения отдельного коммита. Измените план или исключите его.'))
        elif any(g.has_squash and g.steps not in self.confirmed for g in groups):
            self.status.setText(tr('Подтвердите итоговое сообщение каждой группы со Squash.'))
        elif any(g.has_squash and rows[g.anchor].source_message is None for g in groups):
            self.status.setText(tr('Нельзя безопасно продолжить первый коммит этой группы при конфликте. Измените план.'))
        else:
            kept = sum(len(g.steps) for g in groups)
            self.status.setText(tr('Итоговых коммитов: {0}; объединяется: {1}; исключается: {2}. Изменения ещё не выполнены.', len(groups), kept - len(groups), len(self.steps) - kept))

    def submit(self):
        if self.plan() is not None:
            dispatch_dialog_action(self.controller, self, self._submit_now,
                lambda: (self.view, self.preview, tuple(self.steps), tuple(self.confirmed.items())), require_tree=True)

    def _submit_now(self):
        plan = self.plan()
        if plan is None or self.writing:
            return
        groups = plan.groups()
        kept = sum(len(g.steps) for g in groups)
        texts = {m.steps: m.raw() for m in plan.messages}
        risky = any(g.has_squash and g.steps[-1].action is ReplayAction.FIXUP
                    and not native_fixup_message_safe(texts[g.steps]) for g in groups)
        question = (tr('Переписать {0}?\nПолучится {1} коммитов; объединяется {2}, исключается {3}. OID изменённых коммитов могут измениться; прежние подписи могут не сохраниться. Это может затронуть ссылки коллег. Приложение не отправляет историю в remote.', plan.preview.branch.removeprefix('refs/heads/'), len(groups), kept - len(groups), len(plan.steps) - kept))
        if risky:
            question += "\n" + tr(TAIL_WARNING)
        if QMessageBox.question(self, tr('Подтвердите изменение истории'), question,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if plan.preview.published and QMessageBox.warning(
                self, tr('Есть remote-tracking ссылки'),
                tr('Часть исходных коммитов достижима из remote-tracking веток. Вы подтверждаете переписывание локальной истории?'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not self.controller.perform_interactive_rebase(self.view, plan):
            show_action_feedback(self, tr('Rebase не начат'), tr('Контекст изменился. Перечитайте диапазон.'))
            self.load()
            return
        self.writing = True
        self.status.setText(tr('Git выполняется. Дождитесь проверки результата.'))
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
        self.confirmed.clear()
        self.update_buttons()
        state = self.controller.operation_state
        if read_error:
            self.status.setText(tr('Не удалось подтвердить результат. ') + explain(read_error))
            show_action_feedback(self, tr('Проверьте состояние Git'), self.status.text())
        elif state is not None and state.kind is GitOperationKind.REBASE and state.rebase:
            owner = self.parent()
            self.accept()
            self.stopped.emit()
            if error is not None:
                owner.operation_dialog.set_status(explain(error))
        elif error:
            self.status.setText(explain(error or read_error))
            show_action_feedback(self, tr('Проверьте состояние Git'), self.status.text())
        else:
            self.status.setText(tr('История переписана, граф и Changes обновлены.'))

    def reject(self):
        if not self.writing:
            super().reject()

    def closeEvent(self, event):
        if self.writing:
            event.ignore()
        else:
            super().closeEvent(event)
