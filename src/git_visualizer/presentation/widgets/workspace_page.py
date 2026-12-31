"""Рабочая область открытого репозитория: верхняя панель, сплиттеры и панели."""

from __future__ import annotations
from git_visualizer.localization import tr

from PySide6.QtCore import QByteArray, QEasingCurve, QEvent, QPointF, Qt, Signal, QVariantAnimation
from PySide6.QtGui import QIcon, QPainter, QPen, QPixmap, QColor
from PySide6.QtWidgets import (QHBoxLayout, QPushButton, QStackedWidget, QVBoxLayout, QWidget)
from git_visualizer.presentation.theme import colors

from git_visualizer.domain.models import Commit, FileChange, Repository
from git_visualizer.presentation.controllers.repository_controller import WorkspaceData
from git_visualizer.presentation.widgets.branches_panel import BranchesPanel
from git_visualizer.presentation.widgets.changes_panel import ChangesPanel
from git_visualizer.presentation.widgets.commit_details_panel import CommitDetailsPanel
from git_visualizer.presentation.widgets.graph_view import GraphView
from git_visualizer.presentation.widgets.history_notice import HistoryNoticeBar
from git_visualizer.presentation.widgets.top_bar import TopBar

class _BranchToggleButton(QPushButton):
    """The drawer has one toggle; a chevron indicates the direction of its next movement."""

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        token = "text" if self.isEnabled() else "disabled"
        p.setPen(QPen(QColor(colors()[token]), 1.5, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        d = -1 if self.isChecked() else 1
        x, y = self.width() - 13, self.rect().center().y()
        start = QPointF(x - 2*d, y - 4)
        tip = QPointF(x + 2*d, y)
        end = QPointF(x - 2*d, y + 4)
        p.drawLine(start, tip)
        p.drawLine(tip, end)
        p.end()


class WorkspacePage(QWidget):
    """Two persistent repository views. Drawers never participate in canvas sizing.

    The controller owns data and Git operations; this page only delegates actions
    and restores the local view state when moving between History and Changes.
    """

    reflog_requested = Signal()
    refresh_requested = Signal()
    close_repository_requested = Signal()
    fetch_requested = Signal(bool)  # one-shot --tags switch
    pull_requested = Signal()
    push_requested = Signal()
    remote_settings_requested = Signal()
    identity_settings_requested = Signal()
    commit_selected = Signal(str)
    file_selected = Signal(str, object)  # commit hash, FileChange
    file_history_requested = Signal(str, object)  # commit hash, FileChange
    snapshot_file_requested = Signal(str, object)
    worktree_file_selected = Signal(object, bool)  # ChangedFile, staged
    worktree_diff_requested = Signal(object, bool)  # ChangedFile, staged
    changes_refresh_requested = Signal()
    changes_stage_requested = Signal(object)  # tuple[ChangedFile, ...]
    changes_unstage_requested = Signal(object)  # tuple[ChangedFile, ...]
    changes_stage_all_requested = Signal()
    changes_unstage_all_requested = Signal()
    changes_discard_requested = Signal(object)  # tuple[ChangedFile, ...]
    changes_commit_requested = Signal()  # открыть окно сообщения коммита
    operation_dialog_requested = Signal()
    operation_write_blocked = Signal()
    stash_refresh_requested = Signal()
    stash_create_requested = Signal(str)  # сообщение
    stash_show_requested = Signal(object)  # StashEntry
    stash_apply_requested = Signal(object)  # StashEntry
    stash_pop_requested = Signal(object)  # StashEntry
    stash_drop_requested = Signal(object)  # StashEntry
    stash_selection_changed = Signal()
    stash_tab_activated = Signal()
    branch_create_requested = Signal(str, object)  # имя, hash коммита или None
    branch_switch_requested = Signal(str)  # имя локальной ветки
    branch_lease_requested = Signal(str)
    branch_rebase_requested = Signal(str)
    branch_comparison_requested = Signal(object)
    branch_merge_requested = Signal(str)  # полный refs/heads/<name>
    branch_track_requested = Signal(str, str)  # remote-tracking ветка, локальное имя
    branch_set_upstream_requested = Signal(str, str)  # локальная ветка, upstream
    branch_unset_upstream_requested = Signal(str)  # локальная ветка
    branch_rename_requested = Signal(str, str)  # старое имя, новое имя
    branch_delete_requested = Signal(str)  # имя локальной ветки
    branch_delete_remote_requested = Signal(str, str)  # remote, короткое имя ветки
    tag_create_requested = Signal(str, str, bool, str)  # имя, коммит, annotated, текст
    tag_delete_requested = Signal(str)  # имя локального тега
    tag_push_requested = Signal(str)  # имя тега
    tag_delete_remote_requested = Signal(str)  # имя тега на remote
    tag_show_on_graph_requested = Signal(str)  # полный refs/tags/<name>
    search_commits_requested = Signal()  # открыть окно поиска коммитов
    older_history_requested = Signal()
    compare_base_requested = Signal(str)  # выбрать коммит как точку A
    compare_with_base_requested = Signal(str)  # сравнить коммит с точкой A
    compare_base_reset_requested = Signal()  # сбросить точку A

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("workspace_page")

        self._data: WorkspaceData | None = None
        self._commits_by_hash: dict[str, Commit] = {}
        self._selected_commit_hash: str | None = None
        self._selected_file: FileChange | None = None
        self._history_loading = False

        self.top_bar = TopBar(self)
        self.graph_view = GraphView(self)
        self.history_notice = HistoryNoticeBar(self)
        self.branches_panel = BranchesPanel(self)
        self.details_panel = CommitDetailsPanel(self)
        self.changes_panel = ChangesPanel(self)

        # Граф и уведомление об ограниченной истории живут в одной области
        # сплиттера: при догрузке страницы уведомление не сдвигает панели.
        self.graph_area = QWidget(self)
        self.graph_area.setObjectName("graph_area")
        graph_layout = QVBoxLayout(self.graph_area)
        graph_layout.setContentsMargins(0, 0, 0, 0)
        graph_layout.setSpacing(0)
        graph_layout.addWidget(self.graph_view, 1)
        graph_layout.addWidget(self.history_notice)

        self.branches_panel.setParent(self.graph_area)
        self.details_panel.setParent(self.graph_area)
        self.branches_panel.hide()
        self.details_panel.hide()
        self.details_panel.close_requested.connect(self.details_panel.hide)
        self.details_panel.expansion_changed.connect(self._place_drawers)
        self.graph_view.ref_menu_requested.connect(self.branches_panel.show_ref_menu)
        self.history_button = QPushButton(tr('История'), self)
        self.changes_button = QPushButton(tr('Изменения'), self)
        # The toggle and drawer are overlays on the graph, never a layout row.
        self.branch_button = _BranchToggleButton(tr('Ветки'), self.graph_area)
        self.branch_button.setObjectName("branch_overlay_button")
        self.branch_button.setAccessibleName(tr('Ветки'))
        self.branch_button.setToolTip(tr('Показать ветки и теги'))
        self.branch_button.setCheckable(True)
        self.branch_button.setFixedSize(98, 30)
        self.branch_button.clicked.connect(self._toggle_branches)
        self._branch_open = False
        self._branch_slide = 0.0
        self._branch_animation = QVariantAnimation(self)
        self._branch_animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._branch_animation.valueChanged.connect(self._slide_branch_drawer)
        self._branch_animation.finished.connect(self._finish_branch_slide)
        self.graph_area.installEventFilter(self)
        self.graph_view.installEventFilter(self)
        self.history_button.setCheckable(True)
        self.changes_button.setCheckable(True)
        self.history_button.clicked.connect(lambda: self.set_mode("history"))
        self.changes_button.clicked.connect(lambda: self.set_mode("changes"))
        self.mode_stack = QStackedWidget(self)
        self.mode_stack.addWidget(self.graph_area)
        self.mode_stack.addWidget(self.changes_panel)
        nav_row = QWidget(self)
        nav_row.setObjectName("workspace_navigation")
        bar = QHBoxLayout(nav_row)
        bar.setContentsMargins(8,3,8,3)
        bar.setSpacing(6)
        for button in (self.history_button,self.changes_button):
            bar.addWidget(button)
        self.operation_button = QPushButton(self)
        self.operation_button.setObjectName("history_operation_button")
        self.operation_button.clicked.connect(self.operation_dialog_requested)
        self.operation_button.hide()
        bar.addWidget(self.operation_button)
        bar.addStretch()
        search = self.details_panel.search_button
        search.setText("")
        search.setAccessibleName(tr('Поиск коммитов'))
        search.setFixedSize(32,28)
        bar.addWidget(search)
        self.refresh_appearance()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(0)
        layout.addWidget(self.top_bar)
        nav_row.setMinimumHeight(max(28, self.history_button.sizeHint().height()) + 6)
        layout.addWidget(nav_row)
        layout.addWidget(self.mode_stack,1)
        self.set_mode("history")

        self.top_bar.refresh_requested.connect(self.refresh_requested)
        self.top_bar.close_repository_requested.connect(
            self.close_repository_requested
        )
        self.top_bar.fetch_requested.connect(self.fetch_requested)
        self.top_bar.pull_requested.connect(self.pull_requested)
        self.top_bar.push_requested.connect(self.push_requested)
        self.top_bar.remote_settings_requested.connect(
            self.remote_settings_requested
        )
        self.top_bar.identity_settings_requested.connect(
            self.identity_settings_requested
        )
        self.graph_view.reflog_requested.connect(self.reflog_requested)
        self.graph_view.commit_selected.connect(self._on_commit_selected)
        # Сравнение A/B: состояние A живёт в MainWindow, панель и граф только
        # показывают метку и доступность действий (FR-DIFF-09).
        self.graph_view.compare_base_requested.connect(
            self.compare_base_requested
        )
        self.graph_view.compare_with_base_requested.connect(
            self.compare_with_base_requested
        )
        self.top_bar.compare_base_reset_requested.connect(
            self.compare_base_reset_requested
        )
        # Выбор тега на графе ведёт в существующую секцию «Теги» левой панели:
        # панель раскрывает секцию, выбирает строку по полному ref и прокручивает
        # список. Отдельного списка тегов не создаётся.
        self.graph_view.tag_selected.connect(self._on_tag_selected)
        self.details_panel.file_selected.connect(self._on_file_selected)
        self.details_panel.snapshot_file_requested.connect(self.snapshot_file_requested)
        self.details_panel.file_history_requested.connect(
            self._on_file_history_requested
        )
        self.changes_panel.file_selected.connect(self.worktree_file_selected)
        self.changes_panel.diff_requested.connect(self.worktree_diff_requested)
        self.changes_panel.refresh_requested.connect(self.changes_refresh_requested)
        self.changes_panel.stage_requested.connect(self.changes_stage_requested)
        self.changes_panel.unstage_requested.connect(self.changes_unstage_requested)
        self.changes_panel.stage_all_requested.connect(
            self.changes_stage_all_requested
        )
        self.changes_panel.unstage_all_requested.connect(
            self.changes_unstage_all_requested
        )
        self.changes_panel.discard_requested.connect(
            self.changes_discard_requested
        )
        self.changes_panel.commit_requested.connect(
            self.changes_commit_requested
        )
        self.changes_panel.operation_dialog_requested.connect(
            self.operation_dialog_requested
        )
        self.changes_panel.operation_write_blocked.connect(self.operation_write_blocked)
        self.changes_panel.stash_refresh_requested.connect(
            self.stash_refresh_requested
        )
        self.changes_panel.stash_create_requested.connect(
            self.stash_create_requested
        )
        self.changes_panel.stash_show_requested.connect(
            self.stash_show_requested
        )
        self.changes_panel.stash_apply_requested.connect(
            self.stash_apply_requested
        )
        self.changes_panel.stash_pop_requested.connect(self.stash_pop_requested)
        self.changes_panel.stash_drop_requested.connect(
            self.stash_drop_requested
        )
        self.changes_panel.stash_selection_changed.connect(
            self.stash_selection_changed
        )
        self.changes_panel.stash_tab_activated.connect(
            self.stash_tab_activated
        )
        self.branches_panel.create_branch_requested.connect(
            self.branch_create_requested
        )
        self.branches_panel.switch_branch_requested.connect(
            self.branch_switch_requested
        )
        self.branches_panel.lease_requested.connect(self.branch_lease_requested)
        self.branches_panel.rebase_requested.connect(self.branch_rebase_requested)
        self.branches_panel.compare_branches_requested.connect(self.branch_comparison_requested)
        self.branches_panel.merge_branch_requested.connect(
            self.branch_merge_requested
        )
        self.branches_panel.track_branch_requested.connect(
            self.branch_track_requested
        )
        self.branches_panel.set_upstream_requested.connect(
            self.branch_set_upstream_requested
        )
        self.branches_panel.unset_upstream_requested.connect(
            self.branch_unset_upstream_requested
        )
        self.branches_panel.rename_branch_requested.connect(
            self.branch_rename_requested
        )
        self.branches_panel.delete_branch_requested.connect(
            self.branch_delete_requested
        )
        self.branches_panel.delete_remote_branch_requested.connect(
            self.branch_delete_remote_requested
        )
        self.branches_panel.create_tag_requested.connect(
            self.tag_create_requested
        )
        self.branches_panel.delete_tag_requested.connect(
            self.tag_delete_requested
        )
        self.branches_panel.push_tag_requested.connect(self.tag_push_requested)
        self.branches_panel.delete_remote_tag_requested.connect(
            self.tag_delete_remote_requested
        )
        self.branches_panel.show_tag_on_graph_requested.connect(
            self.tag_show_on_graph_requested
        )
        self.details_panel.search_commits_requested.connect(
            self.search_commits_requested
        )
        self.history_notice.load_more_requested.connect(
            self.older_history_requested.emit
        )
        self.clear()

    def set_repository(self, repository: Repository) -> None:
        """Показывает репозиторий в верхней панели до загрузки истории."""
        self.top_bar.set_repository(repository)

    def set_workspace_data(
        self, data: WorkspaceData, *, preserve_selection: bool = False,
        rebuild_graph: bool = True, local_refresh: bool = False,
        responsive_build: bool = False,
    ) -> None:
        """Отображает загруженные историю, граф, ветки и remote.

        :param preserve_selection: сохранить выбранный коммит и файл. Догрузка
            более старой истории перерисовывает граф целиком, но продолжает его
            вниз: выбранный коммит остаётся на месте, и панель деталей не
            сбрасывается. При обычной загрузке и обновлении выбор снимается.
        """
        selected_hash = (
            self._selected_commit_hash if preserve_selection else None
        )
        selected_file = self._selected_file if preserve_selection else None
        previous = self._data
        self._data = data
        self._commits_by_hash = {commit.hash: commit for commit in data.commits}
        self._selected_commit_hash = (
            selected_hash if selected_hash in self._commits_by_hash or local_refresh else None
        )
        if self._selected_commit_hash is None:
            selected_file = None
        self._selected_file = selected_file
        selected_commit = (
            self._commits_by_hash.get(self._selected_commit_hash)
            if self._selected_commit_hash is not None
            else None
        )

        self.top_bar.set_repository(data.repository)
        self.graph_view.set_amend_head(data.repository.head_commit)
        self.top_bar.set_remotes(data.remotes)
        self._update_top_bar_tracking(data)
        if rebuild_graph:
            self.graph_view.set_graph(
                data.layout, commits=data.commits, ref_labels=data.ref_labels,
                responsive_build=responsive_build,
            )
            if selected_commit is not None:
                self.graph_view.select_commit(self._selected_commit_hash)
        lane_colors = self.graph_view.ref_lane_colors(branch.commit_hash for branch in data.branches)
        if not local_refresh or previous is None or (previous.branches, previous.remotes, previous.tags) != (data.branches, data.remotes, data.tags):
            self.branches_panel.set_branches(data.branches, data.remotes, data.tags,
                                            preserve_selection=local_refresh, lane_colors=lane_colors)
        else:
            self.branches_panel.set_graph_lane_colors(lane_colors)
        self.branches_panel.set_selected_commit(selected_commit)
        self.details_panel.set_search_enabled(True)

        if selected_commit is None and not (local_refresh and selected_hash):
            if data.commits:
                self.details_panel.clear()
            else:
                self.details_panel.show_empty_repository()
        self._update_history_notice()

    def set_history_loading(self, loading: bool) -> None:
        """Показывает загрузку более старой страницы истории (FR-HIST-07).

        Пока идёт запрос, кнопка догрузки заблокирована: следующая страница
        запрашивается только после завершения текущей.
        """
        self._history_loading = loading
        self._update_history_notice()

    def set_busy(self, busy: bool, message: str | None = None, *, phrases=()) -> None:
        self.top_bar.set_busy(busy, message, phrases=phrases)
        self.branches_panel.set_busy(busy)

    def clear(self) -> None:
        """Сбрасывает рабочую область (закрытие репозитория или ошибка открытия)."""
        self._data = None
        self._commits_by_hash = {}
        self._selected_commit_hash = None
        self._selected_file = None
        self._history_loading = False
        self.set_mode('history')
        self.details_panel.hide()
        self._set_branch_drawer(False, animate=False)
        self.top_bar.clear()
        self.graph_view.clear()
        self.history_notice.hide()
        self.branches_panel.clear()
        self.details_panel.clear()
        self.details_panel.set_search_enabled(False)
        self.changes_panel.clear()
        self._sync_operation_navigation()
        self.changes_panel.message_edit.clear()

    @property
    def selected_commit_hash(self) -> str | None:
        """Hash выбранного в графе коммита или ``None``."""
        return self._selected_commit_hash

    @property
    def selected_file(self) -> FileChange | None:
        """Файл, выбранный в списке изменённых файлов."""
        return self._selected_file

    @property
    def workspace_data(self) -> WorkspaceData | None:
        return self._data

    def panel_state(self) -> tuple[QByteArray, QByteArray]:
        """Состояние сплиттеров для ``QSettings``: ``(main, body)``."""
        return QByteArray(b"ux-v1"), QByteArray(b"ux-v1:") + self.changes_panel.columns.saveState()

    def restore_panel_state(self, *, main_state, body_state):
        if main_state == QByteArray(b"ux-v1") and body_state and body_state.startsWith(b"ux-v1:"):
            return self.changes_panel.columns.restoreState(body_state.mid(6))
        return False

    def clear_file_selection(self) -> None:
        """Снимает выбор файла коммита (закрытие панели diff или смена коммита)."""
        self._selected_file = None
        self.details_panel.clear_file_selection()

    def set_compare_base(self, commit_hash: str) -> None:
        """Показывает точку A в TopBar и делает её известной графу."""
        self.top_bar.set_compare_base(commit_hash)
        self.graph_view.set_compare_base(commit_hash)

    def clear_compare_base(self) -> None:
        """Убирает точку A из TopBar и контекстного меню графа."""
        self.top_bar.clear_compare_base()
        self.graph_view.set_compare_base(None)

    def _on_commit_selected(self, commit_hash: str) -> None:
        self._selected_commit_hash = commit_hash
        self._selected_file = None
        commit = self._commits_by_hash.get(commit_hash)
        self.branches_panel.set_selected_commit(commit)
        if commit is None:
            self.details_panel.clear()
        else:
            self.details_panel.show_commit(commit)
        self.details_panel.setVisible(commit is not None)
        if commit is not None:
            self._place_drawers()
            self.details_panel.raise_()
        self.commit_selected.emit(commit_hash)

    def _on_tag_selected(self, full_ref: str) -> None:
        """Синхронизирует выбор тега на графе с секцией «Теги» левой панели."""
        self.branches_panel.select_tag_ref(full_ref)

    def _on_file_selected(self, file_change: FileChange) -> None:
        commit_hash = self._selected_commit_hash
        if commit_hash is None:
            return
        self._selected_file = file_change
        self.file_selected.emit(commit_hash, file_change)

    def _on_file_history_requested(self, file_change: FileChange) -> None:
        """Пересылает запрос истории файла вместе с текущим коммитом."""
        commit_hash = self._selected_commit_hash
        if commit_hash is None:
            return
        self.file_history_requested.emit(commit_hash, file_change)

    def _update_history_notice(self) -> None:
        """Показывает уведомление, только если история обрезана лимитом."""
        data = self._data
        if data is None or not data.has_more_history:
            self.history_notice.hide()
            return
        if self._history_loading:
            self.history_notice.show_loading()
        else:
            self.history_notice.show_truncated(len(data.commits))

    def _update_top_bar_tracking(self, data: WorkspaceData) -> None:
        """Ahead/Behind текущей ветки в верхней панели (FR-BRANCH-11).

        Показывается только для обычной локальной ветки: при detached HEAD и
        unborn-ветке отдельной строки нет (состояние HEAD уже описано в
        ``branch_label``). Для не текущих веток данные остаются в подсказках
        списка веток.
        """
        current = next(
            (
                branch
                for branch in data.branches
                if branch.is_current and not branch.is_remote
            ),
            None,
        )
        if (
            current is None
            or data.repository.is_detached
            or data.repository.is_unborn
        ):
            self.top_bar.clear_branch_tracking()
            return
        if current.upstream is None:
            self.top_bar.set_branch_tracking(upstream=None, status=None)
            return
        self.top_bar.set_branch_tracking(
            upstream=current.upstream,
            status=data.tracking_statuses.get(current.name),
            upstream_exists=current.name in data.tracking_statuses,
        )

    # --- кнопки возврата свернутых панелей ---

    def set_operation_state(self, state) -> None:
        self.changes_panel.set_operation_state(state)
        self._sync_operation_navigation()

    def _sync_operation_navigation(self) -> None:
        # The same operation view remains accessible while reading history.
        source = self.changes_panel.operation_button
        self.operation_button.setText(source.text())
        self.operation_button.setEnabled(source.isEnabled())
        self.operation_button.setVisible(
            self.mode_stack.currentIndex() == 0 and self.changes_panel.operation_state is not None
        )

    def set_mode(self, mode):
        history = mode == "history"
        was_history = self.mode_stack.currentIndex() == 0
        if not history and was_history:
            self._history_view = self.graph_view.capture_camera()
        self.mode_stack.setCurrentIndex(0 if history else 1)
        self.history_button.setChecked(history)
        self.changes_button.setChecked(not history)
        self.branch_button.setVisible(history)
        self.details_panel.search_button.setVisible(history)
        self._sync_operation_navigation()
        if history and not was_history and getattr(self,'_history_view',None):
            self.layout().activate()
            self.graph_view.restore_camera(self._history_view)
        if history:
            self._history_view = None

    def _toggle_branches(self):
        self._set_branch_drawer(not self._branch_open)

    def _set_branch_drawer(self, opened: bool, *, animate=True):
        """One target and one progress value; reversing never jumps a drawer."""
        progress = self._branch_slide
        self._branch_animation.stop()
        self._branch_open = opened
        self.branch_button.setChecked(opened)
        self.branch_button.setToolTip(tr('Скрыть ветки и теги') if opened else tr('Показать ветки и теги'))
        self.branches_panel.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not opened)
        if opened:
            if self.graph_area.width() < 760:
                self.details_panel.hide()
            self.branches_panel.show()
            self.branches_panel.raise_()
            self.branch_button.raise_()
        else:
            focus = self.focusWidget()
            if focus is not None and self.branches_panel.isAncestorOf(focus):
                self.branch_button.setFocus(Qt.FocusReason.OtherFocusReason)

        target = float(opened)
        self._position_branch_drawer()
        if not animate or not self.graph_area.isVisible() or abs(target-progress) < .001:
            self._slide_branch_drawer(target)
            self._finish_branch_slide()
            return
        # QVariantAnimation setters can recompute an old time value. Block
        # those intermediate signals while replacing the endpoints.
        self._branch_animation.blockSignals(True)
        self._branch_animation.setDuration(max(45, round(210*abs(target-progress))))
        self._branch_animation.setStartValue(progress)
        self._branch_animation.setEndValue(target)
        self._branch_animation.setCurrentTime(0)
        self._branch_animation.blockSignals(False)
        self._slide_branch_drawer(progress)
        self._branch_animation.start()
        if opened:
            self.branches_panel.filter_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def _slide_branch_drawer(self, value):
        self._branch_slide = float(value)
        self._position_branch_drawer()

    def _finish_branch_slide(self):
        self._slide_branch_drawer(float(self._branch_open))
        if not self._branch_open:
            # Closed means no hit-test/focus surface, not merely an empty clip.
            self.branches_panel.hide()

    def _settle_branch_drawer(self):
        self._branch_animation.stop()
        self._finish_branch_slide()

    def _position_branch_drawer(self):
        r = self.graph_view.geometry().adjusted(7,7,-7,-7)
        if r.width() <= 0 or r.height() <= 0:
            return
        self.branch_button.move(r.left(), r.top())
        self.branch_button.raise_()
        top = self.branch_button.geometry().bottom()+7
        width = min(286, r.width())
        height = max(1, r.bottom()-top+1-45)
        # Entirely outside the parent's clip at progress zero; open position
        # and visible graph geometry are independent of every animation tick.
        x = round(-width+(width+r.left())*self._branch_slide)
        self.branches_panel.setGeometry(x, top, width, height)

    def _place_drawers(self):
        r = self.graph_area.rect().adjusted(7,7,-7,-7)
        if r.width() <= 0 or r.height() <= 0:
            return
        self._position_branch_drawer()
        expanded = self.details_panel.expanded
        width = min(r.width(), 354 if expanded else 256)
        height = min(r.height(), r.height()-6 if expanded else self.details_panel.sizeHint().height())
        self.details_panel.setGeometry(r.right()-width+1,r.top(),width,max(1,height))
        if r.width() < 745 and not self.details_panel.isHidden() and self._branch_open:
            self._set_branch_drawer(False, animate=False)

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.graph_area or watched is self.graph_view:
            if event.type() == QEvent.Type.Resize:
                self._place_drawers()
            elif watched is self.graph_area and event.type() == QEvent.Type.Hide:
                self._settle_branch_drawer()
            elif watched is self.graph_area and event.type() == QEvent.Type.Show:
                self._place_drawers()
        return super().eventFilter(watched,event)

    def refresh_appearance(self):
        pm = QPixmap(20,20)
        pm.fill(Qt.GlobalColor.transparent)
        qp = QPainter(pm)
        qp.setRenderHint(QPainter.RenderHint.Antialiasing)
        qp.setPen(QPen(QColor(colors()["text"]), 1.8))
        qp.drawEllipse(3,3,10,10)
        qp.drawLine(12,12,17,17)
        qp.end()
        self.details_panel.search_button.setIcon(QIcon(pm))
