"""Choose known good/bad from the already loaded graph; no Git in widgets."""
from git_visualizer.localization import tr
from PySide6.QtCore import Qt, Signal
from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox

from PySide6.QtWidgets import QComboBox, QDialog, QLabel, QMessageBox, QPushButton

from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.presentation.controllers.manual_action import dispatch_dialog_action
from git_visualizer.presentation.widgets.action_feedback import show_action_feedback
from git_visualizer.presentation.widgets.window_style import action_row, large_dialog_layout
from .reset_dialog import message


def explain_bisect(error):
    if isinstance(error, GitLocalReadUnavailable):
        value = str(error).lower()
        if "ignored" in value or "obstruct" in value:
            return tr('Затрагиваемый путь пересекается с локальным файлом или каталогом. Сохраните данные самостоятельно.')
        if "common good" in value or "ancestor" in value or "merge base" in value:
            return tr('Выберите известный good — общий предок всех возможных кандидатов, и другой известный bad.')
        if "clean" in value:
            return tr('Индекс и рабочее дерево должны быть чистыми. Приложение не скрывает и не сбрасывает изменения.')
        if "limit" in value or "exceed" in value or "oversized" in value:
            return tr('Превышён предел безопасной проверки графа, объектов или файлов. Git не запускается без доказанной области переходов.')
        if "hook" in value or "configuration" in value or "attribute" in value:
            return tr('Не удалось доказать безопасность hooks, настроек или атрибутов Git. Автоматический запуск запрещён.')
        return tr('Не удалось доказать актуальный контекст или безопасность Bisect. Перечитайте состояние; автоматического повтора не будет.')
    return message(error)


class BisectDialog(QDialog):
    stopped = Signal()

    def __init__(self, controller, view, bad_oid, commits, parent):
        super().__init__(parent)
        self.controller, self.view = controller, view
        self.preview = None
        self.writing = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr('Поиск проблемного коммита (Bisect)'))
        self.resize(800, 420)
        layout = large_dialog_layout(self)
        self.good = QuietComboBox(self)
        self.bad = QuietComboBox(self)
        for label, combo in ((tr('Известный good (работает)'), self.good),
                             (tr('Известный bad (не работает)'), self.bad)):
            layout.addWidget(QLabel(label, self))
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(32)
            combo.addItem(tr('Выберите коммит из графа'), None)
            for commit in commits:
                text = f"{commit.hash} · {commit.subject[:80]}"
                combo.addItem(text, commit.hash)
            layout.addWidget(combo)
        self.bad.setCurrentIndex(max(0, self.bad.findData(bad_oid)))
        warning = QLabel(tr('Git будет переключать рабочее дерево на коммиты. Перед ответом о каждом коммите проверьте его самостоятельно. Приложение не запускает программы. Возврат возможен только к неизменившейся исходной ветке.'), self)
        warning.setWordWrap(True)
        layout.addWidget(warning)
        self.details = QLabel("", self)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        self.status = QLabel(tr('Выберите известный good и bad, затем проверьте диапазон.'), self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch(1)
        actions = action_row()
        self.retry = QPushButton(tr('Проверить диапазон'), self)
        self.apply = QPushButton(tr('Начать Bisect'), self)
        self.cancel = QPushButton(tr('Отмена'), self)
        for button in (self.retry, self.apply, self.cancel):
            button.setAutoDefault(False)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.apply.setEnabled(False)
        self.good.currentIndexChanged.connect(self.changed)
        self.bad.currentIndexChanged.connect(self.changed)
        self.retry.clicked.connect(self.load)
        self.apply.clicked.connect(self.submit)
        self.cancel.clicked.connect(self.reject)
        self.controller.branch_review_ready.connect(self.ready)
        self.controller.branch_review_finished.connect(self.finished_write)
        self.finished.connect(lambda _r: controller.close_branch_review(view))
        self.changed()
        self.good.setFocus()

    def bounds(self):
        return self.good.currentData(), self.bad.currentData()

    def changed(self, *_):
        self.preview = None
        self.apply.setEnabled(False)
        good, bad = self.bounds()
        self.controller.set_bisect_bounds(self.view, good, bad)
        self.retry.setEnabled(bool(good and bad and good != bad and not self.writing))
        self.details.setText(f"Good: {good or tr('не выбран')}\nBad: {bad or tr('не выбран')}")
        self.status.setText(tr('Проверьте выбранный диапазон перед запуском.'))

    def load(self):
        if not self.retry.isEnabled():
            return
        self.preview = None
        self.apply.setEnabled(False)
        self.status.setText(tr('Проверка графа, рабочего дерева и безопасности путей…'))
        self.controller.read_branch_review(self.view)

    def ready(self, view, data, error):
        if view != self.view or self.writing:
            return
        if data is None or error:
            self.preview = None
            self.status.setText(explain_bisect(error))
            self.apply.setEnabled(False)
            return
        if (data.good, data.bad) != self.bounds():
            return
        self.preview = data
        self.details.setText(tr('Good: {0}\nBad: {1}\nИсходная ветка: {2}\nИсходный OID: {3}\nВозможных коммитов: {4}', data.good, data.bad, data.branch, data.original_head, data.count))
        self.status.setText(tr('Диапазон проверен. Изменения ещё не выполнялись.'))
        self.apply.setEnabled(True)

    def submit(self):
        if self.preview is not None:
            dispatch_dialog_action(self.controller, self, self._submit_now,
                lambda: (self.view, self.bounds(), self.preview), require_tree=True)

    def _submit_now(self):
        preview = self.preview
        if preview is None or self.writing or (preview.good, preview.bad) != self.bounds():
            return
        if QMessageBox.question(self, tr('Подтвердите начало Bisect'),
                tr('Good: {0}\nBad: {1}\nGit будет переключать рабочее дерево. Исходная ветка: {2}\nИсходный OID: {3}\nНачать ручной поиск?', preview.good, preview.bad, preview.branch, preview.original_head),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not self.controller.perform_bisect_start(self.view, preview):
            show_action_feedback(self, tr('Bisect не начат'), tr('Контекст изменился. Проверьте диапазон заново.'))
            self.changed()
            return
        self.writing = True
        for widget in (self.good, self.bad, self.retry, self.apply, self.cancel):
            widget.setEnabled(False)
        self.status.setText(tr('Выполняется Git; дождитесь проверки действительного состояния.'))

    def finished_write(self, view, error, read_error):
        if view != self.view:
            return
        self.writing = False
        if read_error:
            self.status.setText(tr('Не удалось подтвердить результат. ') + explain_bisect(read_error))
            show_action_feedback(self, tr('Проверьте состояние Git'), self.status.text())
        elif self.controller.operation_state is not None:
            owner = self.parent()
            self.accept()
            self.stopped.emit()
            if error is not None:
                owner.operation_dialog.set_status(explain_bisect(error), error=True)
            return
        elif error:
            self.status.setText(explain_bisect(error))
            show_action_feedback(self, tr('Проверьте состояние Git'), self.status.text())
        else:
            self.status.setText(tr('Состояние Git изменилось; обновите репозиторий.'))
        self.preview = None
        for w in (self.good, self.bad, self.cancel, self.retry):
            w.setEnabled(True)

    def reject(self):
        if not self.writing:
            super().reject()

    def closeEvent(self, event):
        if self.writing:
            event.ignore()
        else:
            super().closeEvent(event)
