"""One application window with independent, owner-bound repository panes."""
from git_visualizer.localization import tr

from pathlib import Path
from os.path import normcase
from collections.abc import Callable

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QMainWindow, QMessageBox,
    QPushButton, QSizePolicy, QStackedWidget, QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from git_visualizer.application.errors import (
    BareRepositoryNotSupportedError, NotAGitRepositoryError, PathDoesNotExistError,
    PathIsNotDirectoryError, UnsafeRepositoryError,
)
from git_visualizer.application.services.drop_paths import DroppedPathError
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.presentation.windows.repository_drop import (
    DropBatch, DropProgress, RepositoryDropFilter,
)
from git_visualizer.domain.models.repository_location import OpenedRepository
from git_visualizer.domain.models.favorite_repository import (
    FavoriteRepository, FavoriteMutation, MAX_FAVORITE_REPOSITORIES,
)
from git_visualizer.domain.models.git_journal import GitCommandJournal
from git_visualizer.presentation.dialogs.git_journal_dialog import GitJournalDialog
from git_visualizer.presentation.dialogs.repository_chooser import RepositoryChooser
from git_visualizer.presentation.controllers.repository_controller import RepositoryController
from git_visualizer.presentation.settings import AppSettings, normalize_path_key
from git_visualizer.presentation.error_texts import user_message
from git_visualizer.presentation.windows.main_window import MainWindow as RepositoryPane
from git_visualizer.presentation.windows.action_registry import ActionRegistry
from git_visualizer.presentation.widgets.action_menu import ActionMenu
from git_visualizer.presentation.widgets.window_chrome import WindowChrome, enable_native_frame, native_frame_event
from git_visualizer.presentation.widgets.repository_tab_bar import RepositoryTabBar
from git_visualizer.presentation.workers.task_runner import TaskRunner
from git_visualizer.presentation.workers.auto_refresh import LocalRefreshCoordinator
from git_visualizer.presentation.workers.auto_fetch import AutoFetchCoordinator


MAX_OPEN_TABS = 12


