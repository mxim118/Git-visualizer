"""Header-aligned actions for the *current* validated partial-diff snapshot."""
from git_visualizer.localization import tr
from bisect import bisect_left, bisect_right

from PySide6.QtCore import QEvent, QObject, QPoint, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QPushButton


class InlineHunks(QObject):
    def __init__(self, editor, panel):
        super().__init__(editor)
        self.editor, self.panel = editor, panel
        self.snapshot = None
        self.lines = []
        self.buttons = []
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.layout_buttons)
        panel.snapshot_changed.connect(self.rebuild)
        editor.document().contentsChanged.connect(self.invalidate)
        editor.updateRequest.connect(self.schedule)
        editor.viewport().installEventFilter(self)

    def invalidate(self):
        self.snapshot = None
        self.lines.clear()
        for button in self.buttons:
            button.hide()

    def rebuild(self):
        self.invalidate()
        data = self.panel.file_diff
        if data is None or not data.is_supported_for_partial:
            return
        expected = tuple(h.header for h in data.hunks)
        found, numbers = [], []
        block = self.editor.document().begin()
        while block.isValid():
            line = block.text()
            if line.startswith("@@"):
                found.append(line)
                numbers.append(block.blockNumber())
            block = block.next()
        # If display normalisation changes the header mapping, never guess: the
        # original, guarded keyboard-accessible selector stays available.
        if tuple(found) == expected:
            self.snapshot, self.lines = data, numbers
            self.schedule()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize,QEvent.Type.Show):
            self.schedule()
        return False

    def schedule(self, *_):
        if self.snapshot and not self.timer.isActive():
            self.timer.start(0)

    def layout_buttons(self):
        view = self.editor.viewport()
        valid = self.snapshot is self.panel.file_diff and bool(self.lines) and view.isVisible() and view.width() >= 230
        visibles = []
        if valid:
            first = self.editor.cursorForPosition(QPoint(2,0)).blockNumber()
            last = self.editor.cursorForPosition(QPoint(2,view.height()-1)).blockNumber()
            for index in range(bisect_left(self.lines,first),bisect_right(self.lines,last)):
                block = self.editor.document().findBlockByNumber(self.lines[index])
                y = self.editor.cursorRect(QTextCursor(block)).top()
                if 0 <= y < view.height()-8:
                    visibles.append((index,y))
        for i, (index, y) in enumerate(visibles):
            if i == len(self.buttons):
                button = QPushButton(view)
                button.setObjectName("inline_hunk_action")
                button.clicked.connect(self.apply_clicked)
                self.buttons.append(button)
            button = self.buttons[i]
            button.setProperty("hunkIndex",index)
            button.setAccessibleName(tr('{0}: фрагмент {1}', self.panel.action_text, index + 1))
            button.setText(tr('Убрать фрагмент') if self.panel.staged else tr('Добавить фрагмент'))
            button.setToolTip(self.panel.action_text)
            button.setEnabled(self.panel.combo.isEnabled() and not self.panel.is_running)
            button.adjustSize()
            button.resize(button.width(), max(18,self.editor.fontMetrics().height()+3))
            button.move(max(1,view.width()-button.width()-3),y)
            button.show()
            button.raise_()
        for button in self.buttons[len(visibles):]:
            button.hide()

    def apply_clicked(self):
        if self.snapshot is not self.panel.file_diff or not self.panel.is_supported or not self.panel.combo.isEnabled() or self.panel.is_running:
            return
        idx = self.sender().property("hunkIndex")
        if not isinstance(idx,int) or not 0 <= idx < self.panel.hunk_count:
            return
        self.panel.combo.setCurrentIndex(idx)
        # Exact same guard, controller, fingerprint and stale-read handling as
        # the accessible keyboard path. No parsing or applying Git data here.
        self.panel.action_button.click()
