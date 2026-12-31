"""Полноэкранная панель diff выбранного файла.

Одна панель используется и для файла коммита (правая панель «Изменённые файлы»),
и для файла рабочей директории (нижняя панель Changes): встроенные diff слишком
малы, поэтому файл открывается крупной секцией поверх всего окна с крестиком.
Виджет только рисует готовый ``Diff`` — Git не запускает; данные передаёт
``MainWindow`` после фоновой загрузки.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import toned_style

from git_visualizer.presentation.widgets.inline_hunks import InlineHunks

from git_visualizer.presentation.widgets.window_style import style_title

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models import (
    ChangedFile,
    Commit,
    Diff,
    FileChange,
    StashEntry,
)
from git_visualizer.domain.models.branch import BranchTip
from git_visualizer.presentation.comparison_texts import (
    change_label,
    comparison_diff_base_text,
    comparison_diff_title,
    display_path,
)
from git_visualizer.presentation.stash_texts import format_stash_date
from git_visualizer.presentation.widgets.diff_view import DiffView

UNTRACKED_NOTICE = (
    "Файл не отслеживается Git: текстовый diff недоступен, пока файл не добавлен "
    "в индекс."
)
_STAGED_BASE_TEXT = "Staged diff: индекс относительно HEAD."
_UNSTAGED_BASE_TEXT = "Unstaged diff: рабочая директория относительно индекса."
_CONFLICT_BASE_TEXT = "Конфликт (unmerged): показан объединённый diff Git."


class DiffOverlay(QWidget):
    """Большая панель diff поверх окна; закрывается крестиком или клавишей Esc."""

    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("diff_overlay")
        self._shell = parent
        self.worktree_host = None
        # Embedded detail pane, not a centered workspace overlay.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        toned_style(self, "#diff_overlay { background: palette(base); border: none; }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        title = self.section_title = QLabel(tr('Diff файла'))
        title.setObjectName("diff_overlay_title")
        style_title(title)

        self.close_button = QPushButton("×", self)
        self.close_button.setObjectName("diff_overlay_close")
        self.close_button.setFixedSize(28, 28)
        self.close_button.setToolTip(tr('Закрыть diff (Esc)'))
        self.close_button.setAccessibleName(tr('Закрыть diff'))
        self.close_button.clicked.connect(self._close)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.close_button)

        self.diff_view = DiffView(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(6)
        layout.addLayout(header)
        layout.addWidget(self.diff_view, 1)
        self._layout = layout
        # Дополнительный слой может быть вставлен между заголовком и diff
        # (например, выбор hunk для Partial Stage). Сам overlay остаётся
        # представлением: DiffView не редактируется и остаётся read-only.
        self._accessory_widget: QWidget | None = None

        self.hide()

    def set_accessory_widget(self, widget: QWidget | None) -> None:
        """Задаёт дополнительный слой под заголовком панели diff.

        Используется отдельным слоем выбора hunk: ``DiffOverlay`` не знает о его
        содержимом и не запускает Git. ``None`` убирает слой.
        """
        if self._accessory_widget is not None:
            self.diff_view.layout().removeWidget(self._accessory_widget)
            self._accessory_widget.hide()
            self._accessory_widget.setParent(None)
            self._accessory_widget = None
        if widget is None:
            return
        # После имени файла и базы сравнения, перед самим diff.
        self.diff_view.layout().insertWidget(2, widget)
        self._accessory_widget = widget
        from git_visualizer.presentation.widgets.hunk_selection_panel import HunkSelectionPanel
        if isinstance(widget,HunkSelectionPanel):
            self.inline_hunks = InlineHunks(self.diff_view.editor, widget)

    # --- файл коммита ---

    def show_commit_loading(self, commit: Commit, file_change: FileChange) -> None:
        """Открывает панель и показывает, что diff коммита загружается."""
        self._place(False)
        self._show(
            tr('Загрузка diff…'), phrases=(tr('Читаем diff'),tr('Ждём ответ Git')),
            title=commit_diff_title(file_change),
            base_text=commit_diff_base_text(commit, None),
        )

    def show_commit_diff(
        self, commit: Commit, file_change: FileChange, diff: Diff
    ) -> None:
        """Показывает готовый diff файла коммита."""
        self._place(False)
        self._open()
        self.diff_view.show_diff(
            diff,
            title=commit_diff_title(file_change),
            base_text=commit_diff_base_text(commit, diff),
        )

    def show_commit_error(
        self, commit: Commit, file_change: FileChange, message: str
    ) -> None:
        self._place(False)
        self._show(
            message,
            title=commit_diff_title(file_change),
            base_text=commit_diff_base_text(commit, None),
        )

    # --- файл рабочей директории ---

    def show_worktree_loading(
        self, changed_file: ChangedFile, staged: bool
    ) -> None:
        """Открывает панель и показывает, что diff рабочей директории загружается."""
        self._place(True)
        self._show(
            tr('Загрузка diff…'), phrases=(tr('Читаем diff'),tr('Ждём ответ Git')),
            title=worktree_diff_title(changed_file, staged),
            base_text=worktree_diff_base_text(changed_file, staged),
        )

    def show_worktree_diff(
        self, changed_file: ChangedFile, staged: bool, diff: Diff
    ) -> None:
        """Показывает готовый diff файла из индекса или рабочей директории."""
        self._place(True)
        self._open()
        self.diff_view.show_diff(
            diff,
            title=worktree_diff_title(changed_file, staged),
            base_text=worktree_diff_base_text(changed_file, staged),
        )

    def show_worktree_error(
        self, changed_file: ChangedFile, staged: bool, message: str
    ) -> None:
        self._place(True)
        self._show(
            message,
            title=worktree_diff_title(changed_file, staged),
            base_text=worktree_diff_base_text(changed_file, staged),
        )

    def show_untracked(self, changed_file: ChangedFile, staged: bool) -> None:
        """Пояснение для неотслеживаемого файла: Git diff по нему не строит."""
        self._place(True)
        self._show(
            tr(UNTRACKED_NOTICE),
            title=worktree_diff_title(changed_file, staged),
            base_text=worktree_diff_base_text(changed_file, staged),
        )

    # --- запись Stash ---

    def show_stash_loading(self, entry: StashEntry) -> None:
        """Открывает панель и показывает, что содержимое Stash загружается."""
        self._place(False)
        self._show(
            tr('Загрузка содержимого Stash…'), phrases=(tr('Читаем Stash'),tr('Ждём ответ Git')),
            title=stash_diff_title(entry),
            base_text=stash_diff_base_text(entry),
        )

    def show_stash_content(self, entry: StashEntry, diff: Diff) -> None:
        """Показывает tracked и untracked diff выбранной записи Stash."""
        self._place(False)
        self._open()
        self.diff_view.show_diff(
            diff,
            title=stash_diff_title(entry),
            base_text=stash_diff_base_text(entry),
        )

    def show_stash_error(self, entry: StashEntry, message: str) -> None:
        self._place(False)
        self._show(
            message,
            title=stash_diff_title(entry),
            base_text=stash_diff_base_text(entry),
        )

    # --- сравнение коммитов A/B ---

    def show_comparison_loading(
        self, base: Commit | BranchTip, target: Commit | BranchTip, file_change: FileChange
    ) -> None:
        """Открывает панель для файла сравнения A/B, пока diff загружается."""
        self._place(False)
        self._show(
            tr('Загрузка diff…'), phrases=(tr('Читаем diff'),tr('Ждём ответ Git')),
            title=comparison_diff_title(base, target, file_change),
            base_text=comparison_diff_base_text(base, target),
        )

    def show_comparison_diff(
        self,
        base: Commit | BranchTip,
        target: Commit | BranchTip,
        file_change: FileChange,
        diff: Diff,
    ) -> None:
        """Показывает diff файла при переходе от дерева A к дереву B.

        База формулируется как A → B. ``commit_diff_base_text`` здесь не
        используется: он описывает родителя коммита, что для произвольных A/B
        неверно (ТЗ §39.4 п. 7).
        """
        self._place(False)
        self._open()
        self.diff_view.show_diff(
            diff,
            title=comparison_diff_title(base, target, file_change),
            base_text=comparison_diff_base_text(base, target),
        )

    def show_comparison_error(
        self,
        base: Commit | BranchTip,
        target: Commit | BranchTip,
        file_change: FileChange,
        message: str,
    ) -> None:
        self._place(False)
        self._show(
            message,
            title=comparison_diff_title(base, target, file_change),
            base_text=comparison_diff_base_text(base, target),
        )

    # --- история файла ---

    def show_file_history_loading(
        self, commit: Commit, file_change: FileChange
    ) -> None:
        """Открывает панель для записи истории файла, пока diff загружается."""
        self._place(False)
        self._show(
            tr('Загрузка diff…'), phrases=(tr('Читаем diff'),tr('Ждём ответ Git')),
            title=file_history_diff_title(commit, file_change),
            base_text=file_history_diff_base_text(commit, None),
        )

    def show_file_history_diff(
        self, commit: Commit, file_change: FileChange, diff: Diff
    ) -> None:
        """Показывает diff файла в историческом коммите (FR-HIST-10).

        В заголовке и строке базы явно названы коммит и база сравнения: для
        исторического изменения это первый родитель, для root-коммита — пустое
        дерево.
        """
        self._place(False)
        self._open()
        self.diff_view.show_diff(
            diff,
            title=file_history_diff_title(commit, file_change),
            base_text=file_history_diff_base_text(commit, diff),
        )

    def show_file_history_error(
        self, commit: Commit, file_change: FileChange, message: str
    ) -> None:
        self._place(False)
        self._show(
            message,
            title=file_history_diff_title(commit, file_change),
            base_text=file_history_diff_base_text(commit, None),
        )

    # --- общее ---

    def hide_overlay(self) -> None:
        """Скрывает панель, не сообщая о закрытии (смена коммита/репозитория)."""
        self.hide()
        if self.worktree_host is not None:
            self.worktree_host.layout().itemAt(0).widget().show()
        self.diff_view.message_label.stop_loading()
        self.diff_view.release_historical()

    def _show(self, message: str, *, title: str, base_text: str, phrases=()) -> None:
        self._open()
        self.diff_view.show_message(message, title=title, base_text=base_text,phrases=phrases)

    def _place(self, embedded):
        target = self.worktree_host if embedded else self._shell
        if target is None or self.parentWidget() is target:
            return
        self.setParent(target)
        toned_style(self, "#diff_overlay { background: palette(base); border: "
                    + ("none; }" if embedded else "1px solid palette(mid); }"))
        if embedded:
            target.layout().addWidget(self)
        self.close_button.setVisible(not embedded)
        self.section_title.setVisible(not embedded)

    def _open(self) -> None:
        self._fit_parent()
        if self.worktree_host is not None and self.parentWidget() is self.worktree_host:
            self.worktree_host.layout().itemAt(0).widget().hide()
        self.show()
        self.raise_()
        if self.parentWidget() is self._shell:
            self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _close(self) -> None:
        self.hide_overlay()
        self.close_requested.emit()

    def _fit_parent(self) -> None:
        parent = self.parentWidget()
        if parent is self._shell and parent is not None:
            self.setGeometry(parent.rect())

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._fit_parent()
        super().showEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Escape:
            self._close()
            event.accept()
            return
        super().keyPressEvent(event)


def commit_diff_title(file_change: FileChange) -> str:
    return f"{display_path(file_change)} — {change_label(file_change.change_type)}"


def commit_diff_base_text(commit: Commit, diff: Diff | None) -> str:
    """Явная база сравнения коммита: merge — первый родитель, root — пустое дерево."""
    base_hash = diff.base_commit_hash if diff is not None else _first_parent(commit)
    if base_hash is None:
        if diff is None:
            return tr('База сравнения уточняется по объекту коммита.')
        return tr('Сравнение с пустым деревом (root-коммит).')
    short = base_hash[:7]
    if commit.is_merge:
        return tr('Сравнение с первым родителем {0} (merge-коммит).', short)
    return tr('Сравнение с родителем {0}.', short)


def file_history_diff_title(commit: Commit, file_change: FileChange) -> str:
    """Заголовок исторического diff: путь, статус и коммит записи истории."""
    return (
        tr('{0} — {1}, коммит {2}', display_path(file_change), change_label(file_change.change_type), commit.short_hash)
    )


def file_history_diff_base_text(commit: Commit, diff: Diff | None) -> str:
    """База исторического diff: коммит и родитель (root — пустое дерево)."""
    return (
        tr('Исторический diff коммита {0}. {1}', commit.short_hash, commit_diff_base_text(commit, diff))
    )


def worktree_diff_title(changed_file: ChangedFile, staged: bool) -> str:
    section = tr('в индексе') if staged else tr('вне индекса')
    return f"{display_path(changed_file)} — {section}"


def worktree_diff_base_text(changed_file: ChangedFile, staged: bool) -> str:
    if changed_file.is_conflicted:
        return tr(_CONFLICT_BASE_TEXT)
    return tr(_STAGED_BASE_TEXT) if staged else tr(_UNSTAGED_BASE_TEXT)


def stash_diff_title(entry: StashEntry) -> str:
    """Заголовок панели содержимого Stash: selector и сообщение записи."""
    message = entry.message.strip() or tr('без сообщения')
    return f"Stash {entry.selector}: {message}"


def stash_diff_base_text(entry: StashEntry) -> str:
    """База показа Stash: hash, дата и состав tracked/untracked."""
    return (
        tr('Запись {0} · {1} · {2}. Показаны отслеживаемые изменения и, если они сохранены, untracked-файлы (третий родитель Stash).', entry.selector, entry.short_hash, format_stash_date(entry.created_at))
    )


def _first_parent(commit: Commit) -> str | None:
    return commit.parent_hashes[0] if commit.parent_hashes else None