class TabbedMainWindow(QMainWindow):
    """The visible window. Each pane owns the existing full workspace and controller.

    Panes are child widgets, not separate top-level application windows. A
    candidate is checked before a pane is added or an existing pane is selected.
    Workers never change the selected pane; a retired pane retains its
    controller until pending readers have finished and stale deliveries are
    dropped by that controller's generation guards.
    """

    def __init__(
        self, controller_factory: Callable[[], RepositoryController],
        settings: AppSettings, runner: TaskRunner,
        journal: GitCommandJournal | None = None,
    ):
        super().__init__()
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.FramelessWindowHint |
                            Qt.WindowType.WindowSystemMenuHint | Qt.WindowType.WindowMinMaxButtonsHint)
        self._chrome_hwnd = None
        self._factory = controller_factory
        self._settings = settings
        self.runner = runner
        self.git_journal = journal if journal is not None else GitCommandJournal()
        self._journal_dialog = None
        self._favorite_unavailable = {}
        self._favorite_revision = 0
        self._favorite_scan = None
        self._tabs: list[RepositoryPane] = []
        self._start_pane: RepositoryPane | None = None
        self._active: RepositoryPane | None = None
        self._retired: list[RepositoryPane] = []
        self._pending_closes: set[RepositoryPane] = set()
        self._pending_open = False
        self._pending_repository_open = False
        self._deferred_first_drop = None
        self._drop_progress: DropProgress | None = None
        self._drop_feedback = ""
        self._choosing_repository = False
        self._repository_chooser: RepositoryChooser | None = None
        self._closing_requested = False
        self._accepted_close = False
        self._probe = controller_factory()
        if self._probe.parent() is None:
            self._probe.setParent(self)
        self.setWindowTitle("Git Visualizer")
        self.resize(1280, 800)
        if settings.window_geometry() is not None:
            self.restoreGeometry(settings.window_geometry())

        central = QWidget(self)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.tab_row = QWidget(central)
        self.tab_row.setObjectName("repository_tab_row")
        row = QHBoxLayout(self.tab_row)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(3)
        self.tab_bar = RepositoryTabBar(self.tab_row)
        self.tab_bar.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.plus_button = QPushButton("+", self.tab_row)
        self.plus_button.setObjectName("add_repository_tab")
        self.plus_button.setAccessibleName(tr('Открыть репозиторий'))
        self.plus_button.setToolTip(tr('Открыть репозиторий'))
        self.plus_button.setFixedSize(34, 30)
        self.actions_button=QToolButton(self.tab_row)
        self.actions_button.setObjectName("global_actions_button")
        self.actions_button.setText("⋯")
        self.actions_button.setAccessibleName(tr('Все действия'))
        self.actions_button.setToolTip(tr('Все действия приложения'))
        self.actions_button.setFixedSize(34,28)
        self.actions_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.actions_button.setStyleSheet("QToolButton {font-size: 19px; padding: 2px;} QToolButton::menu-indicator {image:none;width:0;}")
        row.addWidget(self.actions_button)
        row.addWidget(self.tab_bar)
        row.addWidget(self.plus_button)
        row.addStretch(1)
        self._tab_chrome = WindowChrome(self,self.tab_row)
        row.addWidget(self._tab_chrome)
        layout.addWidget(self.tab_row)
        self.pages = QStackedWidget(central)
        self.pages.setObjectName("repository_tab_pages")
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(central)
        self._start_chrome = WindowChrome(self,central)
        self.tab_bar.currentChanged.connect(self._activate)
        self.tab_bar.tabCloseRequested.connect(self.request_close_tab)
        self.tab_bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tab_bar.customContextMenuRequested.connect(self._tab_context_menu)
        self.plus_button.clicked.connect(self.choose_repository)
        self._cleanup_timer = QTimer(self)
        self._cleanup_timer.setInterval(100)
        self._cleanup_timer.timeout.connect(self._collect_retired)
        self.refresh_coordinator = LocalRefreshCoordinator(self, settings.auto_refresh_enabled())
        self.auto_fetch_coordinator = AutoFetchCoordinator(self, settings)
        self.action_registry = ActionRegistry(self)
        self.actions_button.setMenu(self.action_registry.menu)
        self.actions = self.action_registry.actions
        self.tab_bar.setToolTip(tr('Переключение вкладок (Ctrl+Tab / Ctrl+Shift+Tab)'))
        self.plus_button.setToolTip(tr('Открыть репозиторий (Ctrl+O)'))
        self.repository_drop_filter = RepositoryDropFilter(self)
        self.repository_drop_filter.watch(self.tab_row, self.tab_bar)
        self._show_start()

    def toggle_maximized(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _position_start_chrome(self):
        if hasattr(self,"_start_chrome") and self.centralWidget() is not None:
            self._start_chrome.move(max(4,self.centralWidget().width()-self._start_chrome.width()-4),0)
            self._start_chrome.raise_()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self._position_start_chrome()

    def showEvent(self,event):
        super().showEvent(event)
        enable_native_frame(self)
        self._position_start_chrome()

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()==QEvent.Type.WindowStateChange and hasattr(self,"_start_chrome"):
            self._start_chrome.refresh_appearance()
            self._tab_chrome.refresh_appearance()
            self._position_start_chrome()

    def nativeEvent(self,event_type,message):
        result = native_frame_event(self,message)
        return result if result is not None else super().nativeEvent(event_type,message)

    def chrome_draggable_at(self,point):
        if not hasattr(self,"_start_chrome") or self.centralWidget() is None:
            return False
        central = self.centralWidget()
        pos=central.mapFrom(self,point)
        if self.tab_row.isVisible():
            row_pos=self.tab_row.mapFrom(central,pos)
            if not self.tab_row.rect().contains(row_pos):
                return False
            child=self.tab_row.childAt(row_pos)
            if child is None:
                return True
            if child is self.tab_bar:
                bar_pos=self.tab_bar.mapFrom(self.tab_row,row_pos)
                return self.tab_bar.tabAt(bar_pos)<0 and self.tab_bar.childAt(bar_pos) is None
            return False
        # No reserved title strip: the free margin above the launcher's
        # existing header is a drag region. Controls occupy the upper right.
        return 0<=pos.y()<32 and not self._start_chrome.geometry().contains(pos)

    @property
    def drop_in_progress(self) -> bool:
        return self._drop_progress is not None

    def can_drop_repositories(self) -> bool:
        return self.can_choose_repository() and QApplication.activeModalWidget() is None

    def _open_problem(self, message: str):
        # A mixed drop has one aggregate popup at the end, not one per path.
        if not self.drop_in_progress and not self._closing_requested and self._active is not None:
            self._active.action_problem(message, title=tr('Не удалось открыть репозиторий'))

    def show_drop_feedback(self, message: str, *, persistent=False, problem=False) -> None:
        if persistent:
            self._drop_feedback = message
        bar = self.statusBar()
        bar.showMessage(message)
        bar.setToolTip(message)
        if problem and self._active is not None and not self._closing_requested:
            self._active.action_problem(message, title=tr('Не все каталоги открыты'))

    def restore_drop_feedback(self):
        bar = self.statusBar()
        bar.showMessage(self._drop_feedback)
        bar.setToolTip(self._drop_feedback)

    def begin_drop(self, batch: DropBatch) -> bool:
        if not batch.allowed or not self.can_drop_repositories():
            return False
        progress = DropProgress(batch, self._active)
        self._drop_progress = progress
        self._sync_open_controls()
        self.show_drop_feedback(tr('Открытие каталогов по очереди…'), persistent=True)
        QTimer.singleShot(0, lambda: self._advance_drop(progress))
        return True

    def _advance_drop(self, progress: DropProgress) -> None:
        if self._drop_progress is not progress or self._closing_requested:
            return
        if QApplication.activeModalWidget() is not None:
            QTimer.singleShot(100, lambda: self._advance_drop(progress))
            return
        path = progress.take_next()
        if path is None:
            self._drop_progress = None
            candidates = [progress.initial_pane, *progress.successful_panes]
            last = next((p for p in reversed(candidates) if p in self._tabs), None)
            if last is not None:
                self._select(self._tabs.index(last))
            self._sync_open_controls()
            self.show_drop_feedback(progress.summary(), persistent=True, problem=bool(progress.failures))
            return
        if not self.request_open(path, drop=progress):
            self._record_drop(progress, None, tr('открытие сейчас недоступно'), False)

    def _record_drop(self, progress, pane, reason, duplicate):
        if self._drop_progress is not progress or self._closing_requested:
            return
        if pane is not None:
            progress.successful_panes.append(pane)
            if duplicate:
                progress.existing += 1
            else:
                progress.opened += 1
        else:
            progress.failures[reason or tr('не удалось открыть')] += 1
        # TaskRunner releases the preceding probe key after its succeeded /
        # failed signal returns. Never recursively start a second probe here.
        QTimer.singleShot(0, lambda: self._advance_drop(progress))

    def current_journal_tab_key(self):
        pane = self._active
        if pane not in self._tabs or pane.controller.repository is None:
            return None
        scope = pane.controller.task_scope
        return scope.journal_tab_key if scope is not None else None

    def open_git_journal(self):
        if self._closing_requested:
            return
        if self._journal_dialog is None:
            self._journal_dialog = GitJournalDialog(self.git_journal, self.current_journal_tab_key, self)
        if self._journal_dialog.isVisible():
            self._journal_dialog.refresh()
        self._journal_dialog.show()
        self._journal_dialog.raise_()
        self._journal_dialog.activateWindow()

    def _refresh_journal_context(self):
        if self._journal_dialog is not None and self._journal_dialog.isVisible():
            self._journal_dialog.refresh()

    def request_local_refresh(self, pane, fallback=None):
        return self.refresh_coordinator.manual(pane, fallback)

    @property
    def panes(self) -> tuple[RepositoryPane, ...]:
        return tuple(self._tabs)

    @property
    def active_pane(self) -> RepositoryPane:
        return self._active

    @property
    def controller(self) -> RepositoryController:
        return self.active_pane.controller

    @property
    def workspace_page(self):
        return self.active_pane.workspace_page

    @property
    def start_screen(self):
        return self._get_start().start_screen

    @property
    def tab_count(self) -> int:
        return len(self._tabs)

    def is_interactive(self, pane: RepositoryPane) -> bool:
        # A user-initiated Init/Clone on the not-yet-promoted start owner may
        # need its own confirmation or result, even if a tab remains visible.
        return pane is self._active or (
            pane is self._start_pane and any(
                n in {"init-repository", "clone-repository"}
                for n in pane.controller.active_task_names()
            )
        )

    def mark_attention(self, pane: RepositoryPane) -> None:
        if pane not in self._tabs or pane is self._active:
            return
        i = self._tabs.index(pane)
        repository = pane.controller.repository
        if repository:
            self.tab_bar.setTabText(i, repository.name + " •")
            self.tab_bar.setTabToolTip(i, tr('{0}\nЕсть результат фоновой задачи', repository.path))

    def sync_recents(self) -> None:
        paths = self._settings.recent_repositories()
        for pane in [*self._tabs, self._start_pane]:
            if pane is not None:
                pane.start_screen.set_recent_repositories(paths)
        if self._repository_chooser is not None:
            self._repository_chooser.set_recent_repositories(paths)

    def sync_favorites(self, *, check=False) -> None:
        entries = self._settings.favorite_repositories()
        self._favorite_unavailable = {entry: reason for entry, reason in self._favorite_unavailable.items() if entry in entries}
        for pane in [*self._tabs, self._start_pane]:
            if pane is not None:
                pane.start_screen.set_favorite_repositories(entries, self._favorite_unavailable)
        if self._repository_chooser is not None:
            self._repository_chooser.set_favorite_repositories(entries,self._favorite_unavailable)
        self.action_registry.sync()
        if (check and entries and self._active is self._start_pane and not self._closing_requested
                and self._favorite_scan is None):
            scan = (entries, self._favorite_revision)
            self._favorite_scan = scan
            def checked(results):
                if self._favorite_scan != scan:
                    return
                self._favorite_scan = None
                if self._closing_requested:
                    return
                current = self._settings.favorite_repositories()
                if scan[1] == self._favorite_revision:
                    for entry, reason in results:
                        if entry in current:
                            if reason:
                                self._favorite_unavailable[entry] = reason
                            else:
                                self._favorite_unavailable.pop(entry, None)
                self.sync_favorites(check=current != entries)
            def failed(_failure):
                checked(tuple((entry, tr('Не удалось проверить сохранённую идентичность.')) for entry in entries))
            if not self._probe.check_favorite_locations(entries, on_checked=checked, on_failed=failed):
                self._favorite_scan = None

    def _mark_favorite_unavailable(self, entry, reason, *, notify=False):
        if entry in self._settings.favorite_repositories():
            self._favorite_unavailable[entry] = reason
            self._favorite_revision += 1
            self.sync_favorites()
        if self._active is not None:
            self._active.statusBar().showMessage(tr('Избранное недоступно: ') + reason)
            if notify:
                self._active._show_notice(tr('Избранное недоступно'), reason + chr(10) + tr('Запись оставлена в избранном. Можно убрать её или повторно открыть после восстановления папки; новый объект потребует подтверждения.'))

    def remove_favorite(self, entry: FavoriteRepository) -> None:
        if self._settings.remove_favorite(entry) is FavoriteMutation.REMOVED:
            self._settings.sync()
            self._favorite_revision += 1
            self.sync_favorites()
            if self._active is not None:
                self._active.statusBar().showMessage(tr('Запись убрана из избранного. Файлы не изменены.'))

    def can_toggle_favorite(self, pane) -> bool:
        return (pane in self._tabs and pane.controller.location is not None
                and not self._closing_requested and pane not in self._pending_closes)

    def favorite_action_text(self, pane) -> str:
        location = pane.controller.location if pane is not None else None
        if location is not None and self._settings.favorite_for_location(location) is not None:
            return tr('Убрать из избранного')
        return tr('Добавить в избранное')

    def _confirm_new_favorite(self, previous, location) -> bool:
        return self._confirm(tr('Подтвердить новый объект'),
            tr('Сохранённая рабочая копия больше не подтверждается: {0}', previous.path) + chr(10)*2 +
            tr('Новый объект: {0}', location.worktree.path) + chr(10) +
            tr('Заменить запись избранного на эту рабочую копию? Прежнее состояние не будет перенесено.'))

    def _replace_confirmed_favorite(self, previous, location) -> bool:
        if not self._probe.verify_opened_directories(location):
            self._mark_favorite_unavailable(previous, tr('Папка или Git-каталог изменились после проверки.'), notify=True)
            return False
        result = self._settings.replace_favorite(previous, location)
        if result is not FavoriteMutation.REPLACED:
            self._mark_favorite_unavailable(previous, tr('Запись избранного изменилась или новый путь неоднозначен.'), notify=True)
            return False
        if not previous.matches(location):
            # Old visual state is path-keyed in settings; explicitly discard
            # it for a confirmed different object before the new pane opens.
            self._settings.set_graph_view_state(previous.path, None)
            self._settings.set_graph_view_state(str(location.worktree.path), None)
        self._settings.sync()
        self._favorite_revision += 1
        self.sync_favorites()
        return True

    def toggle_favorite(self, pane) -> None:
        if not self.can_toggle_favorite(pane):
            return
        location = pane.controller.location
        existing = self._settings.favorite_for_location(location)
        if existing is not None:
            self.remove_favorite(existing)
            return
        self._add_verified_favorite(location, pane.controller.verify_opened_directories)

    def request_add_recent_favorite(self, owner, path: str, *, chooser=None) -> bool:
        """Pin a verified Recent from the launcher or its modal chooser; never adopt."""
        def owner_current():
            if self._closing_requested or owner is not self._active:
                return False
            if chooser is None:
                return owner is self._start_pane
            return (chooser is self._repository_chooser and self._choosing_repository
                    and chooser.isVisible() and owner in self._tabs and owner not in self._pending_closes)

        if not owner_current() or path not in self._settings.recent_repositories():
            return False
        modal = QApplication.activeModalWidget()
        if chooser is None:
            allowed = self.can_choose_repository() and modal is None
        else:
            allowed = (modal is chooser and not self._pending_open and not self.drop_in_progress
                       and not self._waiting_for_first_workspace())
        if not allowed:
            owner.action_problem(tr('Дождитесь окончания операции и повторите.'))
            return False
        if self._settings.favorite_for_path(path) is not None:
            # The displayed empty star was stale; don't remove an existing pin.
            self.sync_favorites()
            return False
        self._pending_open = True
        self._sync_open_controls()

        def deliver(result, *, failed=False):
            self._finish_open()
            if not owner_current():
                return
            if path not in self._settings.recent_repositories():
                return
            if failed:
                owner.action_problem(user_message(result.exception),title=tr('Не удалось добавить в избранное'))
                return
            location = result.location
            if normalize_path_key(str(location.worktree.path)) != normalize_path_key(path):
                owner.action_problem(tr('Сохранённая папка больше не является корнем этой рабочей копии.'),
                                     title=tr('Не удалось добавить в избранное'))
                return
            self._add_verified_favorite(location, self._probe.verify_opened_directories)

        # The same read-only candidate proof as opening a repository. Never
        # call _candidate_ready, load workspace/history, or offer Init here.
        if not self._probe.probe_repository(path,on_opened=deliver,on_failed=lambda failure: deliver(failure,failed=True)):
            self._finish_open()
            owner.action_problem(tr('Репозиторий пока нельзя проверить. Повторите после окончания операции.'))
            return False
        return True

    def _add_verified_favorite(self, location, verify) -> None:
        if not verify(location):
            self._active.action_problem(tr('Нельзя добавить в избранное: фактическая рабочая копия изменилась.'))
            return
        result = self._settings.add_favorite(location)
        if result is FavoriteMutation.CONFLICT:
            previous = self._settings.favorite_conflict(location)
            if previous is not None and self._confirm_new_favorite(previous, location):
                self._replace_confirmed_favorite(previous, location)
            return
        if result is FavoriteMutation.LIMIT:
            self._active.action_problem(tr('Достигнут лимит избранного: {0}. Сначала уберите одну запись.', MAX_FAVORITE_REPOSITORIES))
            return
        if result is FavoriteMutation.EXISTS:
            self.sync_favorites()
            return
        if result is FavoriteMutation.ADDED:
            self._settings.sync()
            self._favorite_revision += 1
            self.sync_favorites()
            self._active.statusBar().showMessage(tr('Репозиторий добавлен в избранное.'))

    def _tab_context_menu(self, pos):
        index = self.tab_bar.tabAt(pos)
        if index < 0 and self.tab_bar.hasFocus():
            index = self.tab_bar.currentIndex()
        if not 0 <= index < len(self._tabs):
            return
        pane = self._tabs[index]
        menu = ActionMenu(self.tab_bar)
        action = menu.command(self.favorite_action_text(pane), glyph="star")
        action.setEnabled(self.can_toggle_favorite(pane))
        action.triggered.connect(lambda: self.toggle_favorite(pane))
        menu.exec(self.tab_bar.mapToGlobal(pos))

    def apply_status_message_visibility(self, visible: bool) -> None:
        for pane in [*self._tabs, self._start_pane]:
            if pane is not None:
                pane.statusBar().set_routine_visible(visible)
                pane.workspace_page.changes_panel.set_routine_visible(visible)

    def apply_history_limit(self, limit: int) -> None:
        for pane in [*self._tabs, self._start_pane]:
            if pane is not None:
                pane.controller.set_history_limit(limit)

    def _new_pane(self, *, check_git: bool) -> RepositoryPane:
        pane = RepositoryPane(
            self._factory(), self._settings, self.pages,
            tab_host=self, check_git=check_git,
        )
        self.pages.addWidget(pane)
        self.action_registry.configure_pane(pane)
        self.repository_drop_filter.watch(pane.start_screen, pane.workspace_page, pane.workspace_page.top_bar)
        pane.start_screen.set_favorite_repositories(self._settings.favorite_repositories(), self._favorite_unavailable)
        pane.controller.repository_opened.connect(
            lambda _repo, owner=pane: self._register_opened(owner)
        )
        pane.controller.repository_initialized.connect(
            lambda _repo, owner=pane: self._register_opened(owner)
        )
        pane.initial_workspace_ready.connect(lambda owner=pane: self._register_opened(owner))
        pane.initial_workspace_failed.connect(lambda owner=pane: self._initial_workspace_failed(owner))
        return pane

    def _get_start(self) -> RepositoryPane:
        if self._start_pane is None:
            self._start_pane = self._new_pane(check_git=True)
        return self._start_pane

    def _show_start(self) -> None:
        pane = self._get_start()
        previous = self._active
        if previous is not None and previous is not pane:
            previous.deactivate_tab()
        self._active = pane
        self.pages.setCurrentWidget(pane)
        self.tab_row.hide()
        self._start_chrome.show()
        self._position_start_chrome()
        self.setWindowTitle("Git Visualizer")
        self.sync_recents()
        self.sync_favorites(check=True)
        pane.activate_tab()
        self.refresh_coordinator.activate(None)
        self.auto_fetch_coordinator.activate(None)
        self.action_registry.sync()
        self._refresh_journal_context()
        if self.drop_in_progress:
            self._sync_open_controls()

    def is_first_start_owner(self, pane) -> bool:
        return not self._tabs and pane is self._start_pane and pane is self._active and not self._closing_requested

    def _waiting_for_first_workspace(self) -> bool:
        return self._start_pane is not None and self._start_pane.initial_workspace_waiting

    def can_choose_repository(self) -> bool:
        if self._waiting_for_first_workspace() or self._pending_open or self.drop_in_progress or self._choosing_repository or self._closing_requested or self._active is None:
            return False
        if self._start_pane and self._start_pane.controller.write_in_progress:
            return False
        button = self.plus_button if self._active in self._tabs else self._active.start_screen.open_button
        return button.isEnabled()

    def choose_repository(self) -> None:
        if not self.can_choose_repository() or QApplication.activeModalWidget() is not None:
            return
        owner = self._active
        self._choosing_repository = True
        self.action_registry.sync()
        choice = None
        try:
            if owner in self._tabs:
                # The modal picker is only a view of saved records, not an
                # opening or a new tab. Do not scan favorites or run Git here.
                dialog = RepositoryChooser(owner)
                self._repository_chooser = dialog
                dialog.set_recent_repositories(self._settings.recent_repositories())
                dialog.set_favorite_repositories(self._settings.favorite_repositories(),self._favorite_unavailable)
                dialog.favorite_add_requested.connect(
                    lambda path: self.request_add_recent_favorite(owner,path,chooser=dialog))
                dialog.favorite_remove_requested.connect(self.remove_favorite)
                dialog.recent_remove_requested.connect(owner._forget_recent_repository)
                try:
                    if dialog.exec() != RepositoryChooser.DialogCode.Accepted:
                        return
                    choice = dialog.choice
                finally:
                    self._repository_chooser = None
                    dialog.deleteLater()
                if choice is None or self._closing_requested or self._active is not owner:
                    return

            if choice is None or choice[0] == "browse":
                path = QFileDialog.getExistingDirectory(
                    self, tr('Выберите папку Git-репозитория'), str(Path.home())
                )
                choice = ("path",path) if path else None
        finally:
            self._choosing_repository = False
            self.action_registry.sync()
        if choice is None or self._closing_requested or self._active is not owner:
            return
        if choice[0] == "favorite":
            self.request_open_favorite(choice[1])
        elif choice[0] == "recent":
            if choice[1] not in self._settings.recent_repositories():
                self._open_problem(tr('Этой записи больше нет в недавних. Выберите актуальную запись.'))
                return
            owner._open_recent_repository(choice[1])
        else:
            self.request_open(choice[1])

    def request_open_favorite(self, entry: FavoriteRepository) -> bool:
        if entry not in self._settings.favorite_repositories():
            self._open_problem(tr('Этой записи больше нет в избранном. Выберите актуальную запись.'))
            self.sync_favorites()
            return False
        if not entry.openable_path:
            self._mark_favorite_unavailable(entry, tr('Сохранённый путь неоднозначен.'), notify=True)
            return False
        return self.request_open(entry.path, favorite=entry)

    def can_remove_worktree(self, location):
        if self._pending_open or self.drop_in_progress or self._closing_requested:
            return False
        for pane in self._tabs:
            other = pane.controller.location
            if other and (other.worktree.key == location.worktree.key
                          or other.worktree.path == location.worktree.path):
                return False
        return True

    def invalidate_worktree_views(self, source_pane):
        source = source_pane.controller.location
        if source is None:
            return
        for pane in self._tabs:
            other = pane.controller.location
            if (pane is not source_pane and other and other.common_dir.key == source.common_dir.key
                    and pane._worktrees_dialog is not None):
                pane._worktrees_dialog.deactivate()

    def submodule_checkout_finished(self, source_pane, child, *, projected, confirmed):
        # The module dialog has its exact fresh parent index/tree and child HEAD.
        # Do not broaden automatic status to any gitlink or inspect siblings.
        # A separate open child tab can use the established guarded reader.
        source = source_pane.controller.location
        if source_pane in self._tabs and not self._closing_requested:
            panel = source_pane.workspace_page.changes_panel
            if confirmed:
                panel.status_label.setText(
                    tr('Выбранный gitlink обновлён; остальные строки — последний снимок.')
                    if projected else tr('Подмодуль обновлён. Полный список изменений требует ручного обновления.'))
            else:
                panel.status_label.setText(tr('Результат подмодуля не подтверждён. Перечитайте состояние вручную.'))
        for pane in self._tabs:
            other = pane.controller.location
            if other is None:
                continue
            if (source is not None and pane is not source_pane
                    and other.common_dir.key == source.common_dir.key
                    and pane._submodules_dialog is not None):
                pane._submodules_dialog.deactivate()
            if other == child:
                controller = pane.controller
                session = controller._session
                def reread(p=pane, c=controller, s=session, location=other):
                    if (not self._closing_requested and p in self._tabs and c._session == s and c.location == location):
                        if not c.request_local_refresh(None,
                            lambda: p in self._tabs and c._session == s and c.location == location,
                            lambda: None):
                            p.workspace_page.changes_panel.status_label.setText(
                                tr('Подмодуль изменён. Безопасное перечитывание пока недоступно; обновите вручную.'))
                QTimer.singleShot(0, reread)

    def invalidate_common_config_views(self, source_pane, location):
        # The common config belongs to every linked tree. Retire only affected
        # review evidence, not independent file drafts or Identity values.
        for pane in self._tabs:
            other = pane.controller.location
            if other is None or other.common_dir.key != location.common_dir.key:
                continue
            if pane is not source_pane and pane._git_config_dialog is not None:
                pane._git_config_dialog.deactivate()
            if pane._worktrees_dialog is not None:
                pane._worktrees_dialog.deactivate()
            if pane._submodules_dialog is not None:
                pane._submodules_dialog.deactivate()
            if pane._lfs_dialog is not None:
                pane._lfs_dialog.invalidate()
            if pane is not source_pane:
                pane.statusBar().showMessage(tr('Общий Git Config перечитается при следующем открытии окна.'))

    def request_open(
        self, path: str, *, favorite: FavoriteRepository | None = None,
        drop: DropProgress | None = None, expected_location=None, origin_guard=None,
    ) -> bool:
        """Shared opening entry for picker, favorites, recents and queued drop."""
        if self._waiting_for_first_workspace() or self._pending_open or self._closing_requested or self._drop_progress is not drop:
            self._open_problem(tr('Дождитесь завершения предыдущего открытия и повторите.'))
            return False
        if self._start_pane and self._start_pane.controller.write_in_progress:
            self._open_problem(tr('Дождитесь открытия создаваемого репозитория.'))
            return False
        # An explicitly saved path must not bypass its identity guard by
        # being opened from Recents or the normal folder picker instead.
        favorite = favorite or self._settings.favorite_for_path(path)
        self._pending_open = True
        self._pending_repository_open = True
        self._sync_open_controls()
        self._active.statusBar().showMessage(tr('Проверка репозитория: {0}…', path))

        def deliver(result, *, failed=False):
            if self._closing_requested:
                self._finish_open()
                return
            # Modal close/operation confirmations belong to their original pane.
            # Do not adopt or select a different pane inside their nested loop.
            if drop is not None and QApplication.activeModalWidget() is not None:
                QTimer.singleShot(100, lambda: deliver(result, failed=failed))
                return
            # A registry row names one physical Git worktree, not a generic
            # folder picker. A changed/missing row must never open a different
            # repository or present an Init offer.
            if expected_location is not None and (
                    failed or result.location != expected_location or
                    origin_guard is not None and not origin_guard()):
                self._finish_open()
                self._open_problem(tr('Рабочее дерево или исходная вкладка изменились. Обновите список.'))
                return
            # Keep the pre-existing picker/Init-offer lifecycle intact.
            if drop is None:
                if failed:
                    self._finish_open()
                    self._candidate_failed(result, favorite=favorite)
                else:
                    # Keep one continuous pending animation across the
                    # probe -> adopted repository -> first graph transition.
                    # Clearing pending before adoption restarted the pulse.
                    try:
                        self._candidate_ready(result, favorite=favorite)
                    finally:
                        self._finish_open()
                return
            try:
                if failed:
                    outcome = self._candidate_failed(result, favorite=favorite, dropping=drop is not None)
                else:
                    outcome = self._candidate_ready(result, favorite=favorite)
            finally:
                self._finish_open()
            owner = outcome[0]
            if owner is not None and owner.initial_workspace_waiting:
                self._deferred_first_drop = (drop,owner)
            else:
                self._record_drop(drop, *outcome)

        callbacks = dict(on_opened=deliver, on_failed=lambda failure: deliver(failure, failed=True))
        if drop is not None:
            callbacks["local_drop"] = True
        if not self._probe.probe_repository(path, **callbacks):
            self._open_problem(tr('Репозиторий пока нельзя проверить: дождитесь текущей операции и повторите.'))
            self._finish_open()
            return False
        return True

    def _sync_open_controls(self) -> None:
        enabled = not (self._waiting_for_first_workspace() or self._pending_open or self.drop_in_progress or self._closing_requested)
        self.plus_button.setEnabled(enabled)
        if self._repository_chooser is not None:
            self._repository_chooser.set_open_enabled(enabled)
        if self._start_pane and not self._closing_requested:
            start=self._start_pane.start_screen
            start.set_open_enabled(enabled)
            # Favorite identity checks can reserve the same probe without
            # looking like an opening or showing any routine progress text.
            start.set_opening(self._active is self._start_pane and
                              (self._pending_repository_open or self._waiting_for_first_workspace()))
        self.action_registry.sync()

    def _finish_open(self) -> None:
        self._pending_open = False
        self._pending_repository_open = False
        self._sync_open_controls()

    def _candidate_ready(self, result: OpenedRepository, *, favorite: FavoriteRepository | None = None):
        if self._closing_requested:
            return None, tr('приложение закрывается'), False
        loc = result.location
        resources = (f"worktree:{loc.worktree.key}", f"git-common:{loc.common_dir.key}",
                     f"destination:{normcase(str(loc.worktree.path))}")
        if any(task.writing and task.name == "worktree-write"
               for task in self.runner.blocking_tasks(resources)):
            self._open_problem(tr('В этом репозитории выполняется изменение рабочих деревьев. Повторите открытие.'))
            return None, tr('изменение рабочих деревьев'), False
        favorite = favorite or self._settings.favorite_for_path(str(result.location.worktree.path))
        if favorite is not None and favorite not in self._settings.favorite_repositories():
            self.sync_favorites()
            self._open_problem(tr('Пока папка проверялась, запись удалили из избранного. Выберите актуальную запись.'))
            return None, tr('запись избранного удалена'), False
        existing_pane = None
        for pane in self._tabs:
            old = pane.controller.location
            if old == result.location:
                existing_pane = pane
                break
            if old and (old.worktree.path == result.location.worktree.path or old.tab_key == result.location.tab_key):
                message = tr('Рабочая копия по этому пути изменилась. Закройте прежнюю вкладку.')
                if favorite is not None:
                    self._mark_favorite_unavailable(favorite, message)
                self._open_problem(message)
                return None, tr('рабочая копия изменилась'), False
        if existing_pane is None and len(self._tabs) >= MAX_OPEN_TABS:
            self._open_problem(tr('Достигнут предел: {0} открытых вкладок. Закройте одну из них и повторите.', MAX_OPEN_TABS))
            return None, tr('предел открытых вкладок'), False
        if favorite is not None:
            if not favorite.matches(result.location):
                self._mark_favorite_unavailable(favorite, tr('Сохранённая и фактическая идентичность отличаются.'))
                if not self._confirm_new_favorite(favorite, result.location):
                    return None, tr('новая идентичность не подтверждена'), False
                if self._closing_requested or not self._replace_confirmed_favorite(favorite, result.location):
                    return None, tr('рабочая копия изменилась'), False
            elif not self._probe.verify_opened_directories(result.location):
                self._mark_favorite_unavailable(favorite, tr('Папка или Git-каталог изменились после проверки.'), notify=True)
                return None, tr('рабочая копия изменилась'), False
            elif favorite.location != result.location:
                # Same verified physical identity reached via a changed alias;
                # update canonical metadata, not a new-object consent.
                if not self._replace_confirmed_favorite(favorite, result.location):
                    return None, tr('рабочая копия изменилась'), False
            else:
                self._favorite_unavailable.pop(favorite, None)
                self._favorite_revision += 1
                self.sync_favorites()
        if existing_pane in self._tabs:
            self._select(self._tabs.index(existing_pane))
            existing_pane.statusBar().showMessage(tr('Репозиторий уже открыт.'))
            return existing_pane, None, True
        if self._closing_requested:
            return None, tr('приложение закрывается'), False
        if len(self._tabs) >= MAX_OPEN_TABS:
            self._open_problem(tr('Достигнут предел: {0} открытых вкладок. Закройте одну из них и повторите.', MAX_OPEN_TABS))
            return None, tr('предел открытых вкладок'), False
        pane = self._get_start() if not self._tabs else self._new_pane(check_git=False)
        pane.controller.adopt_repository(result)
        if pane.controller.repository is None:
            return None, tr('не удалось загрузить историю'), False
        return pane, None, False

    def _candidate_failed(self, failure, *, favorite: FavoriteRepository | None = None, dropping=False):
        if self._closing_requested:
            return None, tr('приложение закрывается'), False
        error = failure.exception
        if favorite is not None:
            self._mark_favorite_unavailable(favorite, tr('Не удалось подтвердить Git-репозиторий по сохранённому пути.'), notify=not dropping)
        if dropping:
            if isinstance(error, DroppedPathError):
                reason = str(error)
            elif isinstance(error, BareRepositoryNotSupportedError):
                reason = tr('bare-репозиторий')
            elif isinstance(error, NotAGitRepositoryError):
                reason = tr('не рабочая копия Git')
            elif isinstance(error, (PathDoesNotExistError, PathIsNotDirectoryError)):
                reason = tr('каталог исчез или недоступен')
            elif isinstance(error, UnsafeRepositoryError):
                reason = tr('небезопасный репозиторий')
            elif isinstance(error, GitTimeoutError):
                reason = tr('таймаут Git')
            else:
                reason = tr('ошибка проверки Git')
            return None, reason, False
        if favorite is None:
            pane = self._active
            pane.statusBar().showMessage(tr('Не удалось открыть репозиторий.'))
            pane._show_error(
                tr('Не удалось открыть репозиторий'), error,
                init_suggestion_path=error.path if isinstance(error, NotAGitRepositoryError) else None,
            )
        return None, tr('не удалось открыть'), False

    def begin_init(self, path: str, *, confirmed: bool = False) -> None:
        if len(self._tabs) >= MAX_OPEN_TABS or self._waiting_for_first_workspace() or self._pending_open or self.drop_in_progress or self._closing_requested:
            self._open_problem(tr('Достигнут предел: {0} открытых вкладок. Закройте одну из них и повторите.', MAX_OPEN_TABS) if len(self._tabs) >= MAX_OPEN_TABS
                               else tr('Дождитесь окончания текущего открытия и повторите.'))
            return
        pane = self._get_start()
        if pane.controller.write_in_progress or not pane.controller.init_repository(path, confirmed=confirmed):
            self._open_problem(tr('Создание не началось: дождитесь завершения текущей операции и повторите.'))

    def _initial_workspace_failed(self, pane) -> None:
        # A proven repository with unavailable history remains a usable tab.
        # Do not report the failed first drop as a successful graph load.
        pending = self._deferred_first_drop
        if pending is not None and pending[1] is pane:
            self._deferred_first_drop = None
            self._record_drop(pending[0],None,tr('не удалось загрузить историю'),False)
        if pane is self._start_pane and pane.controller.repository is not None:
            self._register_opened(pane)
        self._sync_open_controls()

    def _register_opened(self, pane: RepositoryPane) -> None:
        if pane in self._tabs or pane.initial_workspace_waiting:
            return
        if pane.controller.location is None or self._closing_requested:
            return
        if pane is self._start_pane:
            self._start_pane = None
        self._tabs.append(pane)
        repo = pane.controller.repository
        with QSignalBlocker(self.tab_bar):
            i = self.tab_bar.addTab(repo.name)
            self.tab_bar.setTabToolTip(i, str(repo.path))
            self.tab_bar.setTabData(i, pane.controller.task_scope.owner_id)
            for position in (QTabBar.ButtonPosition.LeftSide, QTabBar.ButtonPosition.RightSide):
                button = self.tab_bar.tabButton(i, position)
                if button is not None:
                    button.setToolTip(tr('Закрыть вкладку (Ctrl+W для текущей)'))
                    button.setAccessibleName(tr('Закрыть вкладку {0}', repo.name))
        self.tab_row.show()
        self._start_chrome.hide()
        self._select(len(self._tabs) - 1)
        self._sync_open_controls()
        pending = self._deferred_first_drop
        if pending is not None and pending[1] is pane:
            self._deferred_first_drop = None
            self._record_drop(pending[0],pane,None,False)

    def _select(self, index: int) -> None:
        with QSignalBlocker(self.tab_bar):
            self.tab_bar.setCurrentIndex(index)
        self._activate(index)

    def _activate(self, index: int) -> None:
        if not 0 <= index < len(self._tabs) or self._closing_requested:
            return
        previous = self._active
        pane = self._tabs[index]
        # Never move a modal confirmation to another repository.
        if previous is not pane and QApplication.activeModalWidget() is not None:
            if previous in self._tabs:
                with QSignalBlocker(self.tab_bar):
                    self.tab_bar.setCurrentIndex(self._tabs.index(previous))
            return
        if previous is not None and previous is not pane:
            previous.deactivate_tab()
        self._active = pane
        self.pages.setCurrentWidget(pane)
        repo = pane.controller.repository
        self.tab_bar.setTabText(index, repo.name)
        self.tab_bar.setTabToolTip(index, str(repo.path))
        self.setWindowTitle(f"Git Visualizer — {repo.name}")
        if previous is not pane:
            pane.activate_tab()
        self.refresh_coordinator.activate(pane)
        self.auto_fetch_coordinator.activate(pane)
        self.action_registry.sync()
        self._refresh_journal_context()

    def cycle_tab(self, step: int) -> None:
        if (len(self._tabs) > 1 and self._active in self._tabs and not self._closing_requested
                and QApplication.activeModalWidget() is None):
            self._select((self._tabs.index(self._active) + step) % len(self._tabs))

    def can_close_pane(self, pane: RepositoryPane) -> bool:
        return (pane in self._tabs and pane not in self._pending_closes
                and not self._closing_requested and not pane.controller.write_in_progress)

    def explain_close_refusal(self, pane):
        if pane not in self._tabs or self._closing_requested:
            return
        name = pane.controller.repository.name
        if pane.controller.write_in_progress:
            message = tr('Во вкладке «{0}» выполняется запись. Дождитесь её завершения и повторите.', name)
        elif pane in self._pending_closes:
            message = tr('Во вкладке «{0}» ещё проверяется состояние Git перед закрытием.', name)
        else:
            message = tr('Вкладку «{0}» пока нельзя закрыть. Дождитесь обновления состояния и повторите.', name)
        self._active.action_problem(message, title=tr('Вкладка не закрыта'))

    def request_close_tab(self, index: int) -> None:
        if 0 <= index < len(self._tabs):
            self.request_close_pane(self._tabs[index])

    def request_close_pane(self, pane: RepositoryPane) -> bool:
        pane.cancel_manual_action(tr('Вкладка закрывается.'))
        pane.controller.cancel_pending_remote(tr('Вкладка закрывается.'))
        if not self.can_close_pane(pane):
            self.explain_close_refusal(pane)
            return False
        self._pending_closes.add(pane)
        self.action_registry.sync()
        if not pane.controller.probe_close_operation(
            on_checked=lambda state: self._finish_close_pane(pane, state),
            on_failed=lambda _failure: self._finish_close_pane(pane, None, unknown=True),
        ):
            self._pending_closes.discard(pane)
            self.action_registry.sync()
            self.explain_close_refusal(pane)
            return False
        return True

    def _confirm(self, title: str, message: str) -> bool:
        from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
        modal = QApplication.activeModalWidget()
        owner = modal if (isinstance(modal, SettingsDialog) and modal.applying
                          and modal.parentWidget() is self.active_pane) else self
        return QMessageBox.question(
            owner, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _finish_close_pane(self, pane, state, *, unknown=False):
        self._pending_closes.discard(pane)
        self.action_registry.sync()
        if pane not in self._tabs or self._closing_requested:
            return
        if pane.controller.write_in_progress:
            self.explain_close_refusal(pane)
            return
        name = pane.controller.repository.name
        if pane.has_tab_draft() and not self._confirm(
            tr('Закрыть вкладку'), tr('Во вкладке «{0}» есть черновик. Закрыть её и потерять ввод?', name)
        ):
            return
        if (state or unknown) and not self._confirm(
            tr('Закрыть только представление'),
            tr('Во вкладке «{0}» Git-операция активна или её состояние не удалось проверить. Операция на диске не прерывается. Закрыть только представление?', name),
        ):
            return
        if pane.controller.write_in_progress:
            self.explain_close_refusal(pane)
            return
        self._remove_pane(pane)

    def _remove_pane(self, pane: RepositoryPane) -> None:
        index = self._tabs.index(pane)
        previous = self._active
        pane._remember_graph_view()
        pane.retire_tab()
        self._tabs.remove(pane)
        with QSignalBlocker(self.tab_bar):
            self.tab_bar.removeTab(index)
        self.pages.removeWidget(pane)
        self._retired.append(pane)
        if not self._tabs:
            self._active = None
            self._show_start()
        elif previous is pane:
            self._active = None
            self._select(min(index, len(self._tabs) - 1))
        else:
            self._select(self._tabs.index(previous))
        self._collect_retired()

    def _collect_retired(self) -> None:
        for pane in tuple(self._retired):
            if not pane.controller.active_task_names():
                self._retired.remove(pane)
                pane.deleteLater()
        if self._closing_requested and not self.runner.active_tasks():
            self._accepted_close = True
            self.close()
        if self._retired or self._closing_requested:
            if not self._cleanup_timer.isActive():
                self._cleanup_timer.start()
        else:
            self._cleanup_timer.stop()

    def closeEvent(self, event):
        if self._accepted_close:
            self._cleanup_timer.stop()
            event.accept()
            return
        if self._closing_requested:
            event.ignore()
            return
        owners = [p for p in [*self._tabs, self._start_pane] if p is not None]
        for pane in owners:
            pane.cancel_manual_action(tr('Приложение закрывается.'))
            pane.controller.cancel_pending_remote(tr('Приложение закрывается.'))
        if any(p.controller.write_in_progress for p in owners):
            self._active.action_problem(tr('Дождитесь завершения записи перед выходом.'), title=tr('Приложение не закрыто'))
            event.ignore()
            return
        if any(p.has_tab_draft() for p in self._tabs) and not self._confirm(
            tr('Закрыть приложение'), tr('В открытых вкладках есть черновики. Закрыть приложение и потерять ввод?')
        ):
            event.ignore()
            return
        if any(p.controller.operation_state is not None for p in self._tabs) and not self._confirm(
            tr('Закрыть только представления'), tr('В открытых вкладках есть Git-операции. Они не будут прерваны. Закрыть приложение?')
        ):
            event.ignore()
            return
        self._settings.set_window_geometry(self.saveGeometry())
        if self._active in self._tabs:
            main_state, body_state = self._active.workspace_page.panel_state()
            self._settings.set_main_splitter_state(main_state)
            self._settings.set_body_splitter_state(body_state)
        self._settings.sync()
        self._closing_requested = True
        self._drop_progress = None
        self._deferred_first_drop = None
        self.action_registry.sync()
        self.action_registry.close()
        self.refresh_coordinator.close()
        self.auto_fetch_coordinator.close()
        if self._journal_dialog is not None:
            self._journal_dialog.close()
        self.tab_row.setEnabled(False)
        self.pages.setEnabled(False)
        for pane in owners:
            pane._remember_graph_view()
            pane.retire_tab()
        self._settings.sync()
        if not self.runner.active_tasks():
            self._accepted_close = True
            self._cleanup_timer.stop()
            event.accept()
        else:
            event.ignore()
            self._cleanup_timer.start()
