"""Optional routine footer without suppressing actionable messages."""

from PySide6.QtWidgets import QStatusBar


class WorkspaceStatusBar(QStatusBar):
    """Keep normal Qt status messages, but only allocate space when needed.

    A caller whose message is the sole actionable warning/progress channel
    explicitly marks it important. Normal messages continue to be recorded by Qt
    while hidden, so enabling the preference immediately restores the latest one.
    """
    def __init__(self, parent, *, show_routine=False):
        super().__init__(parent)
        self.setObjectName("workspace_status_bar")
        self.setSizeGripEnabled(False)
        self._show_routine = bool(show_routine)
        self._workspace_visible = False
        self._important = False
        self.messageChanged.connect(self._sync_visibility)
        self.hide()

    def set_workspace_visible(self, visible):
        self._workspace_visible = bool(visible)
        self._sync_visibility()

    def set_routine_visible(self, visible):
        self._show_routine = bool(visible)
        self._sync_visibility()

    def showMessage(self, message, timeout=0):  # noqa: N802 (Qt API)
        self._important = False
        super().showMessage(message, timeout)
        self._sync_visibility()

    def show_important_message(self, message, timeout=0):
        self._important = True
        super().showMessage(message, timeout)
        self._sync_visibility()

    def _sync_visibility(self, *_):
        self.setVisible(self._workspace_visible and bool(self.currentMessage())
                        and (self._show_routine or self._important))
