"""Virtualized paired rows; Presentation renders the worker result only."""
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style
import html
from git_visualizer.presentation.theme import colors

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor, QFontDatabase, QFontMetrics
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QHBoxLayout, QLabel, QSizePolicy, QTableView, QVBoxLayout, QWidget,
)

from git_visualizer.domain.enums import DiffLineType

REASONS = {
    "truncated": "Diff усечён.",
    "binary": "Бинарный файл.",
    "no_hunks": "Нет текстовых фрагментов (например, чистое переименование, копия или смена режима).",
    "combined": "Объединённый diff нескольких родителей.",
    "ambiguous": "Вывод содержит несколько файлов или не подтверждает один выбранный файл.",
    "pair": "Git не подтвердил выбранную пару переименования или копирования.",
    "malformed": "Некорректный формат или счётчики строк diff.",
    "row_limit": "Более 20 000 отображаемых строк.",
}


def _display(cell):
    sign = {DiffLineType.CONTEXT: " ", DiffLineType.ADDITION: "+", DiffLineType.DELETION: "-"}[cell.kind]
    content = cell.text.expandtabs(4).replace("\r", "␍").replace("\u2028", "␤").replace("\u2029", "␤")
    return sign + content + (tr('  ⟨нет LF⟩') if cell.no_final_lf else "")


class _SideModel(QAbstractTableModel):
    def __init__(self, left, parent=None):
        super().__init__(parent)
        self.left = left
        self.rows = ()

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 2

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        cell = row.left if self.left else row.right
        if row.hunk is not None:
            if role == Qt.ItemDataRole.DisplayRole:
                return row.hunk if index.column() == 1 else ""
            if role == Qt.ItemDataRole.BackgroundRole:
                return QColor(colors()["hunk"])
            if role == Qt.ItemDataRole.ForegroundRole:
                return QColor(colors()["hunk_text"])
        elif cell is not None:
            if role == Qt.ItemDataRole.DisplayRole:
                return cell.number if index.column() == 0 else _display(cell)
            if role == Qt.ItemDataRole.TextAlignmentRole and index.column() == 0:
                return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            if role == Qt.ItemDataRole.BackgroundRole:
                if cell.kind is DiffLineType.ADDITION:
                    return QColor(colors()["add"])
                if cell.kind is DiffLineType.DELETION:
                    return QColor(colors()["delete"])
            if role == Qt.ItemDataRole.ForegroundRole:
                if cell.kind is DiffLineType.ADDITION:
                    return QColor(colors()["add_text"])
                if cell.kind is DiffLineType.DELETION:
                    return QColor(colors()["delete_text"])
        elif role == Qt.ItemDataRole.BackgroundRole:
            return QColor(colors()["raised"])
        return None


class SideBySideView(QWidget):
    """Two independent horizontal viewports with the same vertical row index."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("side_by_side_view")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.tables = []
        self.labels = []
        self.models = []
        for left in (True, False):
            label = QLabel()
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            # Same header height for both sides, even with very long path names.
            toned_style(label, "font-weight: 600; color: #334155")
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            table = QTableView()
            table.setObjectName("side_by_side_left" if left else "side_by_side_right")
            table.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            table.setWordWrap(False)
            table.setTextElideMode(Qt.TextElideMode.ElideNone)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
            table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff if left
                                             else Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            table.verticalHeader().hide()
            table.horizontalHeader().hide()
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
            table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
            table.verticalHeader().setDefaultSectionSize(QFontMetrics(table.font()).height() + 6)
            table.setShowGrid(False)
            model = _SideModel(left, table)
            table.setModel(model)
            column = QVBoxLayout()
            column.addWidget(label)
            column.addWidget(table, 1)
            layout.addLayout(column, 1)
            self.tables.append(table)
            self.labels.append(label)
            self.models.append(model)
        self.left, self.right = self.tables
        self.left.verticalScrollBar().valueChanged.connect(self.right.verticalScrollBar().setValue)
        self.right.verticalScrollBar().valueChanged.connect(self.left.verticalScrollBar().setValue)

    def show_model(self, pair):
        for i, (table, model, label) in enumerate(zip(self.tables, self.models, self.labels)):
            is_left = i == 0
            name = pair.old_path if is_left else pair.new_path
            oid = pair.base_oid if is_left else pair.target_oid
            heading = (tr('База') if is_left else tr('Результат')) + ": " + (name or tr('(пусто)'))
            heading = heading.replace("\r", r"\r").replace("\n", r"\n").replace("\t", r"\t")
            heading += "\n" + (oid or tr('(пустое дерево)'))
            label.setText(heading)
            label.setToolTip('<pre>' + html.escape(heading) + '</pre>')
            model.set_rows(pair.rows)
            metrics = QFontMetrics(table.font())
            max_number = max((cell.number for row in pair.rows
                              if (cell := row.left if is_left else row.right) is not None), default=0)
            max_width = max((metrics.horizontalAdvance(str(model.data(model.index(j, 1)) or ""))
                             for j in range(len(pair.rows))), default=0)
            table.setColumnWidth(0, max(45, metrics.horizontalAdvance(str(max_number)) + 14))
            table.setColumnWidth(1, max(300, max_width + 16))
            table.verticalScrollBar().setValue(0)
            table.horizontalScrollBar().setValue(0)

    def clear(self):
        for model in self.models:
            model.set_rows(())
