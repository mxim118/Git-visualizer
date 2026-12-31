"""Modeless, read-only view over the application-owned safe in-memory ring."""
from git_visualizer.localization import tr, translated_static

from git_visualizer.presentation.widgets.window_style import action_row, large_dialog_layout
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHeaderView, QLabel, QPushButton,
    QTabBar, QTableView,
)
from git_visualizer.domain.models.git_journal import (
    GitCommandOutcome, GitCommandSource, JOURNAL_PAGE_SIZE,
)


_RESULT_LABELS = {
    GitCommandOutcome.NOT_STARTED: "Не запущена",
    GitCommandOutcome.TIMEOUT: "Таймаут",
    GitCommandOutcome.OUTPUT_LIMIT: "Лимит вывода",
}


_HEADERS = ("Время", "Длительность, мс", "Репозиторий", "Scoped ID",
            "Источник", "Операция", "Результат")
_ROOT = QModelIndex()
_DISPLAY = Qt.ItemDataRole.DisplayRole
_TOOLTIP = Qt.ItemDataRole.ToolTipRole


class JournalTableModel(QAbstractTableModel):
    """Virtual rows over safe, immutable entries. Unchanged rows keep their indexes."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows = ()
        self._times = {}

    def rowCount(self, parent=_ROOT):
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=_ROOT):
        return 0 if parent.isValid() else len(translated_static(_HEADERS))

    def headerData(self, section, orientation, role=_DISPLAY):
        if role == _DISPLAY and orientation == Qt.Orientation.Horizontal and 0 <= section < len(translated_static(_HEADERS)):
            return translated_static(_HEADERS)[section]
        return None

    def data(self, index, role=_DISPLAY):
        if role not in (_DISPLAY, _TOOLTIP) or not index.isValid():
            return None
        entry = self._rows[index.row()]
        column = index.column()
        if role == _TOOLTIP:
            return tr(entry.operation.display) if column == 5 else None
        if column == 0:
            # On Windows, resolving the local zone for every offscreen row
            # on each tick can take seconds. Format only painted timestamps.
            key = id(entry)
            if key not in self._times:
                self._times[key] = entry.completed_at.astimezone().strftime("%d.%m %H:%M:%S.%f")[:-3]
            return self._times[key]
        if column == 1:
            return str(entry.duration_ms)
        if column == 2:
            return entry.context.repository_name or tr('Без репозитория')
        if column == 3:
            return entry.context.scope.display if entry.context.scope is not None else "—"
        if column == 4:
            return tr('Ручной') if entry.context.source is GitCommandSource.MANUAL else tr('Фоновый')
        if column == 5:
            return tr(entry.operation.display)
        return (str(entry.exit_code) if entry.outcome is GitCommandOutcome.EXIT
                and entry.exit_code is not None else translated_static(_RESULT_LABELS).get(entry.outcome, tr('Не запущена')))

    def replace_rows(self, new, *, reset=False):
        old = self._rows
        # Find the previous head in the new reverse-chronological page.
        # During ordinary refresh only the tail is evicted and the head inserted.
        head = next((i for i, entry in enumerate(new) if old and entry is old[0]), len(new))
        retained = min(len(old), len(new) - head)
        if reset or (old and not retained) or any(old[i] is not new[head+i] for i in range(retained)):
            self.beginResetModel()
            self._rows = new
            self._times.clear()
            self.endResetModel()
            return
        if len(old) > retained:
            self.beginRemoveRows(_ROOT, retained, len(old) - 1)
            for entry in old[retained:]:
                self._times.pop(id(entry), None)
            self._rows = old[:retained]
            self.endRemoveRows()
        if head:
            self.beginInsertRows(_ROOT, 0, head - 1)
            self._rows = new[:head] + self._rows
            self.endInsertRows()
        tail = head + retained
        if tail < len(new):
            self.beginInsertRows(_ROOT, tail, len(new) - 1)
            self._rows = new
            self.endInsertRows()


class GitJournalDialog(QDialog):
    def __init__(self, journal, current_tab_key, parent=None):
        super().__init__(parent)
        self.setObjectName("git_journal_dialog")
        self.setWindowTitle(tr('Журнал Git-команд'))
        self.setModal(False)
        self.resize(1060, 560)
        self._journal = journal
        self._current_tab_key = current_tab_key
        self._last_key = None
        self._revision = -1
        self._pages = 1

        self.filters = QTabBar(self)
        self.filters.setObjectName("git_journal_filter")
        self.filters.addTab(tr('Текущий репозиторий'))
        self.filters.addTab(tr('Все за сеанс'))
        self.filters.currentChanged.connect(self._filter_changed)

        self.table = QTableView(self)
        self.table.setObjectName("git_journal_table")
        self.rows = JournalTableModel(self.table)
        self.table.setModel(self.rows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        # Interactive widths avoid measuring every record to paint one viewport.
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        metrics = self.table.fontMetrics()
        for col, sample in enumerate(("31.12 23:59:59.999", translated_static(_HEADERS)[1], tr('Репозиторий проекта'),
                                      "000:000:000", translated_static(_HEADERS)[4], "", tr('Лимит вывода'))):
            self.table.setColumnWidth(col, metrics.horizontalAdvance(sample) + 22)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.empty_label = QLabel(tr('Команд пока нет'), self)
        self.empty_label.setObjectName("git_journal_empty")
        self.more_button = QPushButton(tr('Ещё'), self)
        self.more_button.setObjectName("git_journal_more")
        self.more_button.clicked.connect(self._more)
        self.clear_button = QPushButton(tr('Очистить'), self)
        self.clear_button.setObjectName("git_journal_clear")
        self.clear_button.setToolTip(tr('Очистить журнал в памяти приложения'))
        self.clear_button.clicked.connect(self._clear)
        self.more_button.setAutoDefault(False)
        self.clear_button.setAutoDefault(False)

        row = action_row()
        row.addWidget(self.more_button)
        row.addStretch()
        row.addWidget(self.clear_button)
        layout = large_dialog_layout(self)
        layout.addWidget(self.filters)
        layout.addWidget(self.empty_label)
        layout.addWidget(self.table, 1)
        layout.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh(force=True)
        self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        # The ring is the only retained record collection while closed.
        self.rows.replace_rows((), reset=True)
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
        all_rows = self.filters.currentIndex() == 1
        key = ("all",) if all_rows else ("tab", self._current_tab_key())
        changed_filter = key != self._last_key
        if changed_filter:
            self._pages = 1
            self._last_key = key
            force = True
        snapshot = self._journal.snapshot_after(-1 if force else self._revision)
        if snapshot is None:
            return
        self._revision, rows = snapshot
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
        self.rows.replace_rows(visible, reset=changed_filter)
