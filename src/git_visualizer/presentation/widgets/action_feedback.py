"""Owner-bound, nonmodal feedback for a rejected user action."""
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QVBoxLayout


class ActionFeedback(QFrame):
    """One dismissible overlay per interaction surface, never a nested event loop."""

    def __init__(self, owner):
        super().__init__(owner)
        self.setObjectName("action_feedback")
        self.setAccessibleName(tr('Уведомление о действии'))
        toned_style(self,
            "QFrame#action_feedback {background:#fff4dd;color:#382900;"
            "border:none;border-radius:7px;}"
            "QFrame#action_feedback QLabel {color:#382900;}"
            "QToolButton#dismiss_action_feedback {background:transparent;color:#382900;"
            "border:none;padding:4px;}"
            "QToolButton#dismiss_action_feedback:enabled:hover,"
            "QToolButton#dismiss_action_feedback:enabled:focus {background:#e2e8f0;}"
        )
        self.heading = QLabel(self)
        self.heading.setTextFormat(Qt.TextFormat.PlainText)
        self.heading.setProperty("typographyRole", "heading")
        self.heading.setStyleSheet("font-weight:600")
        self.body = QLabel(self)
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        dismiss = QToolButton(self)
        dismiss.setObjectName("dismiss_action_feedback")
        dismiss.setText("×")
        dismiss.setAccessibleName(tr('Закрыть уведомление'))
        dismiss.setToolTip(tr('Закрыть уведомление'))
        self._dismiss_button = dismiss
        self._on_dismiss = None
        dismiss.clicked.connect(self.dismiss)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.heading)
        text.addWidget(self.body)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 7, 8, 7)
        layout.addLayout(text, 1)
        layout.addWidget(dismiss, 0, Qt.AlignmentFlag.AlignTop)
        self.hide()
        owner.installEventFilter(self)

    def dismiss(self):
        callback, self._on_dismiss = self._on_dismiss, None
        self.hide()
        if callback is not None:
            callback()

    def clear_waiting(self):
        if self._on_dismiss is not None:
            self._on_dismiss = None
            self.hide()

    def display(self, title, message, *, on_dismiss=None):
        old = self._on_dismiss
        if old is not None and on_dismiss is None:
            self._on_dismiss = None
            old()
        self._on_dismiss = on_dismiss
        label = tr('Отменить запрос') if on_dismiss is not None else tr('Закрыть уведомление')
        self._dismiss_button.setAccessibleName(label)
        self._dismiss_button.setToolTip(label)
        self.heading.setText(title)
        self.body.setText(message)
        self.setAccessibleDescription(message)
        self._place()
        self.show()
        self.raise_()

    def _place(self):
        owner = self.parentWidget()
        margin = min(12, owner.width() // 8)
        width = max(1, min(560, owner.width() - 2 * margin))
        height = max(self.layout().minimumSize().height(), self.layout().heightForWidth(width))
        self.setGeometry((owner.width() - width) // 2, margin, width, height)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and watched is self.parentWidget() and self.isVisible():
            self._place()
        return False


def show_action_feedback(owner, title, message, *, on_dismiss=None):
    """Reuse one notice. Hidden/background dialogs must never raise their window."""
    if not owner.isVisible():
        return
    notice = owner.findChild(ActionFeedback, "action_feedback", Qt.FindChildOption.FindDirectChildrenOnly)
    if notice is None:
        notice = ActionFeedback(owner)
    notice.display(title, message, on_dismiss=on_dismiss)
