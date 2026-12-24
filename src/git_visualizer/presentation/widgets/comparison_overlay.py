"""Overlay списка файлов сравнения двух коммитов (FR-DIFF-09).

Окно показывает направление A → B, сводку и список изменённых файлов. Git здесь
не запускается: данные приходят из ``DiffService.compare_commits``. Выбор файла
сообщается сигналом ``file_diff_requested``; diff открывается существующим
``DiffOverlay`` отдельным входом ``show_comparison_diff``. Состояния окна —
загрузка, успех, пустой результат и ошибка.
"""

from __future__ import annotations

import html

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models import Commit, CommitComparison, ComparedFile
from git_visualizer.domain.models.branch import BranchTip
from git_visualizer.domain.models.snapshot import validate_historical_change_paths
from git_visualizer.presentation.comparison_texts import (
    change_label,
    comparison_binary_text,
    comparison_commit_text,
    comparison_counts_text,
    comparison_overlay_title,
    display_path,
    format_comparison_summary,
)

_INFO_COLOR = "#64748b"
_ERROR_COLOR = "#b91c1c"
_CARD_WIDTH = 980
_CARD_MIN_WIDTH = 560
_CARD_MIN_HEIGHT = 440

_COLUMNS = ("Файл", "Статус", "+", "−", "Бинарный")
_FILE_COLUMN = 0
_BINARY_COLUMN = 4


