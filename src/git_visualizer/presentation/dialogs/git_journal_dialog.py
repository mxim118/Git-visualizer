"""Modeless, read-only view over the application-owned safe in-memory ring."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTabBar, QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from git_visualizer.domain.models.git_journal import (
    GitCommandOutcome, GitCommandSource, JOURNAL_PAGE_SIZE,
)


_RESULT_LABELS = {
    GitCommandOutcome.NOT_STARTED: "Не запущена",
    GitCommandOutcome.TIMEOUT: "Таймаут",
    GitCommandOutcome.OUTPUT_LIMIT: "Лимит вывода",
}


class GitJournalDialog(QDialog):
    def __init__(self, journal, current_tab_key, parent=None):
        super().__init__(parent)
        self.setObjectName("git_journal_dialog")
        self.setWindowTitle("Журнал Git-команд")
        self.setModal(False)
        self.resize(1060, 560)
        self._journal = journal
        self._current_tab_key = current_tab_key
        self._last_key = None
        self._revision = -1
        self._pages = 1

        self.filters = QTabBar(self)
        self.filters.setObjectName("git_journal_filter")
        self.filters.addTab("Текущий репозиторий")
        self.filters.addTab("Все за сеанс")
        self.filters.currentChanged.connect(self._filter_changed)

        self.table = QTableWidget(0, 7, self)
        self.table.setObjectName("git_journal_table")
        self.table.setHorizontalHeaderLabels([
            "Время", "Длительность, мс", "Репозиторий", "Scoped ID",
            "Источник", "Операция", "Результат",
        ])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.empty_label = QLabel("Команд пока нет", self)
        self.empty_label.setObjectName("git_journal_empty")
        self.more_button = QPushButton("Ещё", self)
        self.more_button.setObjectName("git_journal_more")
        self.more_button.clicked.connect(self._more)
        self.clear_button = QPushButton("Очистить", self)
        self.clear_button.setObjectName("git_journal_clear")
        self.clear_button.setToolTip("Очистить журнал в памяти приложения")
        self.clear_button.clicked.connect(self._clear)
        self.close_button = QPushButton("Закрыть", self)
        self.close_button.clicked.connect(self.reject)

        row = QHBoxLayout()
        row.addWidget(self.more_button)
        row.addStretch()
        row.addWidget(self.clear_button)
        row.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.filters)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.table, 1)
        layout.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)
        self.refresh(force=True)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh(force=True)
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        # The ring is the only retained record collection while closed.
        self.table.setRowCount(0)
        self._revision = -1
        super().hideEvent(event)

    def _filter_changed(self, _index):
        self._pages = 1
        self.refresh(force=True)

    def _more(self):
        self._pages += 1
        self.refresh(force=True)

    def _clear(self):
        self._journal.clear()
        self._pages = 1
        self.refresh(force=True)

    def refresh(self, *, force=False):
        revision, rows = self._journal.snapshot()
        all_rows = self.filters.currentIndex() == 1
        key = ("all",) if all_rows else ("tab", self._current_tab_key())
        if key != self._last_key:
            self._pages = 1
            self._last_key = key
            force = True
        if not force and revision == self._revision:
            return
        self._revision = revision
        self.clear_button.setEnabled(bool(rows))
        if not all_rows:
            tab_key = key[1]
            rows = tuple(entry for entry in rows if tab_key is not None
                         and entry.context.scope is not None
                         and entry.context.repository_name is not None
                         and entry.context.scope.tab_key == tab_key)
        visible = rows[:self._pages * JOURNAL_PAGE_SIZE]
        self.empty_label.setVisible(not visible)
        self.table.setVisible(bool(visible))
        self.more_button.setVisible(len(visible) < len(rows))
        self.table.setRowCount(len(visible))
        for index, entry in enumerate(visible):
            result = (str(entry.exit_code) if entry.outcome is GitCommandOutcome.EXIT
                      and entry.exit_code is not None
                      else _RESULT_LABELS.get(entry.outcome, "Не запущена"))
            values = (
                entry.completed_at.astimezone().strftime("%d.%m %H:%M:%S.%f")[:-3],
                str(entry.duration_ms),
                entry.context.repository_name or "Без репозитория",
                entry.context.scope.display if entry.context.scope is not None else "—",
                "Ручной" if entry.context.source is GitCommandSource.MANUAL else "Фоновый",
                entry.operation.display,
                result,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 5:
                    item.setToolTip(value)
                self.table.setItem(index, column, item)