class ComparisonOverlay(QWidget):
    """Окно сравнения A/B: заголовок с коммитами, сводка и список файлов."""

    close_requested = Signal()
    repeat_branch_requested = Signal(object)
    file_diff_requested = Signal(object)  # ComparedFile

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("comparison_overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "#comparison_overlay { background: rgba(15, 23, 42, 110); }"
        )
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._base: Commit | BranchTip | None = None
        self._target: Commit | BranchTip | None = None
        self._branch_refs = None
        self._comparison: CommitComparison | None = None
        self._loading = False

        self.card = QFrame(self)
        self.card.setObjectName("comparison_overlay_card")
        self.card.setStyleSheet(
            "#comparison_overlay_card {"
            "  background: #ffffff;"
            "  border: 1px solid #94a3b8;"
            "  border-radius: 8px;"
            "}"
        )
        self.card.setFixedWidth(_CARD_WIDTH)
        self.card.setMinimumHeight(_CARD_MIN_HEIGHT)

        self.title_label = QLabel(comparison_overlay_title(), self.card)
        self.title_label.setObjectName("comparison_overlay_title")
        self.title_label.setStyleSheet("font-weight: 600; font-size: 14px;")

        self.close_button = QPushButton("Закрыть сравнение", self.card)
        self.close_button.setToolTip("Вернуться в рабочую область, не закрывая репозиторий")
        self.close_button.setObjectName("comparison_overlay_close")
        self.close_button.clicked.connect(self._close)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.close_button)

        self.base_label = QLabel(self.card)
        self.base_label.setObjectName("comparison_base_label")
        self.base_label.setTextFormat(Qt.TextFormat.PlainText)
        self.base_label.setWordWrap(True)
        self.base_label.setStyleSheet("color: #334155;")

        self.target_label = QLabel(self.card)
        self.target_label.setObjectName("comparison_target_label")
        self.target_label.setTextFormat(Qt.TextFormat.PlainText)
        self.target_label.setWordWrap(True)
        self.target_label.setStyleSheet("color: #334155;")

        self.summary_label = QLabel(self.card)
        self.summary_label.setObjectName("comparison_summary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("color: #0f172a; font-weight: 600;")

        self.status_label = QLabel(self.card)
        self.status_label.setObjectName("comparison_status")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(f"color: {_INFO_COLOR};")
        self.status_label.hide()

        self.files_tree = QTreeWidget(self.card)
        self.files_tree.setObjectName("comparison_files")
        self.files_tree.setHeaderLabels(list(_COLUMNS))
        self.files_tree.setRootIsDecorated(False)
        self.files_tree.setUniformRowHeights(True)
        self.files_tree.setAlternatingRowColors(True)
        self.files_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.files_tree.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.files_tree.installEventFilter(self)
        self.files_tree.itemSelectionChanged.connect(self._update_state)
        self.files_tree.itemActivated.connect(
            lambda _item, _column: self._request_file_diff()
        )
        header_view = self.files_tree.header()
        header_view.setSectionResizeMode(
            _FILE_COLUMN, QHeaderView.ResizeMode.Stretch
        )
        for column in (1, 2, 3, _BINARY_COLUMN):
            header_view.setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )

        self.open_diff_button = QPushButton("Открыть diff", self.card)
        self.open_diff_button.setObjectName("comparison_open_diff")
        self.open_diff_button.clicked.connect(self._request_file_diff)

        self.repeat_button = QPushButton("Повторить сравнение", self.card)
        self.repeat_button.setObjectName("branch_comparison_repeat")
        self.repeat_button.clicked.connect(self._repeat_branch)
        self.repeat_button.hide()
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addWidget(self.open_diff_button)
        buttons.addWidget(self.repeat_button)
        buttons.addStretch(1)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)
        card_layout.addLayout(header)
        card_layout.addWidget(self.base_label)
        card_layout.addWidget(self.target_label)
        card_layout.addWidget(self.summary_label)
        card_layout.addWidget(self.status_label)
        card_layout.addWidget(self.files_tree, 1)
        card_layout.addLayout(buttons)

        centered = QHBoxLayout()
        centered.setContentsMargins(0, 0, 0, 0)
        centered.addStretch(1)
        centered.addWidget(self.card)
        centered.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)
        layout.addLayout(centered)
        layout.addStretch(1)

        self._escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._escape_shortcut.activated.connect(self._close)

        self._update_state()
        self.hide()

    # --- публичный интерфейс ---

    def show_branch_loading(self, refs):
        self._set_branch_refs(refs)
        self._base = self._target = None
        self._loading = True
        self._comparison = None
        self.files_tree.clear()
        self.summary_label.clear()
        self._set_status("Загрузка вершин и сравнение веток…", error=False)
        self._open()
        self._update_state()

    def show_branch_error(self, refs, message):
        self._set_branch_refs(refs)
        self._base = self._target = None
        self._loading = False
        self._comparison = None
        self.files_tree.clear()
        self.summary_label.clear()
        self._set_status(message, error=True)
        self._open()
        self._update_state()
        self.repeat_button.setFocus()

    def _set_branch_refs(self, refs):
        self._branch_refs = refs
        self.title_label.setText("Сравнение вершин веток A → B")
        self.base_label.setText("A (base): " + refs[0])
        self.base_label.setToolTip("")
        self.target_label.setText("B (target): " + refs[1])
        self.target_label.setToolTip("")

    def _repeat_branch(self):
        if self._branch_refs is not None and not self._loading:
            self.repeat_branch_requested.emit(self._branch_refs)

    def show_loading(self, base: Commit | BranchTip, target: Commit | BranchTip) -> None:
        """Открывает окно и показывает, что сравнение выполняется."""
        self._set_commits(base, target)
        self._loading = True
        self._comparison = None
        self.files_tree.clear()
        self.summary_label.clear()
        self._set_status("Сравнение коммитов…", error=False)
        self._open()
        self._update_state()

    def show_comparison(
        self,
        base: Commit | BranchTip,
        target: Commit | BranchTip,
        comparison: CommitComparison,
    ) -> None:
        """Показывает готовый список файлов и сводку; пустой список — «Изменений нет»."""
        self._set_commits(base, target)
        self._loading = False
        self._comparison = comparison
        # A valid comparison can contain 10,000 rows, batch the widget update.
        self.files_tree.setUpdatesEnabled(False)
        previous = self.files_tree.blockSignals(True)
        try:
            self.files_tree.clear()
            self.files_tree.addTopLevelItems([self._comparison_row(compared) for compared in comparison.files])
        finally:
            self.files_tree.blockSignals(previous)
            self.files_tree.setUpdatesEnabled(True)
        self.summary_label.setText("Различий нет" if self._branch_refs is not None and not comparison.files
                                   else format_comparison_summary(comparison.summary))
        self._set_status("", error=False, visible=False)
        self._open()
        self._update_state()
        if comparison.files:
            self.files_tree.setFocus()
        elif self._branch_refs is not None:
            self.repeat_button.setFocus()

    def show_error(self, base: Commit | BranchTip, target: Commit | BranchTip, message: str) -> None:
        """Показывает ошибку сравнения, не оставляя прежний список."""
        self._set_commits(base, target)
        self._loading = False
        self._comparison = None
        self.files_tree.clear()
        self.summary_label.clear()
        self._set_status(message, error=True)
        self._open()
        self._update_state()

    def hide_overlay(self) -> None:
        """Скрывает окно, не стирая выбранные A/B (закрытие представления)."""
        self.hide()

    def reset(self) -> None:
        """Сбрасывает состояние; вызывается при смене/закрытии репозитория."""
        self._base = None
        self._target = None
        self._branch_refs = None
        self.repeat_button.hide()
        self._comparison = None
        self._loading = False
        self.files_tree.clear()
        self.base_label.clear()
        self.target_label.clear()
        self.summary_label.clear()
        self._set_status("", error=False, visible=False)
        self.hide()

    @property
    def base_commit(self) -> Commit | BranchTip | None:
        return self._base

    @property
    def target_commit(self) -> Commit | BranchTip | None:
        return self._target

    @property
    def comparison(self) -> CommitComparison | None:
        return self._comparison

    @property
    def files(self) -> tuple[ComparedFile, ...]:
        return () if self._comparison is None else self._comparison.files

    @property
    def selected_file(self) -> ComparedFile | None:
        item = self.files_tree.currentItem()
        if item is None:
            return None
        value = item.data(_FILE_COLUMN, Qt.ItemDataRole.UserRole)
        return value if isinstance(value, ComparedFile) else None

    @property
    def is_loading(self) -> bool:
        return self._loading

    # --- внутренняя реализация ---

    def _set_commits(self, base: Commit | BranchTip, target: Commit | BranchTip) -> None:
        self._base = base
        self._target = target
        if isinstance(base, BranchTip) and isinstance(target, BranchTip):
            self._set_branch_refs((base.ref_name, target.ref_name))
        else:
            self._branch_refs = None
            self.title_label.setText(comparison_overlay_title())
        self.base_label.setText(comparison_commit_text("A (base)", base))
        self.base_label.setToolTip(base.hash)
        self.target_label.setText(comparison_commit_text("B (target)", target))
        self.target_label.setToolTip(target.hash)

    def _comparison_row(self, compared: ComparedFile) -> QTreeWidgetItem:
        additions, deletions = comparison_counts_text(compared)
        item = QTreeWidgetItem(
            [
                display_path(compared.change),
                change_label(compared.change.change_type),
                additions,
                deletions,
                comparison_binary_text(compared),
            ]
        )
        item.setData(_FILE_COLUMN, Qt.ItemDataRole.UserRole, compared)
        item.setToolTip(_FILE_COLUMN, '<pre>' + html.escape(display_path(compared.change)) + '</pre>')
        return item

    def _set_status(
        self, message: str, *, error: bool, visible: bool = True
    ) -> None:
        self.status_label.setText(message)
        self.status_label.setStyleSheet(
            f"color: {_ERROR_COLOR if error else _INFO_COLOR};"
        )
        self.status_label.setVisible(visible)

    def _update_state(self) -> None:
        selected = self.selected_file
        self.repeat_button.setVisible(self._branch_refs is not None)
        self.repeat_button.setEnabled(self._branch_refs is not None and not self._loading)
        reason = "Выберите файл в списке."
        addressable = False
        if selected is not None:
            try:
                validate_historical_change_paths(selected.change)
            except ValueError as exc:
                reason = str(exc)
            else:
                addressable = True
                reason = "Открыть diff выбранного файла от A к B."
        self.open_diff_button.setEnabled(addressable and not self._loading)
        self.open_diff_button.setToolTip(reason)

    def eventFilter(self, watched, event):  # noqa: N802 (Qt API)
        if (watched is self.files_tree and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_Escape):
            self._close()
            return True
        return super().eventFilter(watched, event)

    def _request_file_diff(self) -> None:
        if not self.open_diff_button.isEnabled():
            return
        compared = self.selected_file
        if compared is not None:
            self.file_diff_requested.emit(compared)

    def _close(self) -> None:
        self.hide()
        self.close_requested.emit()

    def _open(self) -> None:
        self._fit_parent()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _fit_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.setGeometry(parent.rect())
        width = max(_CARD_MIN_WIDTH, min(_CARD_WIDTH, parent.rect().width() - 40))
        self.card.setFixedWidth(width)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._fit_parent()
        super().showEvent(event)
