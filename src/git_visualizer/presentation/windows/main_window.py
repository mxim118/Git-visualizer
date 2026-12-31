"""Главное окно: стартовый экран, рабочая область и координация с контроллером.

MainWindow не содержит бизнес-логики: открытие репозитория, проверка Git, загрузка
истории, списка файлов, diff, состояния рабочей директории, операции stage/unstage,
создание коммита и операции с ветками выполняются Application Services через
``RepositoryController``. Здесь — только диалоги, переключение экранов, фильтрация
устаревших результатов по выбранному коммиту/файлу, подтверждение области действия
массовой операции и передачи данных виджетам. Diff файла коммита показывается в
большой панели ``DiffOverlay`` поверх всего окна.

Локальные настройки (``AppSettings`` на ``QSettings``) окно читает при создании и
сохраняет при закрытии: недавние репозитории, геометрию, состояние сплиттеров,
точное положение графа (масштаб и центр) и лимит загрузки коммитов. Пароли,
токены и прочие учётные данные в настройки не попадают.
"""

from __future__ import annotations
from git_visualizer.localization import tr, translated_static

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QMainWindow,
    QMessageBox,
    QProgressDialog,
    QStackedLayout, QStackedWidget,
    QWidget,
)

from git_visualizer.presentation.widgets.window_style import style_dialog_button
from git_visualizer.presentation.widgets.action_feedback import ActionFeedback, show_action_feedback
from git_visualizer.presentation.widgets.workspace_status_bar import WorkspaceStatusBar
from git_visualizer.application.errors import (
    INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY,
    IdentityRefreshError,
    IdentityWriteError,
    InitConfirmationRequiredError,
    InvalidSearchQueryError,
    NotAGitRepositoryError,
    OperationWriteBlockedError,
    RemoteBranchCleanupError,
    RevertUnavailableError,
    StashApplyConflictError,
)
from git_visualizer.application.services.changes_service import (
    ChangesService,
    PartialStageResult,
)
from git_visualizer.application.services.commit_service import AmendPreview
from git_visualizer.application.services.history_service import FileHistoryPage
from git_visualizer.application.services.identity_service import (
    IdentityUpdateResult,
)
from git_visualizer.application.services.remote_service import (
    RemoteConfigurationContext,
    RemoteConfigurationResult,
    RemoteOperationContext,
    RemoteOperationResult,
)
from git_visualizer.domain.enums import IdentityScope
from git_visualizer.domain.models.discard import DiscardPlan
from git_visualizer.domain.models.branch import BranchTip, validate_branch_pair
from git_visualizer.domain.models.comparison import BranchComparison
from git_visualizer.domain.models.search import SearchFilters, SearchQuery
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError, BranchPairUnavailable, SearchPcreUnavailable, GitLocalReadUnavailable
from git_visualizer.domain.models import (
    Branch,
    ChangedFile,
    Commit,
    CommitComparison,
    ComparedFile,
    Diff,
    FileChange,
    FileHistoryEntry,
    GitIdentity,
    GitOperationState,
    Repository,
    StashEntry,
    Tag,
)
from git_visualizer.presentation.comparison_texts import (
    format_comparison_summary,
)
from git_visualizer.presentation.controllers.manual_action import ManualActionGate
from git_visualizer.application.errors import ManualActionCancelled
from git_visualizer.presentation.controllers.partial_stage import (
    HunkSelection,
    PartialStageController,
)
from git_visualizer.presentation.controllers.repository_controller import (
    CommitSearchResults,
    RepositoryController,
    RemoteRequestCancelled,
    StashOperationContext,
    WorkspaceData,
)
from git_visualizer.presentation.dialogs.clone_repository_dialog import CloneRepositoryDialog
from git_visualizer.presentation.dialogs.reflog_dialog import ReflogDialog
from git_visualizer.presentation.dialogs.repository_tree_dialog import RepositoryTreeDialog
from git_visualizer.presentation.dialogs.snapshot_file_dialog import SnapshotFileDialog
from git_visualizer.presentation.dialogs.conflict_editor_dialog import ConflictEditorDialog
from git_visualizer.presentation.dialogs.reset_dialog import ResetDialog
from git_visualizer.presentation.dialogs.rebase_dialog import RebaseDialog
from git_visualizer.presentation.dialogs.interactive_rebase_dialog import InteractiveRebaseDialog
from git_visualizer.presentation.dialogs.bisect_dialog import BisectDialog, explain_bisect
from git_visualizer.presentation.dialogs.lease_dialog import LeaseDialog
from git_visualizer.presentation.dialogs.git_operation_dialog import GitOperationDialog
from git_visualizer.presentation.dialogs.identity_dialog import IdentityDialog
from git_visualizer.presentation.dialogs.remote_settings_dialog import (
    RemoteSettingsDialog,
)
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
from git_visualizer.presentation.theme import apply_theme
from git_visualizer.presentation.error_texts import (
    branch_user_message,
    commit_user_message,
    tag_user_message,
    technical_details,
    user_message,
)
from git_visualizer.presentation.identity_texts import (
    identity_refresh_error_message,
    identity_update_progress_text,
    identity_update_result_text,
    identity_write_error_message,
)
from git_visualizer.presentation.operation_texts import (
    OperationConfirmation,
    abort_confirmation,
    continue_confirmation,
    conflict_resolution_status_text,
    operation_blocks_writes,
    operation_progress_text,
    operation_status_text,
    operation_success_text,
    operation_write_blocked_text,
    skip_confirmation,
)
from git_visualizer.presentation.partial_texts import partial_success_text
from git_visualizer.presentation.remote_texts import (
    remote_configuration_error_title,
    remote_configuration_progress_text,
    remote_configuration_result_text,
    remote_configuration_user_message,
    remote_error_short_text,
    remote_error_title,
    remote_loading_phrases,
    remote_progress_short_text,
    remote_progress_text,
    remote_result_short_text,
    remote_result_text,
    remote_user_message,
)
from git_visualizer.presentation.search_texts import (
    search_query_error_text,
    search_reveal_exhausted_text,
    search_reveal_failed_text,
    search_reveal_progress_text,
    search_reveal_stale_text,
    search_reveal_success_text,
)
from git_visualizer.presentation.settings import AppSettings
from git_visualizer.presentation.stash_texts import (
    stash_drop_confirmation,
    stash_error_title,
    stash_pop_is_partial,
    stash_progress_text,
    stash_success_text,
    stash_user_message,
)
from git_visualizer.presentation.widgets.changes_panel import (
    discard_confirmation,
    scope_details,
    scope_summary,
)
from git_visualizer.presentation.widgets.commit_overlay import CommitOverlay
from git_visualizer.presentation.widgets.comparison_overlay import ComparisonOverlay
from git_visualizer.presentation.widgets.diff_overlay import DiffOverlay
from git_visualizer.presentation.widgets.file_history_overlay import (
    FileHistoryOverlay,
)
from git_visualizer.presentation.widgets.graph_view import GraphViewState
from git_visualizer.presentation.widgets.hunk_selection_panel import (
    HunkSelectionPanel,
)
from git_visualizer.presentation.widgets.search_overlay import SearchOverlay
from git_visualizer.presentation.widgets.start_screen import StartScreen
from git_visualizer.presentation.widgets.workspace_page import WorkspacePage
from git_visualizer.presentation.workers.task_runner import TaskFailure

_WINDOW_TITLE = "Git Visualizer"

_OPERATION_PROGRESS: dict[str, str] = {
    "stage-file": "Добавление файла в индекс…",
    "stage-files": "Добавление файлов в индекс…",
    "unstage-file": "Удаление файла из индекса…",
    "unstage-files": "Удаление файлов из индекса…",
    "stage-all": "Добавление всех изменений в индекс…",
    "unstage-all": "Удаление всех изменений из индекса…",
    "discard-file": "Отмена изменений файла…",
    "discard-files": "Отмена изменений файлов…",
    "stage-hunk": "Добавление hunk в индекс…",
    "unstage-hunk": "Удаление hunk из индекса…",
}
_OPERATION_ERROR_TITLES: dict[str, str] = {
    "stage-file": "Не удалось добавить файл в индекс",
    "stage-files": "Не удалось добавить файлы в индекс",
    "unstage-file": "Не удалось убрать файл из индекса",
    "unstage-files": "Не удалось убрать файлы из индекса",
    "stage-all": "Не удалось добавить изменения в индекс",
    "unstage-all": "Не удалось убрать изменения из индекса",
    "discard-file": "Не удалось отменить изменения файла",
    "discard-files": "Не удалось отменить изменения файлов",
    "stage-hunk": "Не удалось добавить hunk в индекс",
    "unstage-hunk": "Не удалось убрать hunk из индекса",
}
_BRANCH_PROGRESS: dict[str, str] = {
    "create": "Создание ветки…",
    "switch": "Переключение ветки…",
    "track": "Создание tracking branch…",
    "set-upstream": "Назначение upstream…",
    "unset-upstream": "Снятие upstream…",
    "rename": "Переименование ветки…",
    "delete": "Удаление ветки…",
}
_BRANCH_ERROR_TITLES: dict[str, str] = {
    "create": "Не удалось создать ветку",
    "switch": "Не удалось переключить ветку",
    "track": "Не удалось создать tracking branch",
    "set-upstream": "Не удалось назначить upstream",
    "unset-upstream": "Не удалось снять upstream",
    "rename": "Не удалось переименовать ветку",
    "delete": "Не удалось удалить ветку",
}
_TAG_PROGRESS: dict[str, str] = {
    "create-lightweight": "Создание lightweight-тега…",
    "create-annotated": "Создание annotated-тега…",
    "delete-local": "Удаление локального тега…",
}
_TAG_ERROR_TITLES: dict[str, str] = {
    "create-lightweight": "Не удалось создать тег",
    "create-annotated": "Не удалось создать annotated-тег",
    "delete-local": "Не удалось удалить тег",
}

# Имена фоновых задач (``TaskRunner.submit(name=...)``) → понятное описание операции.
# Используется диалогом закрытия: пользователь видит, что именно ещё выполняется.
_CLOSE_TASK_LABELS: dict[str, str] = {
    "git-environment": "проверка Git",
    "open-repository": "открытие репозитория",
    "init-repository": "создание репозитория",
    "load-workspace": "загрузка истории",
    "load-older-history": "загрузка старой истории",
    "changes": "обновление состояния рабочей директории",
    "commit-files": "загрузка списка файлов коммита",
    "file-diff": "загрузка diff коммита",
    "commit-comparison": "сравнение коммитов",
    "comparison-file-diff": "загрузка diff сравнения коммитов",
    "worktree-diff": "загрузка diff файла",
    "commit": "создание коммита",
    "branch-create": "создание ветки",
    "branch-switch": "переключение ветки",
    "branch-track": "создание tracking branch",
    "branch-set-upstream": "назначение upstream",
    "branch-unset-upstream": "снятие upstream",
    "branch-rename": "переименование ветки",
    "branch-delete": "удаление ветки",
    "tag-create-lightweight": "создание lightweight-тега",
    "tag-create-annotated": "создание annotated-тега",
    "tag-delete-local": "удаление локального тега",
    "stage-file": "добавление файла в индекс",
    "stage-files": "добавление файлов в индекс",
    "unstage-file": "удаление файла из индекса",
    "unstage-files": "удаление файлов из индекса",
    "stage-all": "добавление всех изменений в индекс",
    "unstage-all": "удаление всех изменений из индекса",
    "discard-file": "отмена изменений файла",
    "discard-files": "отмена изменений файлов",
    "stashes": "загрузка списка Stash",
    "stash-create": "сохранение Stash",
    "stash-apply": "применение Stash",
    "stash-pop": "применение Stash с удалением",
    "stash-drop": "удаление записи Stash",
    "stash-content": "загрузка содержимого Stash",
    "remote-fetch": "Fetch",
    "remote-pull": "Pull",
    "remote-push": "Push",
    "remote-push-initial": "первый Push",
    "remote-delete-branch": "удаление удалённой ветки",
    "remote-push-tag": "отправка тега",
    "remote-delete-tag": "удаление тега на remote",
    "remote-config-add": "добавление remote",
    "remote-config-edit": "изменение remote",
    "remote-config-remove": "удаление remote",
    "identity-load": "чтение Git Identity",
    "identity-update-local": "сохранение Local Git Identity",
    "identity-update-global": "сохранение Global Git Identity",
    "search-commits": "поиск по сообщениям коммитов",
}
_UNKNOWN_TASK_LABEL = "операция Git"
# Период проверки завершения задач при закрытии окна: событийный цикл остаётся
# живым, поэтому окно перерисовывается и кнопка «Не ждать» доступна.
_CLOSE_WAIT_POLL_MSEC = 100
# Короткие операции (проверка Git, обновление статуса) успевают завершиться за
# это время — тогда вопрос о закрытии не задаётся.
_CLOSE_GRACE_MSEC = 500


def describe_active_tasks(names: Sequence[str]) -> str:
    """Русское описание выполняющихся фоновых операций для диалога закрытия.

    Имена задач берутся из ``RepositoryController.active_task_names()``; повторы
    и неизвестные имена не создают дублей (неизвестное — «операция Git»).
    """
    labels: list[str] = []
    for name in names:
        label = translated_static(_CLOSE_TASK_LABELS).get(name, tr(_UNKNOWN_TASK_LABEL))
        if label not in labels:
            labels.append(label)
    return ", ".join(labels)


@dataclass(frozen=True, kw_only=True)
class _PendingReveal:
    """Целевой коммит отложенного перехода на графе.

    Один механизм для тега, результата поиска и Blame: целевой hash
    запоминается, пока коммит не загружен, и применяется после ``graph_ready``.
    ``tag_ref`` заполнен только для перехода к тегу: тогда после выбора коммита
    выделяется метка тега. Для результата поиска метка не нужна.
    """

    commit_hash: str
    tag_ref: str | None = None
    blame_view: int | None = None
    search_local_only: bool = False

    @property
    def is_blame(self) -> bool:
        return self.blame_view is not None

    @property
    def is_tag(self) -> bool:
        return self.tag_ref is not None


def _file_change_for_history_entry(entry: FileHistoryEntry) -> FileChange:
    """``FileChange`` для diff записи истории файла.

    Вызывается только для записи с определённым изменением: для
    ``change_type=None`` («изменение при слиянии») diff не предлагается.
    """
    return FileChange(
        path=entry.path,
        change_type=entry.change_type,
        old_path=entry.old_path,
    )



class MainWindow(QMainWindow):
    """Координирует стартовый экран и рабочую область репозитория."""

    commit_selected = Signal(str)
    initial_workspace_ready = Signal()
    initial_workspace_failed = Signal()

    def __init__(
        self,
        controller: RepositoryController,
        settings: AppSettings,
        parent: QWidget | None = None,
        *,
        tab_host=None,
        check_git: bool = True,
    ) -> None:
        super().__init__(parent)
        self._tab_host = tab_host
        self._initial_workspace_waiting = False
        self._tab_notifications = []
        self._pending_action_feedback = None
        self._tab_hidden_dialogs = []
        if tab_host is not None:
            self.setWindowFlags(Qt.WindowType.Widget)
        self._controller = controller
        # The pane owns its controller, but is retired only after its work
        # has drained. Qt destroys the controller's callback connections too.
        if controller.parent() is None:
            controller.setParent(self)
        self._branch_review_dialog = None
        self._reset_dialog = None
        self._reflog_dialog = None
        self._repository_tree_dialog = None
        self._snapshot_file_dialog = None
        self._settings = settings
        # Положение графа текущего репозитория; None — вписывать автоматически.
        self._current_repository_path: str | None = None
        self._preferred_graph_view = None

        self.setWindowTitle(_WINDOW_TITLE)
        self.resize(1280, 800)
        geometry = settings.window_geometry()
        if geometry is not None and tab_host is None:
            self.restoreGeometry(geometry)

        self.start_screen = StartScreen(self)
        self.workspace_page = WorkspacePage(self)
        self.workspace_page.restore_panel_state(
            main_state=settings.main_splitter_state(),
            body_state=settings.body_splitter_state(),
        )
        # При запуске: переносим настройки прежней версии и убираем положения
        # графов репозиториев, которых больше нет в «Недавних».
        recent_repositories = settings.recent_repositories()
        settings.clean_up_graph_view_states(recent_repositories)
        settings.sync()
        self.start_screen.set_recent_repositories(recent_repositories)
        # Лимит загрузки коммитов — пользовательская настройка Application-сервиса.
        self._controller.set_history_limit(settings.history_limit())

        self.stack = QStackedWidget(self)
        self.stack.setObjectName("main_stack")
        self.stack.addWidget(self.start_screen)
        self.stack.addWidget(self.workspace_page)
        self.setCentralWidget(self.stack)
        self.setStatusBar(WorkspaceStatusBar(self, show_routine=settings.show_status_messages()))
        self.workspace_page.changes_panel.set_routine_visible(settings.show_status_messages())
        self.stack.currentChanged.connect(
            lambda _: self.statusBar().set_workspace_visible(self.stack.currentWidget() is self.workspace_page)
        )
        self.statusBar().set_workspace_visible(self.stack.currentWidget() is self.workspace_page)

        self.diff_overlay = DiffOverlay(self)
        self.diff_overlay.worktree_host = self.workspace_page.changes_panel.preview
        self.diff_overlay.hide()
        # Слой выбора hunk живёт отдельно от read-only DiffView (решение 58):
        # сама панель не запускает Git, а снимок diff запоминает контроллер.
        self.hunk_panel = HunkSelectionPanel(self.diff_overlay)
        self.diff_overlay.set_accessory_widget(self.hunk_panel)
        self.partial_stage = PartialStageController(self.hunk_panel, self)
        self.commit_overlay = CommitOverlay(self)
        self.commit_overlay.hide()
        # Немодальное окно поиска коммитов поверх рабочего пространства
        # (ТЗ 39.1, 40.2): кнопка в левой панели, TopBar не меняется.
        self.search_overlay = SearchOverlay(self)
        self.search_overlay.hide()
        # Отдельное окно сравнения A/B (FR-DIFF-09): список файлов и сводка.
        # Diff выбранного файла открывается существующим DiffOverlay.
        self.comparison_overlay = ComparisonOverlay(self)
        self.comparison_overlay.hide()
        # История файла из списка файлов выбранного коммита (FR-HIST-10):
        # отдельное окно без новой постоянной панели и без изменения splitter-ов.
        self.file_history_overlay = FileHistoryOverlay(self)
        self.file_history_overlay.hide()
        # Стартовый коммит и путь открытой истории файла. Смена любого из них
        # отменяет прежние результаты, включая исторический diff.
        self._file_history_commit: Commit | None = None
        self._file_history_path: str | None = None
        self._file_history_entry: FileHistoryEntry | None = None
        # Точка сравнения A и открытое сравнение A/B. Состояние живёт только в
        # текущем открытом репозитории и сбрасывается при его закрытии/смене.
        self._compare_base_hash: str | None = None
        self._comparison_base: Commit | BranchTip | None = None
        self._comparison_target: Commit | BranchTip | None = None
        self._branch_comparison_refs: tuple[str, str] | None = None
        self._comparison_file: ComparedFile | None = None
        # Какая секция открыла панель: "commit" или "worktree".
        self._diff_overlay_kind: str | None = None
        # Какой worktree diff открыт: (путь, секция). Нужен, чтобы результат
        # фоновой операции не подменял diff другого файла, выбранного позже.
        self._open_worktree_diff: tuple[str, bool] | None = None
        self._last_worktree_diff = None
        self._auto_refresh_unavailable = False
        self._auto_refresh_failed = False
        # Текущая операция с индексом: "stage-file"/"unstage-file"/"stage-all"/
        # "unstage-all"/"discard-file"/"stage-hunk"/"unstage-hunk". Нужна для
        # заголовка ошибки и статусной строки.
        self._changes_operation: str | None = None
        # Выбор hunk, для которого запущена операция: нужен, чтобы вернуть diff
        # и панель к тому же файлу после ошибки.
        self._partial_operation: HunkSelection | None = None
        # Сообщение панели hunk, которое нужно показать после перечитывания diff.
        self._pending_partial_message: tuple[str, str] | None = None
        # Diff какого файла обновить после операции: (путь, секция после операции).
        self._pending_worktree_diff_refresh: tuple[str, bool] | None = None
        # Итог операции Stash показывается после перечитывания списка: успех нельзя
        # показывать до того, как интерфейс увидел новое состояние (ТЗ 24).
        self._pending_stash_success: str | None = None
        self._pending_stash_partial: str | None = None
        # Итог Stash уже показан, но следующий status может прийти позже списка
        # записей. Один общий счётчик изменений не должен его перетирать.
        self._stash_status_holds = False
        # Начальная точка создаваемой ветки для текста ошибки, если Git не нашёл коммит.
        self._branch_start_point: str | None = None
        # Upstream, который назначается выбранной ветке: нужен для отчёта об успехе
        # и текста ошибки, пока операция выполняется в фоне.
        self._branch_upstream: str | None = None
        # Remote-tracking ветка, из которой создаётся tracking branch: нужна для
        # отчёта об успехе и текста ошибки, пока операция выполняется в фоне.
        self._branch_tracking_remote: str | None = None
        # Новое имя переименовываемой ветки: old name приходит сигналом, а
        # сообщение об успехе/ошибке должно назвать оба имени.
        self._branch_rename_new_name: str | None = None
        # Целевой коммит создаваемого тега: нужен для текста ошибки, пока задача
        # выполняется в фоне.
        self._tag_commit_hash: str | None = None
        # Тег или коммит из поиска, который нужно показать на графе: hash цели и,
        # для тега, его полный ref. Пока коммит не загружен, продолжение
        # выполняется после страницы истории (FR-GRAPH-13).
        self._pending_reveal: _PendingReveal | None = None
        self._blame_selecting = False
        self._blame_history_read_view = None
        # Последний запрос поиска и признак наличия следующих страниц: запрос
        # сохраняется до смены репозитория (ТЗ 38.1 п. 8–9).
        self._search_query: str | SearchQuery | None = None
        self._search_submitted: str | SearchFilters | None = None
        self._search_local_selecting = False
        self._search_history_read_view: _PendingReveal | None = None
        self._search_has_more = False
        # Идёт обновление данных рабочей области: graph_ready может испускаться
        # синхронно внутри set_workspace_data, до восстановления положения графа.
        # Отложенное раскрытие тега в этот момент не применяется.
        self._workspace_update_in_progress = False
        # Сообщение, которое нужно показать после перезагрузки после смены HEAD.
        self._pending_workspace_status: str | None = None
        self._initial_advanced_clone = None
        self._guarded_clone_changes = False
        self._pending_merge_status: str | None = None
        self._pending_rebase_status: str | None = None
        self._amend_reload_head: str | None = None
        self._amend_replace_selection = False
        # Контекст и результат последней сетевой операции.
        self._remote_context: RemoteOperationContext | None = None
        self._pending_remote_result: RemoteOperationResult | None = None
        # Открытое окно настроек remote.
        self._remote_settings_dialog: RemoteSettingsDialog | None = None
        # Открытое немодальное окно Git Identity.
        self._identity_dialog: IdentityDialog | None = None
        self._clone_dialog: CloneRepositoryDialog | None = None
        # После успешной настройки remote окно остаётся занятым до перезагрузки.
        self._pending_remote_configuration_refresh = False
        # Окно закрывается: повторные closeEvent игнорируются, а модальные
        # диалоги ошибок не открываются (они заблокировали бы завершение).
        self._closing = False
        # Последнее состояние незавершённой Git-операции: пока оно не None,
        # действия записи из UI не запускаются (Application проверяет повторно).
        self._operation_state: GitOperationState | None = None
        self.operation_dialog = GitOperationDialog(self)
        self._conflict_editor = None
        self._edited_conflict_proof = None

        self._worktrees_dialog = None
        self._submodules_dialog = None
        self._ignore_dialog = None
        self._git_config_dialog = None
        self._lfs_dialog = None
        self._manual_gate = ManualActionGate(self, self._controller)
        self._controller.foreground_action_dispatch = self._manual_gate.run
        self._controller.remote_request_guard = self._remote_request_still_visible
        self._connect_signals()
        self.statusBar().showMessage(tr('Проверка Git…'))
        self.stack.setCurrentWidget(self.start_screen)
        if check_git:
            self._controller.check_git_environment()

    def _active_tab(self) -> bool:
        return self._tab_host is None or self._tab_host.is_interactive(self)

    def _open_worktrees(self):
        from git_visualizer.presentation.dialogs.worktrees_dialog import WorktreesDialog
        from shiboken6 import isValid

        if not self._active_tab() or self._tab_host is None:
            return
        if self._worktrees_dialog is not None and isValid(self._worktrees_dialog):
            if self._worktrees_dialog.isVisible():
                self._worktrees_dialog.raise_()
                return
            if self._controller.worktree_busy:
                self.action_problem(tr('Дождитесь завершения операции с рабочими деревьями.'))
                return
        view = self._controller.new_worktree_view()
        if view is None:
            self.action_problem(tr('Рабочие деревья пока недоступны. Повторите после завершения операции.'))
            return
        dialog = self._worktrees_dialog = WorktreesDialog(self, view)
        def closed(_result):
            if self._worktrees_dialog is dialog:
                self._worktrees_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        dialog.show()
        dialog.load()

    def _open_submodules(self):
        from git_visualizer.presentation.dialogs.submodules_dialog import SubmodulesDialog
        from shiboken6 import isValid
        if not self._active_tab() or self._tab_host is None:
            return
        if self._submodules_dialog is not None and isValid(self._submodules_dialog):
            if self._submodules_dialog.isVisible():
                self._submodules_dialog.raise_()
                return
            if self._controller.submodule_busy:
                self.action_problem(tr('Дождитесь завершения checkout подмодуля.'))
                return
        view = self._controller.new_submodule_view()
        if view is None:
            self.action_problem(tr('Подмодули пока недоступны.'))
            return
        dialog = self._submodules_dialog = SubmodulesDialog(self, view)
        def closed(_result):
            if self._submodules_dialog is dialog:
                self._submodules_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        dialog.show()
        dialog.load()

    def _open_git_config(self):
        from git_visualizer.presentation.dialogs.git_config_dialog import GitConfigDialog
        from shiboken6 import isValid
        if not self._active_tab() or self._tab_host is None:
            return
        if self._git_config_dialog is not None and isValid(self._git_config_dialog):
            if self._git_config_dialog.isVisible():
                self._git_config_dialog.raise_()
                return
            if self._controller.git_config_busy:
                self.action_problem(tr('Дождитесь завершения записи Git Config.'))
                return
        view = self._controller.new_git_config_view()
        if view is None:
            self.action_problem(tr('Git Config пока недоступен.'))
            return
        dialog = self._git_config_dialog = GitConfigDialog(self, view)
        def closed(_result):
            if self._git_config_dialog is dialog:
                self._git_config_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        dialog.show()
        dialog.load()

    def _open_lfs(self):
        from git_visualizer.presentation.dialogs.lfs_dialog import LFSDialog
        if not self._active_tab() or self.controller.location is None:
            return
        if self._lfs_dialog is not None:
            self._lfs_dialog.raise_()
            return
        dialog = self._lfs_dialog = LFSDialog(self)
        def closed(_result):
            dialog.permit.clear()
            if self._lfs_dialog is dialog:
                self._lfs_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        dialog.show()
        dialog.refresh()

    def _open_root_ignore(self):
        from git_visualizer.presentation.dialogs.root_ignore_dialog import RootIgnoreDialog
        if not self._active_tab() or self.controller.location is None:
            return
        if self._ignore_dialog is not None:
            self._ignore_dialog.raise_()
            return
        dialog = self._ignore_dialog = RootIgnoreDialog(self)
        def closed(_result):
            dialog.permit.clear()
            if self._ignore_dialog is dialog:
                self._ignore_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        dialog.show()
        dialog.reload()

    def _defer_tab_message(self, callback) -> None:
        self._tab_notifications.append(callback)
        self._tab_host.mark_attention(self)

    def deactivate_tab(self) -> None:
        """Hide owner-bound dialogs; invalidate write previews, not Git operations."""
        from shiboken6 import isValid

        self.cancel_manual_action(tr('Вкладка переключена. Ручной запрос отменён.'))
        self._controller.cancel_pending_remote(tr('Вкладка переключена. Повторите действие в нужной вкладке.'))
        self._tab_hidden_dialogs.clear()
        if self._worktrees_dialog is not None:
            self._worktrees_dialog.deactivate()
        if self._submodules_dialog is not None:
            self._submodules_dialog.deactivate()
        if self._git_config_dialog is not None:
            self._git_config_dialog.deactivate()
        if self._lfs_dialog is not None:
            self._lfs_dialog.deactivate()
        if self._ignore_dialog is not None:
            self._ignore_dialog.deactivate()
        if self._conflict_editor:
            self._conflict_editor.permit.clear()
        visible = tuple(dialog for dialog in self.findChildren(QDialog) if dialog.isVisible())
        previews = (self._branch_review_dialog, self._reset_dialog)
        for dialog in previews:
            if dialog is not None and dialog in visible:
                dialog.close()
                if isValid(dialog) and dialog.isVisible():  # a running write may reject dialog close
                    dialog.hide()
        if self.operation_dialog in visible:
            self.operation_dialog.close()
            self.operation_dialog.hide()
        # Snapshot the visible set before hiding parents; a nested file viewer
        # must not disappear permanently merely because its tree was hidden.
        for dialog in visible:
            if isValid(dialog) and dialog not in (*previews, self.operation_dialog):
                self._tab_hidden_dialogs.append(dialog)
                dialog.hide()

    def activate_tab(self) -> None:
        from shiboken6 import isValid

        dialogs, self._tab_hidden_dialogs = self._tab_hidden_dialogs, []
        for dialog in dialogs:
            if isValid(dialog):
                dialog.show()
        QTimer.singleShot(0, self._flush_tab_notifications)

    def _flush_tab_notifications(self) -> None:
        if self._closing or not self._active_tab():
            return
        if self._pending_action_feedback:
            title, message = self._pending_action_feedback
            self._pending_action_feedback = None
            self.action_problem(message, title=title)
        if self._tab_notifications:
            callback = self._tab_notifications.pop(0)
            callback()
            if self._tab_notifications:
                QTimer.singleShot(0, self._flush_tab_notifications)

    def has_tab_draft(self) -> bool:
        return bool((self._ignore_dialog is not None and self._ignore_dialog.dirty()) or
                    (self._conflict_editor is not None and self._conflict_editor.dirty()) or self.commit_overlay.message or
                    self.workspace_page.changes_panel.message_edit.toPlainText() or
                    self.workspace_page.changes_panel.stash_panel.message_edit.text())

    def retire_tab(self) -> None:
        """Detach the view; pending readers retain their original controller until finished."""
        self._closing = True
        self.cancel_manual_action(tr('Вкладка закрывается.'))
        if self._lfs_dialog is not None:
            self._lfs_dialog.retire()
        if self._ignore_dialog is not None:
            self._ignore_dialog.retire()
        self._tab_notifications.clear()
        self._tab_hidden_dialogs.clear()
        self._controller.close_repository()
        for dialog in self.findChildren(QDialog):
            dialog.close()
            dialog.hide()
        self.hide()

    @property
    def selected_commit_hash(self) -> str | None:
        """Hash выбранного коммита; сохраняется рабочей областью."""
        return self.workspace_page.selected_commit_hash

    @property
    def controller(self) -> RepositoryController:
        return self._controller

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        """Закрывает окно, не блокируя интерфейс фоновыми задачами.

        Настройки сохраняются **до** любого ожидания: если пользователь закроет
        окно без ожидания (или снимет зависший процесс), геометрия, панели и
        положение графа останутся. Короткие операции успевают завершиться за
        ``_CLOSE_GRACE_MSEC`` и не вызывают вопрос; если задача ещё выполняется,
        пользователь выбирает «Дождаться» или «Закрыть без ожидания», а ожидание
        идёт с живым событийным циклом и индикатором — окно не замирает до
        сетевого таймаута (120 с у Fetch/Pull/Push).
        """
        self.cancel_manual_action(tr('Окно закрывается.'))
        self._controller.cancel_pending_remote(tr('Окно закрывается.'))
        if self._controller.confirmed_write_busy:
            self.action_problem(tr('Дождитесь операции и обновления состояния.'))
            event.ignore()
            return
        if self._controller.recovery_busy:
            self.action_problem(tr('Дождитесь восстановления и обновления состояния.'))
            event.ignore()
            return
        if self._controller.rebase_write_busy:
            self.action_problem(tr('Дождитесь окончания операции Rebase и обновления состояния.'))
            event.ignore()
            return
        if self._ignore_dialog is not None and not self._ignore_dialog.close():
            event.ignore()
            return
        if self._conflict_editor is not None and not self._conflict_editor.close():
            event.ignore()
            return
        if self._clone_dialog is not None and self._clone_dialog.is_running:
            self._clone_dialog.raise_()
            event.ignore()
            return
        if self._closing:
            # Повторный closeEvent во время ожидания (например, Alt+F4).
            event.accept()
            return
        self._closing = True
        self.operation_dialog.hide()
        self._save_settings()

        tasks = self._controller.active_task_names()
        if not tasks:
            super().closeEvent(event)
            return
        if self._wait_for_tasks_quietly(_CLOSE_GRACE_MSEC):
            super().closeEvent(event)
            return

        remaining = self._controller.active_task_names() or tasks
        if not self._confirm_close_with_active_tasks(remaining):
            super().closeEvent(event)
            return
        self._wait_for_active_tasks(remaining)
        super().closeEvent(event)

    def _wait_for_tasks_quietly(self, msecs: int) -> bool:
        """Ждёт завершения задач не дольше ``msecs``, не показывая диалогов.

        Нужна, чтобы обычное закрытие не спрашивало про короткие фоновые
        операции. Событийный цикл при этом живой (окно перерисовывается).

        :return: ``True``, если все задачи завершились за отведённое время.
        """
        if not self._controller.active_task_names():
            return True

        loop = QEventLoop(self)
        poll = QTimer(self)
        poll.setInterval(_CLOSE_WAIT_POLL_MSEC)
        deadline = QTimer(loop)
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        finished = False

        def check() -> None:
            nonlocal finished
            if not self._controller.wait_for_done(0):
                return
            if self._controller.active_task_names():
                # Пул свободен, но задача ещё не снята: ждём доставку finished.
                return
            finished = True
            loop.quit()

        poll.timeout.connect(check)
        poll.start()
        deadline.start(msecs)
        check()
        if not finished:
            loop.exec()
        poll.stop()
        return finished

    def _confirm_close_with_active_tasks(self, tasks: tuple[str, ...]) -> bool:
        """Спрашивает, дождаться ли фоновых операций перед закрытием.

        :return: ``True``, если выбран вариант «Дождаться».
        """
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr('Закрытие Git Visualizer'))
        box.setText(
            tr('Выполняются фоновые операции Git: {0}.', describe_active_tasks(tasks))
        )
        box.setInformativeText(
            tr('Дождаться их завершения перед закрытием? Если закрыть без ожидания, операция может продолжиться в фоне, а её результат в приложении уже не отобразится.')
        )
        wait_button = box.addButton(
            tr('Дождаться'), QMessageBox.ButtonRole.AcceptRole
        )
        close_button = box.addButton(
            tr('Закрыть без ожидания'), QMessageBox.ButtonRole.DestructiveRole
        )
        box.setDefaultButton(wait_button)
        box.exec()
        # Esc или крестик диалога не должны молча выбирать потерю результата:
        # всё, кроме явного «Закрыть без ожидания», означает ожидание.
        return box.clickedButton() is not close_button

    def _wait_for_active_tasks(self, tasks: tuple[str, ...]) -> bool:
        """Ждёт завершения фоновых задач, не блокируя событийный цикл.

        Показывается индикатор с кнопкой «Не ждать»: ожидание ограничено только
        самими операциями (у сетевых — их timeout), а не зависанием GUI.

        :return: ``True``, если все задачи завершились; ``False`` — пользователь
            отказался ждать.
        """
        dialog = QProgressDialog(self)
        dialog.setWindowTitle(tr('Закрытие Git Visualizer'))
        dialog.setLabelText(
            tr('Завершение: {0}…', describe_active_tasks(tasks))
        )
        dialog.setCancelButtonText(tr('Не ждать'))
        dialog.setRange(0, 0)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.show()

        loop = QEventLoop(self)
        timer = QTimer(self)
        timer.setInterval(_CLOSE_WAIT_POLL_MSEC)
        finished = False

        def check() -> None:
            nonlocal finished
            if not self._controller.wait_for_done(0):
                return
            if self._controller.active_task_names():
                # Пул свободен, но задача ещё не снята: ждём доставку finished.
                return
            finished = True
            loop.quit()

        timer.timeout.connect(check)
        dialog.canceled.connect(loop.quit)
        timer.start()
        check()
        if not finished:
            loop.exec()
        timer.stop()
        dialog.close()
        dialog.deleteLater()
        return finished

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        for name in (
            "diff_overlay",
            "commit_overlay",
            "search_overlay",
            "file_history_overlay",
        ):
            overlay = getattr(self, name, None)
            if overlay is not None and overlay.isVisible() and overlay.parentWidget() is self:
                overlay.setGeometry(self.rect())

    def _connect_signals(self) -> None:
        self.start_screen.open_repository_requested.connect(self._choose_repository)
        self.start_screen.create_repository_requested.connect(
            self._choose_new_repository
        )
        self.start_screen.clone_repository_requested.connect(self._show_clone_dialog)
        self.start_screen.recent_repository_requested.connect(
            self._open_recent_repository
        )
        self.start_screen.recent_remove_requested.connect(self._forget_recent_repository)
        self.start_screen.favorite_repository_requested.connect(self._open_favorite_repository)
        self.start_screen.favorite_remove_requested.connect(self._remove_favorite_repository)
        self.start_screen.favorite_add_requested.connect(self._add_recent_favorite_repository)
        self.start_screen.settings_requested.connect(self._open_settings_dialog)
        self.workspace_page.refresh_requested.connect(self._refresh_history)
        self.workspace_page.close_repository_requested.connect(self._close_repository)
        self.workspace_page.fetch_requested.connect(
            self._write_action(self._on_fetch_requested)
        )
        self.workspace_page.pull_requested.connect(
            self._write_action(self._on_pull_requested)
        )
        self.workspace_page.push_requested.connect(
            self._write_action(self._on_push_requested)
        )
        self.workspace_page.remote_settings_requested.connect(
            self._open_remote_settings_dialog
        )
        self.workspace_page.identity_settings_requested.connect(
            self._open_identity_dialog
        )
        self.workspace_page.commit_selected.connect(self._on_commit_selected)
        self.workspace_page.file_selected.connect(self._on_file_selected)
        self.workspace_page.snapshot_file_requested.connect(self._open_snapshot_from_change)
        self.workspace_page.file_history_requested.connect(
            self._on_file_history_requested
        )
        self.workspace_page.worktree_file_selected.connect(
            self._on_worktree_file_selected
        )
        self.workspace_page.worktree_diff_requested.connect(
            self._on_worktree_diff_requested
        )
        self.workspace_page.changes_refresh_requested.connect(self._refresh_changes)
        self.workspace_page.changes_stage_requested.connect(
            self._write_action(self._on_stage_requested)
        )
        self.workspace_page.changes_unstage_requested.connect(
            self._write_action(self._on_unstage_requested)
        )
        self.workspace_page.changes_stage_all_requested.connect(
            self._write_action(self._on_stage_all_requested)
        )
        self.workspace_page.changes_unstage_all_requested.connect(
            self._write_action(self._on_unstage_all_requested)
        )
        self.workspace_page.changes_discard_requested.connect(
            self._write_action(self._on_discard_requested)
        )
        self.workspace_page.changes_commit_requested.connect(
            self._write_action(self._open_commit_overlay)
        )
        self.workspace_page.reflog_requested.connect(self._open_reflog)
        self.workspace_page.operation_dialog_requested.connect(self._open_operation_dialog)
        self.workspace_page.operation_write_blocked.connect(
            self._announce_operation_blocks_writes
        )
        self.operation_dialog.mark_resolved_requested.connect(
            self._write_action(self._on_mark_resolved_requested, allow_operation=True, owner=self.operation_dialog))
        self.operation_dialog.continue_requested.connect(
            self._write_action(self._on_operation_continue_requested, allow_operation=True, owner=self.operation_dialog))
        self.operation_dialog.skip_requested.connect(
            self._write_action(self._on_operation_skip_requested, allow_operation=True, owner=self.operation_dialog))
        self.operation_dialog.abort_requested.connect(
            self._write_action(self._on_operation_abort_requested, allow_operation=True, owner=self.operation_dialog))
        self.operation_dialog.bisect_mark_requested.connect(
            self._write_action(self._on_bisect_mark_requested, allow_operation=True, owner=self.operation_dialog))
        self.operation_dialog.bisect_finish_requested.connect(
            self._write_action(self._on_bisect_finish_requested, allow_operation=True, owner=self.operation_dialog))
        self.operation_dialog.edit_conflict_requested.connect(self._open_conflict_editor)
        self.operation_dialog.refresh_requested.connect(self._refresh_operation_dialog)
        self.operation_dialog.finished.connect(self._operation_dialog_finished)
        self.workspace_page.stash_tab_activated.connect(
            self._on_stash_tab_activated
        )
        self.workspace_page.stash_refresh_requested.connect(
            self._on_stash_refresh_requested
        )
        self.workspace_page.stash_create_requested.connect(
            self._write_action(self._on_stash_create_requested)
        )
        self.workspace_page.stash_show_requested.connect(
            self._on_stash_show_requested
        )
        self.workspace_page.stash_apply_requested.connect(
            self._write_action(self._on_stash_apply_requested)
        )
        self.workspace_page.stash_pop_requested.connect(
            self._write_action(self._on_stash_pop_requested)
        )
        self.workspace_page.stash_drop_requested.connect(
            self._write_action(self._on_stash_drop_requested)
        )
        self.workspace_page.stash_selection_changed.connect(
            self._on_stash_selection_changed
        )
        self.workspace_page.branch_create_requested.connect(
            self._write_action(self._on_branch_create_requested)
        )
        self.workspace_page.branch_switch_requested.connect(
            self._write_action(self._on_branch_switch_requested)
        )
        self.workspace_page.branches_panel.lease_reason = self._controller.reset_block_reason
        self.workspace_page.branch_lease_requested.connect(lambda ref: self._open_branch_review(ref, "lease_push"))
        self.workspace_page.branches_panel.rebase_reason = self._controller.rebase_reason
        self.workspace_page.branch_rebase_requested.connect(self._open_branch_rebase)
        self.workspace_page.branch_comparison_requested.connect(self._on_branch_comparison_requested)
        self.workspace_page.branch_merge_requested.connect(
            self._write_action(self._on_branch_merge_requested)
        )
        self.workspace_page.branch_track_requested.connect(
            self._write_action(self._on_branch_track_requested)
        )
        self.workspace_page.branch_set_upstream_requested.connect(
            self._write_action(self._on_branch_set_upstream_requested)
        )
        self.workspace_page.branch_unset_upstream_requested.connect(
            self._write_action(self._on_branch_unset_upstream_requested)
        )
        self.workspace_page.branch_rename_requested.connect(
            self._write_action(self._on_branch_rename_requested)
        )
        self.workspace_page.branch_delete_requested.connect(
            self._write_action(self._on_branch_delete_requested)
        )
        self.workspace_page.branch_delete_remote_requested.connect(
            self._write_action(self._on_branch_delete_remote_requested)
        )
        self.workspace_page.tag_create_requested.connect(
            self._write_action(self._on_tag_create_requested)
        )
        self.workspace_page.tag_delete_requested.connect(
            self._write_action(self._on_tag_delete_requested)
        )
        self.workspace_page.tag_push_requested.connect(
            self._write_action(self._on_tag_push_requested)
        )
        self.workspace_page.tag_delete_remote_requested.connect(
            self._write_action(self._on_tag_delete_remote_requested)
        )
        self.workspace_page.branches_panel.branch_reveal_requested.connect(self._reveal_branch_tip)
        self.workspace_page.mode_stack.currentChanged.connect(self._on_workspace_mode)
        self.workspace_page.tag_show_on_graph_requested.connect(
            self._on_tag_show_on_graph_requested
        )
        self.workspace_page.search_commits_requested.connect(
            self._open_search_overlay
        )
        self.workspace_page.compare_base_requested.connect(
            self._on_compare_base_requested
        )
        self.workspace_page.compare_with_base_requested.connect(
            self._on_compare_with_base_requested
        )
        self.workspace_page.compare_base_reset_requested.connect(
            self._reset_compare_base
        )
        self.comparison_overlay.close_requested.connect(
            self._close_comparison_overlay
        )
        self.comparison_overlay.file_diff_requested.connect(
            self._on_comparison_file_requested
        )
        self.comparison_overlay.repeat_branch_requested.connect(self._on_branch_comparison_requested)
        self.file_history_overlay.close_requested.connect(
            self._close_file_history_overlay
        )
        self.file_history_overlay.entry_diff_requested.connect(
            self._on_file_history_entry_requested
        )
        self.file_history_overlay.load_more_requested.connect(
            self._on_file_history_load_more_requested
        )
        self.workspace_page.graph_view.graph_ready.connect(self._on_graph_ready)
        self.workspace_page.older_history_requested.connect(
            self._on_load_older_history
        )
        self.workspace_page.graph_view.reset_block_reason = self._controller.reset_block_reason
        self.workspace_page.graph_view.interactive_rebase_reason = self._controller.rebase_reason
        self.workspace_page.graph_view.bisect_reason = self._controller.rebase_reason
        self.workspace_page.graph_view.tree_requested.connect(self._open_repository_tree)
        self.workspace_page.graph_view.reset_requested.connect(self._open_reset)
        self.workspace_page.graph_view.interactive_rebase_requested.connect(self._open_interactive_rebase)
        self.workspace_page.graph_view.bisect_requested.connect(self._open_bisect)
        self.workspace_page.graph_view.amend_requested.connect(
            self._write_action(self._on_amend_requested)
        )
        self.workspace_page.graph_view.revert_requested.connect(
            self._write_action(self._on_revert_requested)
        )
        self.workspace_page.graph_view.cherry_pick_availability_requested.connect(
            self._controller.check_cherry_pick_availability
        )
        self.workspace_page.graph_view.cherry_pick_requested.connect(
            self._write_action(self._on_cherry_pick_requested)
        )
        self.commit_overlay.submitted.connect(
            self._write_action(self._on_commit_submitted)
        )
        self.diff_overlay.close_requested.connect(self._close_file_diff)
        self.search_overlay.search_requested.connect(self._on_search_requested)
        self.search_overlay.advanced_search_requested.connect(self._on_search_requested)
        self.search_overlay.reset_requested.connect(self._on_search_reset_requested)
        self.search_overlay.close_requested.connect(self._on_search_closed)
        self.search_overlay.load_more_requested.connect(
            self._on_search_load_more_requested
        )
        self.search_overlay.show_on_graph_requested.connect(
            self._on_search_show_on_graph_requested
        )
        self.partial_stage.hunk_action_requested.connect(
            self._write_action(self._on_hunk_action_requested)
        )

        self._controller.git_environment_ready.connect(self._on_git_environment_ready)
        self._controller.git_environment_failed.connect(self._on_git_environment_failed)
        self._controller.repository_opening.connect(self._on_repository_opening)
        self._controller.repository_opened.connect(self._on_repository_opened)
        self._controller.open_failed.connect(self._on_open_failed)
        self._controller.repository_init_started.connect(
            self._on_repository_init_started
        )
        self._controller.repository_initialized.connect(
            self._on_repository_initialized
        )
        self._controller.init_failed.connect(self._on_init_failed)
        self._controller.clone_failed.connect(self._on_clone_failed)
        self._controller.history_loading.connect(self._on_history_loading)
        self._controller.repository_loaded.connect(self._on_workspace_loaded)
        self._controller.local_refresh_applied.connect(self._on_local_refresh_applied)
        self._controller.local_refresh_failed.connect(self._on_local_refresh_failed)
        self._controller.manual_local_refresh_failed.connect(self._manual_refresh_refused)
        self._controller.load_failed.connect(self._on_load_failed)
        self._controller.older_history_loading.connect(
            self._on_older_history_loading
        )
        self._controller.older_history_loaded.connect(
            self._on_older_history_loaded
        )
        self._controller.older_history_failed.connect(
            self._on_older_history_failed
        )
        self._controller.search_started.connect(self._on_search_started)
        self._controller.search_loaded.connect(self._on_search_loaded)
        self._controller.search_failed.connect(self._on_search_failed)
        self._controller.repository_closed.connect(self._on_repository_closed)
        self._controller.commit_files_loading.connect(self._on_commit_files_loading)
        self._controller.commit_files_loaded.connect(self._on_commit_files_loaded)
        self._controller.commit_files_failed.connect(self._on_commit_files_failed)
        self._controller.file_diff_loading.connect(self._on_file_diff_loading)
        self._controller.file_diff_loaded.connect(self._on_file_diff_loaded)
        self._controller.file_diff_failed.connect(self._on_file_diff_failed)
        self._controller.comparison_loading.connect(self._on_comparison_loading)
        self._controller.comparison_loaded.connect(self._on_comparison_loaded)
        self._controller.comparison_failed.connect(self._on_comparison_failed)
        self._controller.branch_comparison_loaded.connect(self._on_branch_comparison_loaded)
        self._controller.branch_comparison_failed.connect(self._on_branch_comparison_failed)
        self._controller.comparison_diff_loading.connect(
            self._on_comparison_diff_loading
        )
        self._controller.comparison_diff_loaded.connect(
            self._on_comparison_diff_loaded
        )
        self._controller.comparison_diff_failed.connect(
            self._on_comparison_diff_failed
        )
        self._controller.file_history_loading.connect(self._on_file_history_loading)
        self._controller.file_history_loaded.connect(self._on_file_history_loaded)
        self._controller.file_history_failed.connect(self._on_file_history_failed)
        self._controller.file_history_diff_loading.connect(
            self._on_file_history_diff_loading
        )
        self._controller.file_history_diff_loaded.connect(
            self._on_file_history_diff_loaded
        )
        self._controller.file_history_diff_failed.connect(
            self._on_file_history_diff_failed
        )
        self._controller.changes_loading.connect(self._on_changes_loading)
        self._controller.changes_loaded.connect(self._on_changes_loaded)
        self._controller.changes_failed.connect(self._on_changes_failed)
        self._controller.operation_state_changed.connect(
            self._on_operation_state_changed
        )
        self._controller.revert_availability_changed.connect(
            self._on_revert_availability_changed
        )
        self._controller.operation_action_started.connect(
            self._on_operation_action_started
        )
        self._controller.operation_action_succeeded.connect(
            self._on_operation_action_succeeded
        )
        self._controller.operation_action_failed.connect(
            self._on_operation_action_failed
        )
        self._controller.conflict_mark_started.connect(
            self._on_conflict_mark_started
        )
        self._controller.conflict_resolution_finished.connect(
            self._on_conflict_resolution_finished
        )
        self._controller.changes_operation_started.connect(
            self._on_changes_operation_started
        )
        self._controller.changes_operation_succeeded.connect(
            self._on_changes_operation_succeeded
        )
        self._controller.changes_operation_failed.connect(
            self._on_changes_operation_failed
        )
        self._controller.partial_stage_succeeded.connect(
            self._on_partial_stage_succeeded
        )
        self._controller.stash_loading.connect(self._on_stash_loading)
        self._controller.stash_loaded.connect(self._on_stash_loaded)
        self._controller.stash_load_failed.connect(self._on_stash_load_failed)
        self._controller.stash_operation_started.connect(
            self._on_stash_operation_started
        )
        self._controller.stash_operation_succeeded.connect(
            self._on_stash_operation_succeeded
        )
        self._controller.stash_operation_failed.connect(
            self._on_stash_operation_failed
        )
        self._controller.stash_content_loading.connect(
            self._on_stash_content_loading
        )
        self._controller.stash_content_loaded.connect(
            self._on_stash_content_loaded
        )
        self._controller.stash_content_failed.connect(
            self._on_stash_content_failed
        )
        self._controller.discard_prepared.connect(self._on_discard_prepared)
        self._controller.discard_prepare_failed.connect(self._on_discard_prepare_failed)
        self._controller.amend_prepared.connect(self._on_amend_prepared)
        self._controller.amend_prepare_failed.connect(self._on_amend_prepare_failed)
        self._controller.commit_started.connect(self._on_commit_started)
        self._controller.commit_succeeded.connect(self._on_commit_succeeded)
        self._controller.commit_failed.connect(self._on_commit_failed)
        self._controller.branch_operation_started.connect(
            self._on_branch_operation_started
        )
        self._controller.branch_operation_succeeded.connect(
            self._on_branch_operation_succeeded
        )
        self._controller.branch_operation_failed.connect(
            self._on_branch_operation_failed
        )
        self._controller.tag_operation_started.connect(
            self._on_tag_operation_started
        )
        self._controller.tag_operation_succeeded.connect(
            self._on_tag_operation_succeeded
        )
        self._controller.tag_operation_failed.connect(
            self._on_tag_operation_failed
        )
        self._controller.remote_operation_waiting.connect(self._on_remote_operation_waiting)
        self._controller.remote_operation_cancelled.connect(self._on_remote_operation_cancelled)
        self._controller.remote_operation_started.connect(
            self._on_remote_operation_started
        )
        self._controller.remote_operation_succeeded.connect(
            self._on_remote_operation_succeeded
        )
        self._controller.remote_operation_failed.connect(
            self._on_remote_operation_failed
        )
        self._controller.remote_configuration_started.connect(
            self._on_remote_configuration_started
        )
        self._controller.remote_configuration_succeeded.connect(
            self._on_remote_configuration_succeeded
        )
        self._controller.remote_configuration_failed.connect(
            self._on_remote_configuration_failed
        )
        self._controller.identity_loading.connect(self._on_identity_loading)
        self._controller.identity_loaded.connect(self._on_identity_loaded)
        self._controller.identity_load_failed.connect(
            self._on_identity_load_failed
        )
        self._controller.identity_update_started.connect(
            self._on_identity_update_started
        )
        self._controller.identity_update_succeeded.connect(
            self._on_identity_update_succeeded
        )
        self._controller.identity_update_failed.connect(
            self._on_identity_update_failed
        )
        self._controller.worktree_diff_loading.connect(
            self._on_worktree_diff_loading
        )
        self._controller.worktree_diff_loaded.connect(
            self._on_worktree_diff_loaded
        )
        self._controller.worktree_diff_failed.connect(
            self._on_worktree_diff_failed
        )

    # --- действия пользователя ---

    def _choose_repository(self) -> None:
        if self._tab_host is not None:
            self._tab_host.choose_repository()
            return
        path = QFileDialog.getExistingDirectory(
            self,
            tr('Выберите папку Git-репозитория'),
            str(Path.home()),
        )
        if path:
            self._controller.open_repository(path)

    def _choose_new_repository(self) -> None:
        """Выбирает папку для нового репозитория и запускает Init (FR-REPO-08)."""
        path = QFileDialog.getExistingDirectory(
            self,
            tr('Выберите папку для нового Git-репозитория'),
            str(Path.home()),
        )
        if path:
            self._start_repository_init(path)

    def _show_clone_dialog(self) -> None:
        if self._tab_host is not None and self._tab_host.drop_in_progress:
            self.action_problem(tr('Дождитесь завершения открытия перетащенных папок и повторите.'))
            return
        if self._clone_dialog is not None:
            self._clone_dialog.raise_()
            return
        dialog = CloneRepositoryDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.clone_requested.connect(self._start_repository_clone)
        dialog.advanced_clone_requested.connect(self._start_repository_clone)
        dialog.finished.connect(self._forget_clone_dialog)
        self._clone_dialog = dialog
        dialog.open()

    def _forget_clone_dialog(self) -> None:
        self._clone_dialog = None

    def _start_repository_clone(self, source: str, destination: str, options=None) -> None:
        if self._tab_host is not None and self._tab_host.drop_in_progress:
            self.action_problem(tr('Дождитесь завершения открытия перетащенных папок и повторите.'))
            return
        dialog = self._clone_dialog
        if dialog is None or dialog.is_running:
            return
        if self._controller.clone_repository(source=source, destination=destination,
                **({'options': options} if options is not None else {})):
            dialog.start_clone(destination)
            self.statusBar().showMessage(tr('Клонирование репозитория…'))
        else:
            self.action_problem(tr('Клонирование не началось: дождитесь завершения текущей операции и повторите.'))

    def _on_clone_failed(self, failure: TaskFailure) -> None:
        self.start_screen.set_open_enabled(True)
        self.start_screen.set_opening(False)
        self.statusBar().showMessage(tr('Не удалось клонировать репозиторий.'))
        if self._clone_dialog is not None:
            self._clone_dialog.clone_failed(failure.exception)
        else:
            self._show_error(tr('Не удалось клонировать репозиторий'), failure.exception)

    def _start_repository_init(
        self, path: str, *, confirmed: bool = False
    ) -> None:
        """Запускает общий сценарий Init из любой точки входа (решение 60).

        ``confirmed=True`` используется только после показа диалога с полным
        путём; сама проверка непустой папки остаётся в Application Service.
        """
        if self._tab_host is not None and self._tab_host.drop_in_progress:
            self.action_problem(tr('Дождитесь завершения открытия перетащенных папок и повторите.'))
            return
        if self._tab_host is not None and self._controller.repository is not None:
            self._tab_host.begin_init(path, confirmed=confirmed)
        elif not self._controller.init_repository(path, confirmed=confirmed):
            self.action_problem(tr('Создание не началось: дождитесь завершения текущей операции и повторите.'))

    def _open_favorite_repository(self, entry) -> None:
        if self._tab_host is not None:
            self._tab_host.request_open_favorite(entry)

    def _add_recent_favorite_repository(self, path: str) -> None:
        if self._tab_host is not None:
            self._tab_host.request_add_recent_favorite(self, path)

    def _remove_favorite_repository(self, entry) -> None:
        if self._tab_host is not None:
            self._tab_host.remove_favorite(entry)

    def _open_recent_repository(self, path: str) -> None:
        """Открывает репозиторий из списка недавних, проверяя, что папка на месте.

        Перемещённый или удалённый репозиторий не должен приводить к падению:
        запись убирается из списка, показывается понятное сообщение, а
        приложение остаётся на стартовом экране.
        """
        if not _is_existing_directory(path):
            self._forget_recent_repository(path)
            self.statusBar().showMessage(
                tr('Репозиторий из списка недавних не найден.')
            )
            self._show_notice(
                tr('Репозиторий недоступен'),
                tr('Папка не найдена: {0}\n\nВозможно, репозиторий перемещён или удалён. Запись удалена из списка недавних репозиториев.', path),
            )
            return
        if self._tab_host is not None:
            self._tab_host.request_open(path)
        else:
            self._controller.open_repository(path)

    def _remember_recent_repository(self, path: str) -> None:
        """Добавляет путь в недавние (первым) и сразу сохраняет на диск."""
        repositories = self._settings.add_recent_repository(path)
        self._settings.sync()
        self.start_screen.set_recent_repositories(repositories)
        if self._tab_host is not None:
            self._tab_host.sync_recents()

    def _forget_recent_repository(self, path: str) -> None:
        repositories = self._settings.remove_recent_repository(path)
        self._settings.sync()
        self.start_screen.set_recent_repositories(repositories)
        if self._tab_host is not None:
            self._tab_host.sync_recents()

    def _open_settings_dialog(self) -> None:
        """Открывает диалог настроек; изменения применяются и сохраняются."""
        fetch_context = (self._tab_host.auto_fetch_coordinator.settings_context(self)
                         if self._tab_host is not None else {})
        dialog = SettingsDialog(history_limit=self._settings.history_limit(), parent=self,
                                theme=self._settings.theme(), accent=self._settings.accent(),
                                language=self._settings.language(),
                                auto_refresh_enabled=self._settings.auto_refresh_enabled(),
                                show_status_messages=self._settings.show_status_messages(),
                                **fetch_context)
        dialog.save_requested.connect(lambda: self._save_settings_dialog(dialog))
        dialog.exec()
        dialog.deleteLater()

    def _save_settings_dialog(self, dialog):
        """Persist the local draft before applying it, keeping the dialog alive."""
        from git_visualizer.presentation.accent import ACCENTS
        from git_visualizer.presentation.settings import MIN_HISTORY_LIMIT, MAX_HISTORY_LIMIT

        if self._closing or not self._active_tab():
            dialog.finish_apply(saved=False, message=tr('Контекст окна изменился. Откройте настройки заново.'))
            return
        from git_visualizer.localization import LANGUAGES
        target = (*dialog.general_selection(), dialog.selected_language())
        limit, enabled, show_status, theme, accent, language = target
        if not (MIN_HISTORY_LIMIT <= limit <= MAX_HISTORY_LIMIT and theme in ("light", "dark") and accent in ACCENTS and language in LANGUAGES):
            dialog.finish_apply(saved=False, message=tr('Проверьте значения настроек.'))
            return
        old = (self._settings.history_limit(), self._settings.auto_refresh_enabled(),
               self._settings.show_status_messages(), self._settings.theme(), self._settings.accent(), self._settings.language())

        def write(values):
            history, refresh, routine, appearance, color, locale = values
            self._settings.set_history_limit(history)
            self._settings.set_auto_refresh_enabled(refresh)
            self._settings.set_show_status_messages(routine)
            self._settings.set_theme(appearance)
            self._settings.set_accent(color)
            self._settings.set_language(locale)

        if target != old:
            write(target)
            if not self._settings.sync_checked():
                # Do not apply a draft that could not be persisted. Restore
                # the previous in-memory preference values as well.
                write(old)
                self._settings.sync()
                dialog.finish_apply(saved=False, message=tr('Не удалось записать настройки. Проверьте доступ к хранилищу.'))
                return

        dialog.set_apply_phase(tr('Применяем настройки…'), tr('Применяем настройки'))
        dialog.queue_apply(lambda: self._apply_saved_settings(dialog, target, old))

    def _apply_saved_settings(self, dialog, target, old):
        """Run QWidget operations on the GUI thread after the real save boundary."""
        limit, enabled, show_status, theme, accent, language = target
        from git_visualizer.localization import active_language

        def appearance_failed(error):
            import logging
            logging.getLogger(__name__).error("Failed to apply saved interface preferences",
                                             exc_info=(type(error), error, error.__traceback__))
            dialog.finish_apply(saved=False, message=tr('Настройки записаны, но не удалось применить их. Перезапустите приложение.'))

        def complete(saved=True, message=""):
            if self._tab_host is not None:
                dialog.adopt_auto_fetch_context(**self._tab_host.auto_fetch_coordinator.settings_context(self))
            dialog.finish_apply(saved=saved, message=(
                (tr('Настройки сохранены. Новый язык применится при следующем запуске.')
                 if language != active_language() else "")
                if saved else tr('Остальные настройки сохранены. ') + message))

        def after_appearance():
            choice = dialog.auto_fetch_selection()
            if self._tab_host is None or choice is None:
                complete()
                return
            # The coordinator may genuinely need a background destination proof
            # and a separate explicit confirmation while the Settings dialog stays open.
            dialog.set_apply_phase(tr('Сохраняем настройки авто-Fetch…'), tr('Сохраняем авто-Fetch'))
            dialog.queue_apply(lambda: self._tab_host.auto_fetch_coordinator.configure(
                self, choice, settings_dialog=dialog, on_finished=complete))

        try:
            if limit != old[0]:
                self._apply_history_limit(limit, persist=False)
            if self._tab_host is not None:
                self._tab_host.apply_status_message_visibility(show_status)
                self._tab_host.refresh_coordinator.set_enabled(enabled)
            else:
                self.statusBar().set_routine_visible(show_status)
                self.workspace_page.changes_panel.set_routine_visible(show_status)
            apply_theme(theme, accent, schedule_refresh=dialog.queue_apply,
                        on_finished=after_appearance, on_failed=appearance_failed)
        except Exception as error:
            appearance_failed(error)

    def invalidate_auto_fetch_lease(self):
        if isinstance(self._branch_review_dialog, LeaseDialog):
            self._branch_review_dialog.close()

    def _apply_history_limit(self, limit: int, *, persist=True) -> None:
        """Сохраняет лимит загрузки коммитов и передаёт его контроллеру."""
        if persist:
            self._settings.set_history_limit(limit)
            self._settings.sync()
        if self._tab_host is not None:
            self._tab_host.apply_history_limit(limit)
        else:
            self._controller.set_history_limit(limit)
        self.statusBar().showMessage(tr('Лимит загрузки коммитов: {0}.', limit))

    # --- настройки remote ---

    def _open_remote_settings_dialog(self) -> None:
        """Открывает окно управления remote текущего репозитория."""
        if self._controller.repository is None:
            return
        existing = self._remote_settings_dialog
        if existing is not None:
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return
        data = self.workspace_page.workspace_data
        if data is None:
            self.action_problem(
                tr('Данные репозитория ещё загружаются: повторите через мгновение.')
            )
            return

        dialog = RemoteSettingsDialog(remotes=data.remotes, parent=self)
        dialog.add_requested.connect(
            self._write_action(self._on_remote_add_requested, owner=dialog)
        )
        dialog.edit_requested.connect(
            self._write_action(self._on_remote_edit_requested, owner=dialog)
        )
        dialog.remove_requested.connect(
            self._write_action(self._on_remote_remove_requested, owner=dialog)
        )
        dialog.finished.connect(self._on_remote_settings_dialog_finished)
        self._remote_settings_dialog = dialog
        dialog.show()
        dialog.raise_()

    def _close_remote_settings_dialog(self) -> None:
        """Закрывает окно настроек remote (смена или закрытие репозитория)."""
        dialog = self._remote_settings_dialog
        self._remote_settings_dialog = None
        self._pending_remote_configuration_refresh = False
        if dialog is not None:
            dialog.close_for_owner()
            dialog.deleteLater()

    def _on_remote_settings_dialog_finished(self, _result: int) -> None:
        self._remote_settings_dialog = None

    def _on_remote_add_requested(self, name: str, url: str) -> None:
        if self._controller.repository is None:
            return
        if not self._controller.add_remote(name, url):
            self._announce_remote_configuration_busy()

    def _on_remote_edit_requested(
        self, name: str, new_name: str, url: str
    ) -> None:
        if self._controller.repository is None:
            return
        if not self._controller.edit_remote(
            name, new_name=new_name, url=url
        ):
            self._announce_remote_configuration_busy()

    def _on_remote_remove_requested(self, name: str) -> None:
        if self._controller.repository is None:
            return
        if not self._controller.remove_remote(name):
            self._announce_remote_configuration_busy()

    def _announce_remote_configuration_busy(self) -> None:
        message = tr('Другая операция Git уже выполняется…')
        dialog = self._remote_settings_dialog
        if dialog is not None:
            dialog.set_busy(False)
            dialog.show_status(message, error=True)
        self.action_problem(message)

    def _on_remote_configuration_started(
        self, context: RemoteConfigurationContext
    ) -> None:
        self._pending_remote_configuration_refresh = False
        text = remote_configuration_progress_text(context)
        dialog = self._remote_settings_dialog
        if dialog is not None:
            dialog.set_busy(True, text)
        self.workspace_page.set_busy(True, text)
        self.statusBar().showMessage(text)

    def _on_remote_configuration_succeeded(
        self, result: RemoteConfigurationResult
    ) -> None:
        if self._tab_host is not None:
            self._tab_host.auto_fetch_coordinator.configuration_changed(self)
        text = remote_configuration_result_text(result)
        dialog = self._remote_settings_dialog
        if dialog is not None:
            dialog.set_remotes(
                result.remotes,
                selected=result.new_name or result.remote_name,
            )
            dialog.show_status(text)
            # Кнопки вернутся после того, как контроллер перечитает репозиторий:
            # иначе можно запустить вторую правку параллельно с обновлением.
            self._pending_remote_configuration_refresh = True
        self.statusBar().showMessage(text)

    def _on_remote_configuration_failed(
        self, context: RemoteConfigurationContext, failure: TaskFailure
    ) -> None:
        self._pending_remote_configuration_refresh = False
        self.workspace_page.set_busy(False)
        if self._tab_host is not None:
            # A failed multi-command edit can still have changed config.
            self._tab_host.auto_fetch_coordinator.configuration_changed(self)
        title = remote_configuration_error_title(context)
        message = remote_configuration_user_message(
            failure.exception, context=context
        )
        dialog = self._remote_settings_dialog
        if dialog is not None:
            dialog.set_busy(False)
            dialog.show_status(f"{title}.", error=True)
        self.statusBar().showMessage(f"{title}.")
        self._show_error(title, failure.exception, message=message)

    # --- Git Identity ---

    def _open_identity_dialog(self) -> None:
        """Открывает немодальное окно Git Identity для открытого репозитория."""
        if self._controller.repository is None:
            return
        existing = self._identity_dialog
        if existing is not None:
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return

        dialog = IdentityDialog(parent=self)
        dialog.local_save_requested.connect(
            self._write_action(self._on_local_identity_save_requested, owner=dialog)
        )
        dialog.global_save_requested.connect(
            self._write_action(self._on_global_identity_save_requested, owner=dialog, exclusive=True)
        )
        dialog.finished.connect(self._on_identity_dialog_finished)
        self._identity_dialog = dialog
        dialog.show()
        dialog.raise_()
        if not self._controller.load_identity():
            dialog.show_status(
                tr('Git Identity уже загружается: дождитесь завершения.'),
                error=True,
            )

    def _close_identity_dialog(self) -> None:
        """Закрывает окно Identity (смена или закрытие репозитория)."""
        dialog = self._identity_dialog
        self._identity_dialog = None
        if dialog is not None:
            dialog.close_for_owner()
            dialog.deleteLater()

    def _on_identity_dialog_finished(self, _result: int) -> None:
        self._identity_dialog = None

    def _on_local_identity_save_requested(self, name: str, email: str) -> None:
        if self._controller.repository is None:
            return
        if not self._controller.update_local_identity(name, email):
            self._announce_identity_busy()

    def _on_global_identity_save_requested(self, name: str, email: str) -> None:
        if self._controller.repository is None:
            return
        if not self._controller.update_global_identity(name, email):
            self._announce_identity_busy()

    def _announce_identity_busy(self) -> None:
        message = tr('Другая операция Git уже выполняется…')
        dialog = self._identity_dialog
        if dialog is not None:
            dialog.set_busy(False)
            dialog.show_status(message, error=True)
        self.action_problem(message)

    def _on_identity_loading(self) -> None:
        text = tr('Чтение Git Identity…')
        dialog = self._identity_dialog
        if dialog is not None:
            dialog.set_busy(True, text)
        self.statusBar().showMessage(text)

    def _on_identity_loaded(self, identity: GitIdentity) -> None:
        dialog = self._identity_dialog
        if dialog is None:
            return
        dialog.set_identity(identity)
        dialog.set_busy(False)
        dialog.show_status(tr('Git Identity прочитан.'))
        self.statusBar().showMessage(tr('Git Identity прочитан.'))

    def _on_identity_load_failed(self, failure: TaskFailure) -> None:
        # Окно уже закрыли — фоновый результат больше не нужен, модальный
        # диалог ошибки не открываем.
        if self._identity_dialog is None:
            return
        self._identity_dialog.set_busy(False)
        self._identity_dialog.show_status(
            tr('Не удалось прочитать Git Identity.'), error=True
        )
        self.statusBar().showMessage(tr('Не удалось прочитать Git Identity.'))
        self._show_error(tr('Не удалось прочитать Git Identity'), failure.exception)

    def _on_identity_update_started(self, scope: IdentityScope) -> None:
        text = identity_update_progress_text(scope)
        dialog = self._identity_dialog
        if dialog is not None:
            dialog.set_busy(True, text)
        self.workspace_page.set_busy(True, text)
        self.statusBar().showMessage(text)

    def _on_identity_update_succeeded(
        self, result: IdentityUpdateResult
    ) -> None:
        text = identity_update_result_text(result.scope)
        dialog = self._identity_dialog
        if dialog is not None:
            dialog.set_identity(result.identity)
            dialog.set_busy(False)
            dialog.show_status(text)
        self.workspace_page.set_busy(False)
        self.statusBar().showMessage(text)

    def _on_identity_update_failed(
        self, _scope: IdentityScope, failure: TaskFailure
    ) -> None:
        dialog = self._identity_dialog
        self.workspace_page.set_busy(False)
        error = failure.exception
        if isinstance(error, IdentityWriteError):
            if dialog is not None and error.identity is not None:
                dialog.set_identity(error.identity)
            message = identity_write_error_message(error)
        elif isinstance(error, IdentityRefreshError):
            message = identity_refresh_error_message(error)
        else:
            message = user_message(error)
        if dialog is not None:
            dialog.set_busy(False)
            dialog.show_status(message, error=True)
        self.statusBar().showMessage(tr('Не удалось сохранить Git Identity.'))
        if dialog is not None:
            self._show_error(tr('Не удалось сохранить Git Identity'), error, message=message)
        else:
            self.action_problem(message, title=tr('Не удалось сохранить Git Identity'))

    # --- положение графа ---

    def _apply_preferred_graph_view(
        self, previous: GraphViewState | None = None
    ) -> None:
        """Восстанавливает положение графа после загрузки истории.

        ``previous`` — положение до перезагрузки данных в текущей сессии: оно
        важнее сохранённого при запуске, чтобы обновление истории, коммит или
        смена ветки не сбрасывали вид. При открытии нового репозитория
        ``previous`` нет, и применяется положение из прошлого запуска.
        """
        state = previous or self._preferred_graph_view
        if state is None:
            return
        if not self.workspace_page.graph_view.restore_view_state(state):
            return
        self._preferred_graph_view = self.workspace_page.graph_view.view_state()

    def _remember_graph_view(self) -> None:
        """Сохраняет положение графа текущего репозитория; без графа — ничего."""
        repository_path = self._current_repository_path
        if repository_path is None:
            return
        view_state = self.workspace_page.graph_view.view_state()
        if view_state is None:
            return
        self._preferred_graph_view = view_state
        self._settings.set_graph_view_state(repository_path, view_state)

    def _save_settings(self) -> None:
        """Сохраняет геометрию, панели и точное положение графа при закрытии."""
        if self._tab_host is None:
            self._settings.set_window_geometry(self.saveGeometry())
        main_state, body_state = self.workspace_page.panel_state()
        self._settings.set_main_splitter_state(main_state)
        self._settings.set_body_splitter_state(body_state)
        # Положение снимается при закрытии: панорамирование не испускает сигналов,
        # поэтому отдельное отслеживание каждого сдвига не нужно (и было бы шумным).
        self._remember_graph_view()
        self._settings.sync()

    def _open_reset(self, oid):
        if self._reset_dialog is not None:
            self._reset_dialog.show()
            self._reset_dialog.raise_()
            self._reset_dialog.activateWindow()
            return
        view = self._controller.open_reset(oid)
        if view is None:
            return
        dialog = self._reset_dialog = ResetDialog(self._controller, view, oid, self)
        def closed():
            self._reset_dialog = None
            self.workspace_page.graph_view.setFocus()
        dialog.finished.connect(closed)
        dialog.show()
        dialog.mode.setFocus()

    def _open_repository_tree(self, oid):
        if self._repository_tree_dialog is not None:
            self._repository_tree_dialog.show()
            self._repository_tree_dialog.raise_()
            self._repository_tree_dialog.activateWindow()
            return
        view = self._controller.open_repository_tree(oid)
        if view is None:
            return
        dialog = self._repository_tree_dialog = RepositoryTreeDialog(self._controller, view, oid, self)
        dialog.file_requested.connect(lambda path: self._open_snapshot_from_tree(dialog, path))

        def closed():
            if self._snapshot_file_dialog is not None and self._snapshot_file_dialog.parent() is dialog:
                self._snapshot_file_dialog.close()
            self._repository_tree_dialog = None
            self.workspace_page.graph_view.setFocus()

        dialog.finished.connect(closed)
        dialog.start()

    def _activate_snapshot_file(self):
        if self._snapshot_file_dialog is None:
            return False
        self._snapshot_file_dialog.raise_()
        self._snapshot_file_dialog.activateWindow()
        return True

    def _open_snapshot_from_tree(self, tree_dialog, path):
        if tree_dialog is not self._repository_tree_dialog or self._activate_snapshot_file():
            return
        source = self._controller.snapshot_from_tree(tree_dialog.view, path)
        self._show_snapshot_file(source, tree_dialog, tree_dialog.tree)

    def _open_snapshot_from_change(self, commit_oid, change):
        if self._activate_snapshot_file():
            return
        source = self._controller.snapshot_from_change(commit_oid, change)
        self._show_snapshot_file(source, self, self.workspace_page.details_panel.files_tree)

    def _show_snapshot_file(self, source, parent, initiator):
        if source is None:
            self.action_problem(tr('Файл больше недоступен в выбранном снимке.'))
            return
        view, target = source
        dialog = self._snapshot_file_dialog = SnapshotFileDialog(self._controller, view, target, parent)
        dialog.show_on_graph_requested.connect(self._on_blame_show_on_graph_requested)
        dialog.reveal_cancelled.connect(self._cancel_pending_blame)

        def closed():
            self._cancel_pending_blame(view)
            self._snapshot_file_dialog = None
            if parent.isVisible():
                initiator.setFocus()

        dialog.finished.connect(closed)
        dialog.start()

    def _open_reflog(self) -> None:
        if self._controller.repository is None:
            return
        if self._reflog_dialog is not None:
            self._reflog_dialog.raise_()
            self._reflog_dialog.activateWindow()
            return
        dialog = ReflogDialog(self._controller, self)
        self._reflog_dialog = dialog
        def closed():
            self._reflog_dialog = None
            self.workspace_page.graph_view.setFocus()
        dialog.finished.connect(closed)
        dialog.start()

    def _refresh_history(self) -> None:
        if self._controller.repository is None:
            return
        if self._tab_host is not None and self._tab_host.request_local_refresh(self, self._controller.refresh):
            return
        if not self._controller.refresh():
            self.action_problem(tr('История уже загружается…'))

    def _close_repository(self) -> None:
        if self._tab_host is not None:
            self._tab_host.request_close_pane(self)
        else:
            self._controller.close_repository()

    def _refresh_changes(self) -> None:
        """Ручное обновление состояния рабочей директории (кнопка панели Changes)."""
        if self._controller.repository is None:
            return
        if self._tab_host is not None and self._tab_host.request_local_refresh(self, self._controller.load_changes):
            return
        if not self._controller.load_changes():
            self.action_problem(tr('Изменения уже загружаются…'))

    # --- состояние окружения Git ---

    def _on_git_environment_ready(self, environment) -> None:
        self.start_screen.show_git_environment(environment)
        if not self._start_screen_is_idle():
            return
        if environment.is_supported:
            self.statusBar().showMessage(
                tr('Git {0} — версия поддерживается.', environment.version_text)
            )
        else:
            self.statusBar().showMessage(
                tr('Версия Git {0} ниже минимальной ({1}).', environment.version_text, environment.minimum_text)
            )

    def _on_git_environment_failed(self, failure: TaskFailure) -> None:
        self.start_screen.show_git_error(user_message(failure.exception))
        if self._start_screen_is_idle():
            self.statusBar().showMessage(tr('Не удалось проверить Git.'))

    def _start_screen_is_idle(self) -> bool:
        """Стартовый экран виден и не занят открытием репозитория."""
        return (
            self.stack.currentWidget() is self.start_screen
            and self._controller.repository is None
            and self.start_screen.open_button.isEnabled()
        )

    # --- открытие и закрытие репозитория ---

    @property
    def initial_workspace_waiting(self) -> bool:
        return self._initial_workspace_waiting

    def _stop_initial_workspace_wait(self) -> None:
        if not self._initial_workspace_waiting:
            return
        self._initial_workspace_waiting = False
        self.workspace_page.setEnabled(True)
        self.stack.layout().setStackingMode(QStackedLayout.StackingMode.StackOne)

    def _reveal_initial_workspace(self) -> None:
        # graph_ready may arrive inside set_workspace_data (small or empty
        # history). Complete layout/camera restore before revealing it.
        if (not self._initial_workspace_waiting or self._closing or
                self._workspace_update_in_progress or self.workspace_page.graph_view.is_building or
                self.workspace_page.workspace_data is None or self._controller.repository is None):
            return
        if self._tab_host is not None and not self._tab_host.is_first_start_owner(self):
            return
        self._stop_initial_workspace_wait()
        self.stack.setCurrentWidget(self.workspace_page)
        self.start_screen.set_open_enabled(True)
        self.start_screen.set_opening(False)
        self.initial_workspace_ready.emit()

    def _on_repository_opening(self, path: str) -> None:
        self._stop_initial_workspace_wait()
        if self._branch_review_dialog:
            self._branch_review_dialog.close()
        if self._reset_dialog:
            self._reset_dialog.close()
        if self._reflog_dialog:
            self._reflog_dialog.close()
        if self._snapshot_file_dialog:
            self._snapshot_file_dialog.close()
        if self._repository_tree_dialog:
            self._repository_tree_dialog.close()
        self._pending_rebase_status = None
        self._amend_reload_head = None
        self._hide_diff_overlay()
        self.commit_overlay.hide_overlay()
        self._close_remote_settings_dialog()
        self._close_identity_dialog()
        self._pending_worktree_diff_refresh = None
        self._changes_operation = None
        self._partial_operation = None
        self._operation_state = None
        self.operation_dialog.set_snapshot(None, ())
        self._pending_stash_success = None
        self._pending_stash_partial = None
        self._stash_status_holds = False
        self._reset_branch_operation()
        self._pending_workspace_status = None
        self._initial_advanced_clone = None
        self._guarded_clone_changes = False
        self._pending_merge_status = None
        self._pending_reveal = None
        self._blame_history_read_view = None
        self._reset_search()
        self._reset_comparison_state()
        self._reset_file_history_state()
        self._workspace_update_in_progress = False
        self._reset_remote_operation()
        # Запоминаем вид до очистки: пользователь мог закрыть/сменить репозиторий,
        # а затем выйти из приложения — положение графа не должно потеряться.
        self._remember_graph_view()
        self._settings.sync()
        self._current_repository_path = None
        self._preferred_graph_view = None
        self.workspace_page.clear()
        self.stack.setCurrentWidget(self.start_screen)
        self.start_screen.set_open_enabled(False)
        self.start_screen.set_opening(True)
        self.statusBar().showMessage(tr('Открытие репозитория: {0}…', path))

    def _on_repository_opened(self, repository: Repository) -> None:
        if self._clone_dialog is not None and self._clone_dialog.is_running:
            self._pending_workspace_status = tr('Репозиторий клонирован в «{0}».', repository.path)
            self._initial_advanced_clone = self._controller.clone_summary
            self._clone_dialog.clone_succeeded()
        self._current_repository_path = str(repository.path)
        self.setWindowTitle(f"{_WINDOW_TITLE} — {repository.name}")
        self.workspace_page.set_repository(repository)
        first_start = self._tab_host is None or self._tab_host.is_first_start_owner(self)
        if first_start and self.stack.currentWidget() is self.start_screen:
            self._initial_workspace_waiting = True
            # Give the underlying graph real viewport geometry for its first
            # fit while keeping the opaque launcher in front. It cannot
            # receive focus or writes in this intermediate state.
            self.workspace_page.setEnabled(False)
            self.stack.layout().setStackingMode(QStackedLayout.StackingMode.StackAll)
            self.start_screen.raise_()
            self.start_screen.set_open_enabled(False)
            self.start_screen.set_opening(True)
            self.start_screen.set_opening_stage(tr('Читаем историю'), tr('Читаем данные Git'))
            if self._tab_host is not None:
                self._tab_host._sync_open_controls()
        else:
            self.stack.setCurrentWidget(self.workspace_page)
            self.start_screen.set_open_enabled(True)
            self.start_screen.set_opening(False)
        # Недавние обновляются первыми: это заодно чистит положения графов,
        # выпавших из списка, после чего читаем положение текущего репозитория.
        self._remember_recent_repository(self._current_repository_path)
        self._preferred_graph_view = self._settings.graph_view_state(
            self._current_repository_path
        )
        self.statusBar().showMessage(tr('Загрузка истории…'))

    def _on_repository_init_started(self, path: str) -> None:
        """Сбрасывает прежнее состояние и показывает ход создания репозитория."""
        self._on_repository_opening(path)
        self.statusBar().showMessage(tr('Создание репозитория: {0}…', path))

    def _on_repository_initialized(self, repository: Repository) -> None:
        """Открывает только что созданный репозиторий штатным сценарием."""
        # Сообщение о создании сохраняется до конца загрузки истории, а не
        # затирается промежуточным «Загрузка истории…».
        self._pending_workspace_status = tr('Репозиторий создан: {0}', repository.path)
        self._on_repository_opened(repository)

    def _on_init_failed(self, failure: TaskFailure) -> None:
        """Подтверждает непустую/отсутствующую папку либо показывает отказ."""
        self.stack.setCurrentWidget(self.start_screen)
        self.start_screen.set_open_enabled(True)
        self.start_screen.set_opening(False)
        error = failure.exception
        if isinstance(error, InitConfirmationRequiredError):
            self.statusBar().showMessage(tr('Ожидание подтверждения создания репозитория…'))
            if self._confirm_repository_init(error):
                if self._tab_host is not None:
                    QTimer.singleShot(0, lambda: self._start_repository_init(str(error.path), confirmed=True))
                else:
                    self._start_repository_init(str(error.path), confirmed=True)
            else:
                self.statusBar().showMessage(tr('Создание репозитория отменено.'))
            return
        self.statusBar().showMessage(tr('Не удалось создать Git-репозиторий.'))
        self._show_error(tr('Не удалось создать Git-репозиторий'), error)

    def _confirm_repository_init(
        self, error: InitConfirmationRequiredError
    ) -> bool:
        """Спрашивает разрешение с полным путём; по умолчанию выбрано «Нет»."""
        if self._closing:
            return False
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr('Создать Git-репозиторий?'))
        if error.reason == INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY:
            box.setText(
                tr('В папке уже есть файлы:\n«{0}»\n\nСоздать внутри неё Git-репозиторий (папку «.git»)? Существующие файлы не будут удалены или перезаписаны.', error.path)
            )
        else:
            box.setText(
                tr('Папка ещё не существует:\n«{0}»\n\nСоздать её и Git-репозиторий внутри? Существующие файлы не будут изменены.', error.path)
            )
        box.setStandardButtons(
            QMessageBox.StandardButton.No | QMessageBox.StandardButton.Yes
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.setEscapeButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _on_open_failed(self, failure: TaskFailure) -> None:
        self.stack.setCurrentWidget(self.start_screen)
        self.start_screen.set_open_enabled(True)
        self.start_screen.set_opening(False)
        self._operation_state = None
        self.operation_dialog.set_snapshot(None, ())
        self.statusBar().showMessage(tr('Не удалось открыть репозиторий.'))
        error = failure.exception
        if isinstance(error, NotAGitRepositoryError):
            # Решение 60: та же проверка и тот же сценарий Init, без автоматической
            # инициализации. Путь берётся из ошибки открытия.
            self._show_error(
                tr('Не удалось открыть репозиторий'),
                error,
                init_suggestion_path=error.path,
            )
            return
        self._show_error(tr('Не удалось открыть репозиторий'), error)

    def _on_repository_closed(self) -> None:
        self._stop_initial_workspace_wait()
        if self._branch_review_dialog:
            self._branch_review_dialog.close()
        if self._reset_dialog:
            self._reset_dialog.close()
        if self._reflog_dialog:
            self._reflog_dialog.close()
        if self._snapshot_file_dialog:
            self._snapshot_file_dialog.close()
        if self._repository_tree_dialog:
            self._repository_tree_dialog.close()
        self._pending_rebase_status = None
        self._amend_reload_head = None
        self._hide_diff_overlay()
        self.commit_overlay.hide_overlay()
        self._close_remote_settings_dialog()
        self._close_identity_dialog()
        self._pending_worktree_diff_refresh = None
        self._changes_operation = None
        self._partial_operation = None
        self._operation_state = None
        self.operation_dialog.set_snapshot(None, ())
        self._pending_stash_success = None
        self._pending_stash_partial = None
        self._stash_status_holds = False
        self._reset_branch_operation()
        self._pending_workspace_status = None
        self._pending_merge_status = None
        self._pending_reveal = None
        self._blame_history_read_view = None
        self._reset_search()
        self._reset_comparison_state()
        self._reset_file_history_state()
        self._workspace_update_in_progress = False
        self._reset_remote_operation()
        # Закрытие репозитория не должно стирать положение графа: при следующем
        # открытии картинка восстанавливается такой же, как была.
        self._remember_graph_view()
        self._settings.sync()
        self._current_repository_path = None
        self._preferred_graph_view = None
        self.workspace_page.clear()
        self.stack.setCurrentWidget(self.start_screen)
        self.start_screen.set_open_enabled(True)
        self.start_screen.set_opening(False)
        self.setWindowTitle(_WINDOW_TITLE)
        self.statusBar().showMessage(tr('Репозиторий закрыт.'))

    # --- загрузка истории ---

    def _on_history_loading(self) -> None:
        if self._branch_comparison_refs is not None:
            self._close_comparison_overlay()
        self._cancel_search_view()
        self.search_overlay.invalidate_results()
        self.workspace_page.graph_view.set_revert_disabled_reason(tr('Загрузка истории…'))
        self.workspace_page.set_busy(True,phrases=(tr('Читаем историю'),tr('Читаем данные Git')))
        if self._initial_workspace_waiting:
            self.start_screen.set_opening_stage(tr('Читаем историю'),tr('Читаем данные Git'))
        self.statusBar().showMessage(tr('Загрузка истории…'))

    def _manual_refresh_refused(self, unavailable):
        self.action_problem(tr('Безопасное локальное чтение недоступно при текущей конфигурации Git.')
                            if unavailable else tr('Не удалось обновить данные. Повторите обновление.'),
                            title=tr('Обновление не выполнено'))

    def _on_local_refresh_failed(self, unavailable: bool) -> None:
        self._auto_refresh_unavailable = unavailable
        self._auto_refresh_failed = True
        message = (tr('Автообновление недоступно: безопасная локальная конфигурация не подтверждена. Можно обновить вручную.') if unavailable else tr('Не удалось обновить'))
        self.statusBar().show_important_message(message)
        self.workspace_page.changes_panel.status_label.setText(message + tr(' (последние данные)'))

    def _on_local_refresh_applied(self, result) -> None:
        previously_unavailable = self._auto_refresh_failed
        self._auto_refresh_unavailable = False
        self._auto_refresh_failed = False
        data = result.workspace
        page = self.workspace_page
        previous = page.workspace_data
        if self._tab_host is not None:
            self._tab_host.auto_fetch_coordinator.observe_remotes(self)
        selection = page.selected_commit_hash
        if previous != data:
            graph = page.graph_view
            view = graph.view_state()
            self._workspace_update_in_progress = True
            try:
                page.set_workspace_data(data, preserve_selection=True,
                                        rebuild_graph=result.graph_changed, local_refresh=True)
                if previous is None or previous.branches != data.branches:
                    self.search_overlay.set_branches(data.branches, preserve_missing=True)
                if result.graph_changed:
                    if view is not None:
                        graph.restore_view_state(view)
                    if self._compare_base_hash:
                        page.set_compare_base(self._compare_base_hash)
                if self._remote_settings_dialog is not None:
                    self._remote_settings_dialog.set_remotes(data.remotes)
            finally:
                self._workspace_update_in_progress = False
        panel = page.changes_panel
        if panel.stash_entries != result.stashes:
            prior_stash = panel.selected_stash_entry
            panel.set_stash_entries(result.stashes)
            if prior_stash is not None and panel.selected_stash_entry is None:
                panel.set_stash_status(tr('Выбранная запись Stash недоступна'))
        self._update_stash_context()
        if result.diff_target is not None and self._open_worktree_diff == result.diff_target:
            if result.diff is None or not panel.selected_file:
                self.partial_stage.clear()
                path, staged = result.diff_target
                self.diff_overlay.show_worktree_error(ChangedFile(path=path), staged,
                                                      tr('Выбранное изменение недоступно'))
                self._open_worktree_diff = None
                self._last_worktree_diff = None
                self.statusBar().showMessage(tr('Выбранное изменение недоступно'))
            elif result.diff != self._last_worktree_diff:
                self._on_worktree_diff_loaded(*result.diff_target, result.diff)
        if self.commit_overlay.amend_head not in (None, data.repository.head_commit):
            self.commit_overlay.set_amend_blocked(True)
        reason = None
        if not data.repository.head_commit:
            reason = RevertUnavailableError('no_head')
        elif not data.repository.current_branch:
            reason = RevertUnavailableError('detached_head')
        self._on_revert_availability_changed(reason)
        if selection and not any(c.hash == selection for c in data.commits):
            self.statusBar().show_important_message(tr('Выбранный коммит недоступен в загруженной истории'))
        elif previously_unavailable:
            self.statusBar().showMessage(tr('Локальные данные обновлены'))

    def _on_workspace_loaded(self, data: WorkspaceData) -> None:
        if self._tab_host is not None:
            self._tab_host.auto_fetch_coordinator.observe_remotes(self)
        # Положение графа до перезагрузки: сохраняем его, чтобы обновление истории
        # или смена HEAD не сбрасывали вид на «вписать заново».
        graph = self.workspace_page.graph_view
        previous_view = graph.view_state()
        amend_head = self._amend_reload_head
        self._amend_reload_head = None
        selection = self.selected_commit_hash if amend_head is not None else None
        if (
            amend_head is not None
            and selection == amend_head
            and self._amend_replace_selection
        ):
            selection = data.repository.head_commit
        if self.commit_overlay.amend_head not in (None, data.repository.head_commit):
            self.commit_overlay.hide_overlay()
        self._workspace_update_in_progress = True
        if self._initial_workspace_waiting:
            self.start_screen.set_opening_stage(tr('Строим граф'),tr('Рисуем связи'))
        try:
            self.workspace_page.set_workspace_data(data,responsive_build=self._initial_workspace_waiting)
            self.search_overlay.set_branches(data.branches)
            self.search_overlay.finish_refresh(True)
            if selection is not None:
                graph.select_commit(selection, emit_signal=True)
            # Полная загрузка могла обогнать незавершённую догрузку страницы
            # (контроллер отбрасывает её результат по сессии): снимаем её индикацию.
            self.workspace_page.set_history_loading(False)
            self.workspace_page.set_busy(False)
            if self._remote_settings_dialog is not None:
                self._remote_settings_dialog.set_remotes(data.remotes)
            if self._pending_remote_configuration_refresh:
                self._pending_remote_configuration_refresh = False
                if self._remote_settings_dialog is not None:
                    self._remote_settings_dialog.set_busy(False)
            self._apply_preferred_graph_view(previous_view)
        finally:
            self._workspace_update_in_progress = False
        self._reveal_initial_workspace()
        # Статус рабочей директории — отдельный запрос: он меняется независимо от HEAD.
        clone = self._initial_advanced_clone
        self._initial_advanced_clone = None
        if clone is not None:
            self._guarded_clone_changes = True
            self._controller.load_changes(guarded_clone=True)
            scope = tr('Одна ветка.') if clone.single else tr('Все ветки.')
            history = (tr('История shallow.') if clone.shallow else
                       tr('Полная история в выбранной области (короткая история не обязательно shallow).'))
            show_action_feedback(self, tr('Клонирование завершено'),
                scope+" "+history+tr(' LFS payload не скачивался; указатели сохранены.'))
        else:
            self._controller.load_changes()
        self._update_stash_context()
        self._ensure_stashes_loaded()
        if self._pending_workspace_status is not None:
            self.statusBar().showMessage(self._pending_workspace_status)
            self._pending_workspace_status = None
        elif data.commits:
            message = (
                tr('Коммитов загружено: {0}. Веток: {1}.', len(data.commits), len(data.branches))
            )
            if data.has_more_history:
                # Пользователь должен знать, что граф — не вся история (FR-HIST-07).
                message = (
                    tr('Коммитов загружено: {0} — показаны последние, есть более старая история. Веток: {1}.', len(data.commits), len(data.branches))
                )
            self.statusBar().showMessage(message)
        else:
            self.statusBar().showMessage(
                tr('В репозитории пока нет коммитов. Создайте первый коммит в Git, затем обновите историю.')
            )
        self._apply_pending_remote_result()
        # Переход продолжается на следующей итерации цикла: текущая задача
        # загрузки ещё держит ключ TaskRunner до сигнала finished.
        QTimer.singleShot(0, self._continue_pending_reveal)

    def _on_load_failed(self, failure: TaskFailure) -> None:
        self._amend_reload_head = None
        self._pending_workspace_status = None
        self._pending_merge_status = None
        self._cancel_pending_blame(message=tr('Не удалось обновить историю.'))
        self._pending_reveal = None
        self._reset_branch_operation()
        self._reset_comparison_state()
        if self._pending_remote_configuration_refresh:
            self._pending_remote_configuration_refresh = False
            dialog = self._remote_settings_dialog
            if dialog is not None:
                dialog.set_busy(False)
                dialog.show_status(
                    tr('Не удалось обновить список remote.'), error=True
                )
        self.workspace_page.set_busy(False)
        self.workspace_page.set_history_loading(False)
        if self._pending_remote_result is not None:
            self.workspace_page.top_bar.show_remote_result(
                tr('Сетевая операция выполнена, но обновить историю не удалось.'),
                short_text=tr('История не обновлена'),error=True)
        self.search_overlay.finish_refresh(False)
        self.statusBar().showMessage(tr('Не удалось загрузить историю.'))
        if self.workspace_page.workspace_data is None:
            self.workspace_page.graph_view.show_history_unavailable()
        if self._initial_workspace_waiting:
            self._stop_initial_workspace_wait()
            # Repository identity was already proven. Failed history reading
            # must not hide the guarded workspace (e.g. Git Config needed to
            # diagnose an invalid log setting). Do not advertise graph_ready.
            if self._controller.repository is not None and not self._closing:
                self.stack.setCurrentWidget(self.workspace_page)
            self.start_screen.set_open_enabled(True)
            self.start_screen.set_opening(False)
            self.initial_workspace_failed.emit()
        self._show_error(tr('Не удалось загрузить историю'), failure.exception)

    def _on_load_older_history(self) -> None:
        """Догружает страницу более старой истории по кнопке уведомления."""
        if self._controller.repository is None:
            return
        if not self._controller.load_more_history():
            self.action_problem(
                tr('История уже загружается или загружена полностью.')
            )

    def _on_older_history_loading(self) -> None:
        self.workspace_page.set_history_loading(True)
        pending = self._pending_reveal
        if pending is not None and not pending.is_tag:
            # Прогресс перехода к коммиту из поиска (FR-GRAPH-13 п. 9).
            message = search_reveal_progress_text(self._loaded_commit_count())
            self.statusBar().showMessage(message)
            if pending.is_blame:
                dialog = self._blame_reveal_dialog(pending)
                if dialog is not None:
                    dialog.show_reveal_status(message)
            else:
                self.search_overlay.show_status(message)
            return
        self.statusBar().showMessage(tr('Загрузка более старой истории…'))

    def _on_older_history_loaded(self, data: WorkspaceData) -> None:
        """Показывает догруженную историю, сохраняя выбор и вид графа.

        Новые коммиты дописываются вниз, поэтому координаты уже загруженных
        узлов не меняются: восстанавливается только масштаб и положение окна.
        """
        self._blame_history_read_view = None
        self._search_history_read_view = None
        previous_view = self.workspace_page.graph_view.view_state()
        loaded_before = self._loaded_commit_count()
        self._workspace_update_in_progress = True
        try:
            self.workspace_page.set_workspace_data(data, preserve_selection=True)
            self.workspace_page.set_history_loading(False)
            self._apply_preferred_graph_view(previous_view)
        finally:
            self._workspace_update_in_progress = False
        added = len(data.commits) - loaded_before
        pending = self._pending_reveal
        if added == 0:
            # Вся страница уже была в графе: история изменилась снаружи, и окно
            # skip сдвинулось. Догружать нечего — нужен refresh.
            if pending is not None:
                self._pending_reveal = None
                if pending.is_tag:
                    message = (
                        tr('Не удалось найти тег: история изменилась снаружи. Обновите историю.')
                    )
                else:
                    short = pending.commit_hash[:12]
                    message = (tr('Не удалось показать коммит {0}: история изменилась снаружи. Обновите историю и повторите переход.', short) if pending.is_blame
                               else search_reveal_stale_text(short))
                    if pending.is_blame:
                        dialog = self._blame_reveal_dialog(pending)
                        if dialog is not None:
                            dialog.show_reveal_status(message, done=True)
                    else:
                        self.search_overlay.set_error(message)
            else:
                message = (
                    tr('Новых коммитов не загружено: история изменилась снаружи. Обновите историю.')
                )
        elif data.has_more_history:
            message = (
                tr('Загружено более старой истории: {0}. Всего коммитов: {1}.', added, len(data.commits))
            )
        else:
            message = (
                tr('История загружена полностью: {0} коммитов.', len(data.commits))
            )
        self.statusBar().showMessage(message)
        # Следующая страница запрашивается после завершения текущей задачи:
        # её ключ освобождается сразу после этого обработчика.
        QTimer.singleShot(0, self._continue_pending_reveal)

    def _on_older_history_failed(self, failure: TaskFailure) -> None:
        self.workspace_page.set_history_loading(False)
        pending = self._pending_reveal
        blame_read = self._blame_history_read_view
        self._blame_history_read_view = None
        search_read = self._search_history_read_view
        self._search_history_read_view = None
        if search_read is not None and pending is not search_read:
            # The search window reset, closed or changed its target while
            # this page was running. Never show that obsolete page error.
            if pending is not None:
                QTimer.singleShot(0, self._continue_pending_reveal)
            return
        if blame_read is not None and (pending is None or pending.blame_view != blame_read):
            if pending is not None:
                QTimer.singleShot(0, self._continue_pending_reveal)
            return
        self._pending_reveal = None
        if pending is not None and pending.is_blame:
            message = search_reveal_failed_text(pending.commit_hash[:12])
            dialog = self._blame_reveal_dialog(pending)
            if dialog is not None:
                dialog.show_reveal_error(message, failure.exception)
            self.statusBar().showMessage(message)
            return
        if pending is None and blame_read is not None:
            # A cancelled/closed Blame view no longer owns this page error.
            return
        if pending is not None:
            if pending.is_tag:
                message = (
                    tr('Не удалось загрузить историю до коммита тега «{0}». Тег не показан.', self._tag_display_name(pending.tag_ref or ''))
                )
            else:
                short = pending.commit_hash[:12]
                message = search_reveal_failed_text(short)
                self.search_overlay.set_error(message)
            self.statusBar().showMessage(message)
            self._show_error(
                tr('Не удалось загрузить более старую историю'),
                failure.exception,
                message=message,
            )
            return
        self.statusBar().showMessage(tr('Не удалось загрузить более старую историю.'))
        self._show_error(
            tr('Не удалось загрузить более старую историю'), failure.exception
        )

    def _loaded_commit_count(self) -> int:
        data = self.workspace_page.workspace_data
        return len(data.commits) if data is not None else 0

    # --- детали выбранного коммита и diff ---

    def _on_commit_selected(self, commit_hash: str) -> None:
        self._hide_diff_overlay()
        # Новый стартовый коммит делает прежнюю историю файла неактуальной.
        self._reset_file_history_state()
        self.workspace_page.clear_file_selection()
        self.commit_selected.emit(commit_hash)
        if self._blame_selecting or self._search_local_selecting:
            self._controller.load_commit_files(commit_hash, local_only=True)
        else:
            self._controller.load_commit_files(commit_hash)

    def _on_commit_files_loading(self, commit_hash: str) -> None:
        if self._is_current_commit(commit_hash):
            self.workspace_page.details_panel.set_files_loading()

    def _on_commit_files_loaded(
        self, commit_hash: str, files: tuple[FileChange, ...]
    ) -> None:
        if self._is_current_commit(commit_hash):
            self.workspace_page.details_panel.set_files(files)

    def _on_commit_files_failed(self, commit_hash: str, failure: TaskFailure) -> None:
        if not self._is_current_commit(commit_hash):
            return
        self.workspace_page.details_panel.set_files_error(
            tr('Не удалось загрузить список файлов. ') + user_message(failure.exception)
        )
        self._show_error(tr('Не удалось загрузить файлы коммита'), failure.exception)

    def _on_file_selected(
        self, commit_hash: str, file_change: FileChange
    ) -> None:
        """Открывает diff файла коммита в панели поверх окна."""
        # Выбор другого файла отменяет открытую историю прежнего файла.
        self._reset_file_history_state()
        if self._find_commit(commit_hash) is None:
            return
        if not self._controller.load_file_diff(commit_hash, file_change):
            self.action_problem(tr('Diff этого файла уже загружается…'))

    def _on_file_diff_loading(self, commit_hash: str, path: str) -> None:
        if not self._is_current_file(commit_hash, path):
            return
        context = self._current_file_context(commit_hash)
        if context is None:
            return
        commit, file_change = context
        self._diff_overlay_kind = "commit"
        self.partial_stage.clear()
        self.diff_overlay.show_commit_loading(commit, file_change)

    def _on_file_diff_loaded(self, commit_hash: str, path: str, diff: Diff) -> None:
        if not self._is_current_file(commit_hash, path):
            return
        context = self._current_file_context(commit_hash)
        if context is None:
            return
        commit, file_change = context
        self._diff_overlay_kind = "commit"
        self.diff_overlay.show_commit_diff(commit, file_change, diff)

    def _on_file_diff_failed(
        self, commit_hash: str, path: str, failure: TaskFailure
    ) -> None:
        if not self._is_current_file(commit_hash, path):
            return
        context = self._current_file_context(commit_hash)
        if context is not None:
            commit, file_change = context
            self._diff_overlay_kind = "commit"
            self.diff_overlay.show_commit_error(
                commit, file_change, tr('Не удалось загрузить diff файла. ') + user_message(failure.exception)
            )
        self._show_error(tr('Не удалось загрузить diff'), failure.exception)

    def _close_file_diff(self) -> None:
        """Закрывает панель diff; выбор файла Changes сохраняется.

        С отдельной кнопкой ``Diff`` выбор больше не мешает открыть тот же файл
        снова, зато после закрытия панели Stage/Unstage остаются доступны сразу.
        """
        kind = self._diff_overlay_kind
        self._hide_diff_overlay()
        if kind not in ("worktree", "stash", "comparison", "file-history"):
            self.workspace_page.clear_file_selection()
        if kind == "file-history" and not self.file_history_overlay.isHidden():
            # Закрытие diff возвращает к списку истории файла.
            self.file_history_overlay.raise_()
        if kind == "comparison" and not self.comparison_overlay.isHidden():
            self.comparison_overlay.raise_()
            comparison = self.comparison_overlay.comparison
            def refocus_comparison():
                if (not self.comparison_overlay.isHidden() and self.diff_overlay.isHidden()
                        and self.comparison_overlay.comparison is comparison):
                    self.comparison_overlay.files_tree.setFocus()
            refocus_comparison()
            QTimer.singleShot(0, refocus_comparison)

    def _hide_diff_overlay(self) -> None:
        self._controller.cancel_historical_diff()
        self._diff_overlay_kind = None
        self._open_worktree_diff = None
        self._pending_partial_message = None
        self._comparison_file = None
        self._file_history_entry = None
        self.partial_stage.clear()
        self.diff_overlay.hide_overlay()

    def _find_commit(self, commit_hash: str) -> Commit | None:
        data = self.workspace_page.workspace_data
        if data is None:
            return None
        return next(
            (commit for commit in data.commits if commit.hash == commit_hash),
            None,
        )

    def _current_file_context(
        self, commit_hash: str
    ) -> tuple[Commit, FileChange] | None:
        commit = self._find_commit(commit_hash)
        file_change = self.workspace_page.selected_file
        if commit is None or file_change is None:
            return None
        return commit, file_change

    def _is_current_commit(self, commit_hash: str) -> bool:
        return self.workspace_page.selected_commit_hash == commit_hash

    def _is_current_file(self, commit_hash: str, path: str) -> bool:
        file_change = self.workspace_page.selected_file
        return (
            self._is_current_commit(commit_hash)
            and file_change is not None
            and file_change.path == path
        )

    # --- сравнение коммитов A/B (FR-DIFF-09, FR-DIFF-10) ---

    def _on_compare_base_requested(self, commit_hash: str) -> None:
        """Запоминает точку A, выбранную в контекстном меню узла графа."""
        if self._find_commit(commit_hash) is None:
            self.action_problem(
                tr('Коммит не найден в загруженной истории.')
            )
            return
        self._compare_base_hash = commit_hash
        self.workspace_page.set_compare_base(commit_hash)
        # Новая точка A делает прежнее сравнение неактуальным.
        self._close_comparison_overlay()
        self.statusBar().show_important_message(
            tr('Точка A: {0}. Выберите другой коммит и «Сравнить с A».', commit_hash[:7])
        )

    def _reset_compare_base(self) -> None:
        """Сбрасывает точку A и закрывает связанное сравнение."""
        self._compare_base_hash = None
        self.workspace_page.clear_compare_base()
        self._close_comparison_overlay()
        self.statusBar().showMessage(tr('Точка сравнения A сброшена.'))

    def _on_branch_comparison_requested(self, refs: tuple[str, str]) -> None:
        """Branch comparison has its own fixed endpoints; never touches graph A."""
        try:
            validate_branch_pair(refs)
        except ValueError:
            self.action_problem(tr('Выберите две разные ветки с коммитами.'))
            return
        if (self._branch_comparison_refs == refs and not self.comparison_overlay.isHidden()
                and self.comparison_overlay.is_loading):
            return
        self._hide_diff_overlay()
        self._branch_comparison_refs = refs
        self._comparison_base = self._comparison_target = None
        self._comparison_file = None
        self.comparison_overlay.show_branch_loading(refs)
        self.statusBar().showMessage(tr('Сравнение вершин веток…'))
        if not self._controller.compare_branches(refs):
            self.comparison_overlay.show_branch_error(refs, tr('Не удалось запустить сравнение веток.'))
            self.action_problem(tr('Не удалось запустить сравнение веток. Обновите список веток и повторите.'))

    def _on_branch_comparison_loaded(self, refs, result: BranchComparison) -> None:
        if self._branch_comparison_refs != refs or self.comparison_overlay.isHidden():
            return
        self._comparison_base, self._comparison_target = result.base, result.target
        self.comparison_overlay.show_comparison(result.base, result.target, result.comparison)
        self.statusBar().showMessage(tr('Различий нет') if not result.comparison.files
                                     else format_comparison_summary(result.comparison.summary))

    def _on_branch_comparison_failed(self, refs, failure: TaskFailure) -> None:
        if self._branch_comparison_refs != refs or self.comparison_overlay.isHidden():
            return
        self._comparison_base = self._comparison_target = None
        reason = (tr('Превышено время ожидания Git. Повторите сравнение.')
                  if isinstance(failure.exception, GitTimeoutError) else user_message(failure.exception))
        message = tr('Не удалось сравнить ветки. ') + reason
        self.comparison_overlay.show_branch_error(refs, message)
        self.action_problem(message)

    def _on_compare_with_base_requested(self, commit_hash: str) -> None:
        """Запускает сравнение A → B для узла, выбранного в контекстном меню."""
        base_hash = self._compare_base_hash
        if base_hash is None:
            self.action_problem(
                tr('Сначала выберите точку A в контекстном меню коммита.')
            )
            return
        if base_hash == commit_hash:
            # UI отключает это действие, но обработчик защищён и от прямого вызова.
            self.action_problem(
                tr('Нельзя сравнить коммит с самим собой.')
            )
            return
        base = self._find_commit(base_hash)
        target = self._find_commit(commit_hash)
        if base is None or target is None:
            self.action_problem(
                tr('Коммит не найден в загруженной истории.')
            )
            return

        self._hide_diff_overlay()
        self._branch_comparison_refs = None
        self._comparison_base = base
        self._comparison_target = target
        self._comparison_file = None
        self.comparison_overlay.show_loading(base, target)
        self.statusBar().showMessage(
            tr('Сравнение A → B: {0} → {1}…', base.short_hash, target.short_hash)
        )
        if not self._controller.compare_commits(base.hash, target.hash):
            self.comparison_overlay.show_error(
                base, target, tr('Не удалось запустить сравнение коммитов.')
            )
            self.action_problem(
                tr('Не удалось запустить сравнение коммитов.')
            )

    def _on_comparison_loading(self, base_hash: str, target_hash: str) -> None:
        if not self._is_current_comparison(base_hash, target_hash):
            return
        base = self._comparison_base
        target = self._comparison_target
        if base is not None and target is not None:
            self.comparison_overlay.show_loading(base, target)

    def _on_comparison_loaded(
        self,
        base_hash: str,
        target_hash: str,
        comparison: CommitComparison,
    ) -> None:
        if not self._is_current_comparison(base_hash, target_hash):
            return
        base = self._comparison_base
        target = self._comparison_target
        if base is None or target is None:
            return
        self.comparison_overlay.show_comparison(base, target, comparison)
        self.statusBar().showMessage(
            format_comparison_summary(comparison.summary)
        )

    def _on_comparison_failed(
        self, base_hash: str, target_hash: str, failure: TaskFailure
    ) -> None:
        if not self._is_current_comparison(base_hash, target_hash):
            return
        base = self._comparison_base
        target = self._comparison_target
        if base is None or target is None:
            return
        message = tr('Не удалось сравнить коммиты.')
        self.comparison_overlay.show_error(base, target, message)
        self.statusBar().showMessage(message)
        self._show_error(message, failure.exception)

    def _on_comparison_file_requested(self, compared: ComparedFile) -> None:
        """Открывает diff выбранного файла сравнения в DiffOverlay."""
        base = self._comparison_base
        target = self._comparison_target
        if base is None or target is None:
            return
        if self.comparison_overlay.isHidden():
            return
        self._comparison_file = compared
        self._diff_overlay_kind = "comparison"
        self.partial_stage.clear()
        self.workspace_page.clear_file_selection()
        self.diff_overlay.show_comparison_loading(
            base, target, compared.change
        )
        if not self._controller.load_comparison_diff(
            base.hash, target.hash, compared.change
        ):
            self.action_problem(
                tr('Diff этого файла уже загружается…')
            )

    def _on_comparison_diff_loading(
        self, base_hash: str, target_hash: str, path: str
    ) -> None:
        context = self._current_comparison_file(base_hash, target_hash, path)
        if context is None:
            return
        base, target, compared = context
        self._diff_overlay_kind = "comparison"
        self.partial_stage.clear()
        self.diff_overlay.show_comparison_loading(base, target, compared.change)

    def _on_comparison_diff_loaded(
        self, base_hash: str, target_hash: str, path: str, diff: Diff
    ) -> None:
        context = self._current_comparison_file(base_hash, target_hash, path)
        if context is None:
            return
        base, target, compared = context
        self._diff_overlay_kind = "comparison"
        self.diff_overlay.show_comparison_diff(
            base, target, compared.change, diff
        )

    def _on_comparison_diff_failed(
        self,
        base_hash: str,
        target_hash: str,
        path: str,
        failure: TaskFailure,
    ) -> None:
        context = self._current_comparison_file(base_hash, target_hash, path)
        if context is None:
            return
        base, target, compared = context
        self._diff_overlay_kind = "comparison"
        self.diff_overlay.show_comparison_error(
            base, target, compared.change,
            tr('Не удалось загрузить diff файла. ') + user_message(failure.exception),
        )
        self._show_error(tr('Не удалось загрузить diff'), failure.exception)

    def _is_current_comparison(self, base_hash: str, target_hash: str) -> bool:
        """Сравнение актуально: overlay открыт, A/B те же, репозиторий не сменился."""
        base = self._comparison_base
        target = self._comparison_target
        return (
            not self.comparison_overlay.isHidden()
            and base is not None
            and target is not None
            and base.hash == base_hash
            and target.hash == target_hash
        )

    def _current_comparison_file(
        self, base_hash: str, target_hash: str, path: str
    ) -> tuple[Commit | BranchTip, Commit | BranchTip, ComparedFile] | None:
        if not self._is_current_comparison(base_hash, target_hash):
            return None
        compared = self._comparison_file
        base = self._comparison_base
        target = self._comparison_target
        if (
            compared is None
            or base is None
            or target is None
            or compared.change.path != path
        ):
            return None
        return base, target, compared

    def _close_comparison_overlay(self) -> None:
        """Закрывает окно сравнения; точка A при этом сохраняется."""
        was_branch = self._branch_comparison_refs is not None
        self._controller.cancel_comparison()
        if was_branch:
            self.comparison_overlay.reset()
        else:
            self.comparison_overlay.hide_overlay()
        self._branch_comparison_refs = None
        self._comparison_base = None
        self._comparison_target = None
        self._comparison_file = None
        if self._diff_overlay_kind == "comparison":
            self._hide_diff_overlay()
        if was_branch:
            def refocus_branches():
                if self.comparison_overlay.isHidden() and self.diff_overlay.isHidden() and self.workspace_page.isVisible():
                    self.workspace_page.branches_panel.tree.setFocus()
            refocus_branches()
            QTimer.singleShot(0, refocus_branches)

    def _reset_comparison_state(self) -> None:
        """Сбрасывает точку A и сравнение при закрытии/смене репозитория."""
        self._compare_base_hash = None
        self.comparison_overlay.reset()
        self.workspace_page.clear_compare_base()
        self._close_comparison_overlay()

    # --- история одного файла (FR-HIST-10) ---

    def _on_file_history_requested(
        self, commit_hash: str, file_change: FileChange
    ) -> None:
        """Открывает историю файла от выбранного коммита из меню списка файлов.

        Стартовый путь — путь файла в этой версии: для rename это имя после
        переименования, для delete — путь удалённого файла.
        """
        commit = self._find_commit(commit_hash)
        if commit is None:
            self.action_problem(tr('Коммит не найден в загруженной истории.'))
            return
        path = file_change.path
        self._hide_diff_overlay()
        self._file_history_commit = commit
        self._file_history_path = path
        self._file_history_entry = None
        self.file_history_overlay.show_loading(commit, path)
        self.statusBar().showMessage(tr('История файла {0}: загрузка…', path))
        if not self._controller.load_file_history(commit.hash, path):
            message = tr('Не удалось запустить загрузку истории файла.')
            self.file_history_overlay.show_error(commit, path, message)
            self.action_problem(message)

    def _on_file_history_loading(
        self, start_commit_hash: str, path: str, skip: int
    ) -> None:
        if not self._is_current_file_history(start_commit_hash, path):
            return
        commit = self._file_history_commit
        if commit is None:
            return
        if skip == 0:
            self.file_history_overlay.show_loading(commit, path)
        else:
            self.file_history_overlay.set_loading_more(True)

    def _on_file_history_loaded(
        self,
        start_commit_hash: str,
        path: str,
        skip: int,
        page: FileHistoryPage,
    ) -> None:
        if not self._is_current_file_history(start_commit_hash, path):
            return
        commit = self._file_history_commit
        if commit is None:
            return
        self.file_history_overlay.show_history(
            commit, path, page, append=skip > 0
        )
        self.statusBar().showMessage(
            tr('История файла: записей {0}.', len(self.file_history_overlay.entries))
        )

    def _on_file_history_failed(
        self, start_commit_hash: str, path: str, skip: int, failure: TaskFailure
    ) -> None:
        if not self._is_current_file_history(start_commit_hash, path):
            return
        commit = self._file_history_commit
        if commit is None:
            return
        if skip == 0:
            message = tr('Не удалось загрузить историю файла.')
            self.file_history_overlay.show_error(commit, path, message)
        else:
            # Уже загруженные записи остаются на месте: страницу можно повторить.
            self.file_history_overlay.set_loading_more(False)
            message = tr('Не удалось загрузить следующую страницу истории файла.')
        self.statusBar().showMessage(message)
        self._show_error(message, failure.exception)

    def _on_file_history_load_more_requested(self) -> None:
        commit = self._file_history_commit
        path = self._file_history_path
        if commit is None or path is None:
            return
        skip = len(self.file_history_overlay.entries)
        self.file_history_overlay.set_loading_more(True)
        if not self._controller.load_file_history(commit.hash, path, skip=skip):
            self.file_history_overlay.set_loading_more(False)
            self.action_problem(
                tr('Не удалось запустить загрузку следующей страницы истории файла.')
            )

    def _on_file_history_entry_requested(self, entry: FileHistoryEntry) -> None:
        """Открывает исторический diff записи в существующем ``DiffOverlay``."""
        if entry.change_type is None:
            self.action_problem(
                tr('Для изменения при слиянии diff не предлагается.')
            )
            return
        if (
            self.file_history_overlay.isHidden()
            or entry not in self.file_history_overlay.entries
        ):
            return
        file_change = _file_change_for_history_entry(entry)
        self._file_history_entry = entry
        self._diff_overlay_kind = "file-history"
        self.partial_stage.clear()
        self.diff_overlay.show_file_history_loading(entry.commit, file_change)
        if not self._controller.load_file_history_diff(entry.commit, file_change):
            self.action_problem(tr('Diff этой записи уже загружается…'))

    def _on_file_history_diff_loading(
        self, commit_hash: str, path: str
    ) -> None:
        context = self._current_file_history_entry(commit_hash, path)
        if context is None:
            return
        entry = context
        self._diff_overlay_kind = "file-history"
        self.partial_stage.clear()
        self.diff_overlay.show_file_history_loading(
            entry.commit, _file_change_for_history_entry(entry)
        )

    def _on_file_history_diff_loaded(
        self, commit_hash: str, path: str, diff: Diff
    ) -> None:
        entry = self._current_file_history_entry(commit_hash, path)
        if entry is None:
            return
        self._diff_overlay_kind = "file-history"
        self.diff_overlay.show_file_history_diff(
            entry.commit, _file_change_for_history_entry(entry), diff
        )

    def _on_file_history_diff_failed(
        self, commit_hash: str, path: str, failure: TaskFailure
    ) -> None:
        entry = self._current_file_history_entry(commit_hash, path)
        if entry is not None:
            self._diff_overlay_kind = "file-history"
            self.diff_overlay.show_file_history_error(
                entry.commit,
                _file_change_for_history_entry(entry),
                tr('Не удалось загрузить diff изменения.'),
            )
        self._show_error(tr('Не удалось загрузить diff'), failure.exception)

    def _is_current_file_history(self, start_commit_hash: str, path: str) -> bool:
        """История актуальна: overlay открыт, стартовый коммит и путь те же."""
        commit = self._file_history_commit
        return (
            not self.file_history_overlay.isHidden()
            and commit is not None
            and commit.hash == start_commit_hash
            and self._file_history_path == path
        )

    def _current_file_history_entry(
        self, commit_hash: str, path: str
    ) -> FileHistoryEntry | None:
        entry = self._file_history_entry
        if entry is None or self.file_history_overlay.isHidden():
            return None
        if entry.commit.hash != commit_hash or entry.path != path:
            return None
        return entry

    def _close_file_history_overlay(self) -> None:
        """Закрывает историю файла; diff этой истории тоже закрывается."""
        self.file_history_overlay.hide_overlay()
        self._file_history_commit = None
        self._file_history_path = None
        self._file_history_entry = None
        if self._diff_overlay_kind == "file-history":
            self._hide_diff_overlay()

    def _reset_file_history_state(self) -> None:
        """Сбрасывает историю файла при смене коммита/файла/репозитория."""
        self.file_history_overlay.reset()
        self._file_history_commit = None
        self._file_history_path = None
        self._file_history_entry = None
        if self._diff_overlay_kind == "file-history":
            self._hide_diff_overlay()

    # --- Changes: состояние рабочей директории и diff ---

    def _on_changes_loading(self) -> None:
        self.workspace_page.changes_panel.set_loading()
        self.operation_dialog.set_loading()
        self.workspace_page.graph_view.set_amend_enabled(False)
        self.workspace_page.graph_view.set_revert_disabled_reason(tr('Загрузка изменений…'))
        self.statusBar().showMessage(tr('Загрузка изменений…'))

    def _on_changes_loaded(self, changes: tuple[ChangedFile, ...]) -> None:
        self._guarded_clone_changes = False
        panel = self.workspace_page.changes_panel
        if self._controller.local_refresh_applying:
            if tuple(changes) != panel.changes or self._auto_refresh_failed:
                panel.set_changes(changes, preserve_selection=True)
            self._update_stash_context()
            self.commit_overlay.update_staged_count(len(panel.staged_files))
            return
        panel.set_changes(changes)
        self._update_stash_context()
        self.commit_overlay.update_staged_count(len(panel.staged_files))
        self._apply_pending_diff_refresh()
        merge_status = self._pending_merge_status
        self._pending_merge_status = None
        if self._pending_stash_success is not None or self._stash_status_holds:
            # Итог Stash показывается после перечитывания списка записей
            # (_apply_pending_stash_result); общий счётчик изменений не должен
            # перетирать его, даже если status пришёл позже списка Stash.
            self._stash_status_holds = False
            return
        if merge_status is not None:
            # Changes загружается после истории. Показываем результат Merge по завершении refresh.
            self.statusBar().showMessage(merge_status)
            return
        if changes:
            self.statusBar().showMessage(tr('Изменений: {0}.', len(changes)))
        else:
            workspace = self.workspace_page.workspace_data
            # У пустого репозитория важнее сообщение об отсутствии коммитов.
            if workspace is not None and workspace.commits:
                self.statusBar().showMessage(
                    tr('Изменений нет — рабочая директория чиста.')
                )

    def _on_changes_failed(self, failure: TaskFailure) -> None:
        self._pending_merge_status = None
        self._pending_worktree_diff_refresh = None
        self._partial_operation = None
        self._hide_diff_overlay()
        self.workspace_page.changes_panel.set_error(
            tr('Не удалось загрузить изменения.')
        )
        self.operation_dialog.set_load_error()
        self.workspace_page.graph_view.set_revert_disabled_reason(
            tr('Не удалось загрузить изменения.')
        )
        self._update_stash_context()
        self.statusBar().showMessage(tr('Не удалось загрузить изменения.'))
        if self._guarded_clone_changes and isinstance(failure.exception, GitLocalReadUnavailable):
            text = tr('Автоматический статус пропущен: локальная безопасность фильтров/атрибутов не подтверждена. История открыта; проверьте настройки Git перед ручным обновлением.')
            self.workspace_page.changes_panel.set_error(text)
            summary = self._controller.clone_summary
            if summary is not None:
                scope = tr('Одна ветка.') if summary.single else tr('Все ветки.')
                history = tr('История shallow.') if summary.shallow else tr('Полная история в выбранной области.')
                text = scope+" "+history+tr(' LFS payload не скачивался. ')+text
            show_action_feedback(self, tr('Клонирование завершено; изменения не проверены'), text)
        else:
            self._show_error(tr('Не удалось загрузить изменения'), failure.exception)
        self._guarded_clone_changes = False

    # --- незавершённая Git-операция: состояние и действия ---

    def cancel_manual_action(self, reason):
        self._manual_gate.cancel(reason)

    def _manual_selection(self, owner):
        page, panel = self.workspace_page, self.workspace_page.changes_panel
        if owner is not None and owner is self._conflict_editor:
            return (owner.session, owner.path, owner._serial, owner.result.document().revision())
        if owner is self.operation_dialog:
            return (self._operation_state, owner._item_path(owner.conflicts_tree.currentItem()))
        if owner is self._identity_dialog and owner is not None:
            return tuple(w.text() for w in (owner.local_name_edit, owner.local_email_edit,
                                             owner.global_name_edit, owner.global_email_edit))
        if owner is not None and owner is self._remote_settings_dialog:
            return (tuple(page.workspace_data.remotes) if page.workspace_data else (), owner.table.currentRow())
        return (page.branches_panel.selected_branch, page.branches_panel.selected_tag,
                self.selected_commit_hash, panel.selected_files, panel.selected_is_staged,
                panel.selected_stash_entry, panel.stash_panel.message_edit.text(),
                self.commit_overlay.message, self.commit_overlay.amend_head, panel.message_edit.toPlainText(),
                self.partial_stage.selection, page.top_bar.selected_remote)

    def _write_action(self, handler, *, allow_operation=False, owner=None, exclusive=False):
        """Оборачивает действие записи проверкой активной операции.

        UI-проверка — дополнительная защита: Application повторно читает markers
        в фоновом worker непосредственно перед Git. При активной операции
        пользователь получает сообщение о блокировке в отдельном окне.
        """
        network_handles_own_wait = handler.__name__ in {
            "_on_fetch_requested", "_on_pull_requested", "_on_push_requested", "_on_tag_push_requested",
        }
        require_tree = handler.__name__ in {
            "_on_stage_requested", "_on_stage_all_requested", "_on_discard_requested",
            "_on_stash_create_requested", "_on_stash_pop_requested", "_on_stash_apply_requested",
            "_on_branch_create_requested", "_on_branch_switch_requested", "_on_branch_track_requested",
            "_on_branch_merge_requested", "_on_revert_requested", "_on_cherry_pick_requested",
            "_on_hunk_action_requested", "_on_mark_resolved_requested", "_on_operation_continue_requested",
            "_on_operation_skip_requested", "_on_operation_abort_requested",
            "_on_bisect_mark_requested", "_on_bisect_finish_requested",
        }
        def guarded(*args, **kwargs):
            if not self._active_tab() or self._controller.remote_request_waiting:
                return None
            if not allow_operation and operation_blocks_writes(self._operation_state):
                self._announce_operation_blocks_writes()
                return None

            def execute():
                if not self._active_tab():
                    return None
                if not allow_operation and operation_blocks_writes(self._operation_state):
                    self._announce_operation_blocks_writes()
                    return None
                return handler(*args, **kwargs)

            if network_handles_own_wait:
                # The exact network transport permit from v0.7.1 remains in
                # force. Only prevent another local sample during modal input.
                return self._manual_gate.immediate(execute)
            return self._manual_gate.run(execute, owner=owner, token=lambda: self._manual_selection(owner),
                                         require_tree=require_tree, exclusive=exclusive)
        return guarded

    def _operation_dialog_finished(self, _result: int) -> None:
        self._controller.close_operation_view(id(self.operation_dialog))
        if self._operation_state and self._operation_state.rebase:
            page = self.workspace_page
            button = page.operation_button if page.mode_stack.currentIndex() == 0 else page.changes_panel.operation_button
            button.setFocus(Qt.FocusReason.OtherFocusReason)

    def _refresh_operation_dialog(self) -> None:
        if self._operation_state and (self._operation_state.rebase or self._operation_state.bisect):
            self.operation_dialog.set_loading()
            self._controller.load_changes(view=id(self.operation_dialog), replace=True)
        else:
            self._refresh_changes()

    def _open_operation_dialog(self) -> None:
        self._show_operation_dialog(reconciled=False)

    def _show_operation_dialog(self, *, reconciled: bool) -> None:
        if not self._active_tab():
            if self._tab_host is not None:
                self._tab_host.mark_attention(self)
            return
        if self._operation_state is None:
            return
        if self._operation_state.bisect:
            self.operation_dialog.set_busy(self._controller.confirmed_write_busy)
        self.operation_dialog.show()
        self.operation_dialog.raise_()
        self.operation_dialog.activateWindow()
        if self._operation_state.rebase:
            self.operation_dialog.conflicts_tree.setFocus(Qt.FocusReason.OtherFocusReason)
        if not reconciled and (self._operation_state.rebase or self._operation_state.bisect) and not (
                self._controller.rebase_write_busy or self._controller.confirmed_write_busy):
            self._refresh_operation_dialog()

    def _announce_operation_blocks_writes(self) -> None:
        state = self._operation_state
        if state is None:
            return
        self.statusBar().showMessage(operation_write_blocked_text(state))
        self._show_error(tr('Действие заблокировано'), OperationWriteBlockedError(state))

    def _on_operation_state_changed(self, state: GitOperationState | None) -> None:
        self._operation_state = state
        proof = self._edited_conflict_proof
        if proof and (state is None or state.kind != proof[1].kind or proof[1].path not in state.conflicted_paths
                      or proof[0] != self._controller.conflict_editor_session):
            self._edited_conflict_proof = None
        panel = self.workspace_page.changes_panel
        self.workspace_page.set_operation_state(state)
        amend_blocked = state is not None or bool(panel.conflicted_files)
        self.commit_overlay.set_amend_blocked(amend_blocked)
        self.workspace_page.graph_view.set_amend_enabled(
            not amend_blocked and not self.commit_overlay.is_busy
        )
        self.operation_dialog.set_snapshot(state, panel.conflicted_files)
        if self._controller.rebase_write_busy or (state and state.rebase):
            self.operation_dialog.set_busy(self._controller.rebase_write_busy)
        if state and state.bisect:
            self.operation_dialog.set_busy(self._controller.confirmed_write_busy)
        if state is not None:
            self.workspace_page.graph_view.set_revert_disabled_reason(
                operation_write_blocked_text(state)
            )
            self.statusBar().show_important_message(operation_status_text(state))
        if self._pending_rebase_status and not self._controller.rebase_write_busy:
            message, self._pending_rebase_status = self._pending_rebase_status, None
            self.statusBar().showMessage(message)
            if state and state.rebase:
                self.operation_dialog.set_status(message)

    def _on_revert_availability_changed(self, error: BaseException | None) -> None:
        panel = self.workspace_page.changes_panel
        if self._operation_state is not None:
            reason = operation_write_blocked_text(self._operation_state)
        elif panel.is_busy or self._controller.is_loading:
            reason = tr('Дождитесь окончания текущей операции.')
        elif not panel.is_clean:
            reason = user_message(RevertUnavailableError("dirty_worktree"))
        else:
            reason = "" if error is None else user_message(error)
        self.workspace_page.graph_view.set_revert_disabled_reason(reason)

    def _on_operation_action_started(self, action: str) -> None:
        text = operation_progress_text(action)
        self.workspace_page.graph_view.set_revert_disabled_reason(text)
        self.workspace_page.changes_panel.set_busy(True)
        self.operation_dialog.set_busy(True)
        self.operation_dialog.set_status(text)
        self.statusBar().showMessage(text)

    def _on_operation_action_succeeded(self, action: str) -> None:
        self.workspace_page.changes_panel.set_busy(self._controller.rebase_write_busy)
        self.operation_dialog.set_busy(self._controller.rebase_write_busy)
        if action in ("revert", "cherry-pick", "merge", "merge-up-to-date"):
            if self._operation_state is not None:
                self._open_operation_dialog()
                return
        message = operation_success_text(action)
        if action.startswith("rebase-"):
            self._pending_rebase_status = message
            self.operation_dialog.set_status(message)
        if action in ("merge", "merge-up-to-date"):
            self._pending_merge_status = message
        elif action in ("revert", "cherry-pick"):
            self._pending_workspace_status = message
        self.statusBar().showMessage(message)

    def _on_operation_action_failed(self, action: str, failure: TaskFailure) -> None:
        self.workspace_page.changes_panel.set_busy(self._controller.rebase_write_busy)
        self.operation_dialog.set_busy(self._controller.rebase_write_busy)
        titles = {
            "revert": tr('Не удалось отменить коммит'),
            "cherry-pick": tr('Не удалось применить коммит к текущей ветке'),
            "merge": tr('Не удалось слить ветки'),
            "continue": tr('Не удалось продолжить Git-операцию'),
            "skip": tr('Не удалось пропустить шаг Git-операции'),
            "abort": tr('Не удалось отменить Git-операцию'),
        }
        title = titles.get(action, tr('Не удалось выполнить действие с Git-операцией'))
        self.operation_dialog.set_status(user_message(failure.exception), error=True)
        self.statusBar().showMessage(f"{title}.")
        self._show_error(title, failure.exception)

    def _on_conflict_mark_started(self, path: str) -> None:
        self.workspace_page.changes_panel.set_busy(True)
        message = tr('Отметка разрешённого файла: {0}…', path)
        self.operation_dialog.set_busy(True)
        self.operation_dialog.set_status(message)
        self.statusBar().showMessage(message)

    def _on_conflict_resolution_finished(self, path: str, resolved: bool) -> None:
        self.workspace_page.changes_panel.set_busy(self._controller.rebase_write_busy)
        message = conflict_resolution_status_text(path, resolved=resolved)
        self.operation_dialog.set_busy(self._controller.rebase_write_busy)
        if resolved and self._edited_conflict_proof and self._edited_conflict_proof[1].path == path:
            self._edited_conflict_proof = None
        self.operation_dialog.set_status(message, error=not resolved)
        if resolved:
            self.statusBar().showMessage(message)
        else:
            self.action_problem(message, title=tr('Конфликт не разрешён'))

    def _open_conflict_editor(self, path: str) -> None:
        if not self._active_tab() or self._operation_state is None:
            return
        if self._conflict_editor:
            self._conflict_editor.raise_()
            return
        editor = self._conflict_editor = ConflictEditorDialog(path, self.operation_dialog)
        editor.session = self._controller.conflict_editor_session
        kind = self._operation_state.kind

        def start(write):
            if (self._conflict_editor is not editor or not self._active_tab() or not editor.isVisible()
                    or editor.saving or editor.loading):
                return
            if editor.session != self._controller.conflict_editor_session:
                editor.failed(tr('Операция или репозиторий изменились. Откройте редактор заново.'))
                return
            if not write:
                from threading import Event
                editor.permit.clear()
                editor.permit = Event()
                editor.permit.set()
            elif editor.stale or not editor.permit.is_set():
                editor.failed(tr('Контекст просмотра изменился.'))
                return
            serial = editor.begin(write=write)
            task = self._controller.conflict_editor_task(
                path, editor.session, kind, editor.permit,
                document=editor.document if write else None, text=editor.text() if write else None)
            if task is None:
                editor.failed(tr('Другая операция ещё выполняется или просмотр устарел.'))
                return

            def delivered(document):
                if self._conflict_editor is not editor or serial != editor._serial:
                    return
                if editor.session != self._controller.conflict_editor_session or not editor.permit.is_set():
                    editor.failed(tr('Контекст изменился. Перед дальнейшими действиями проверьте рабочий файл.'))
                    return
                editor.loaded(document, saved=write)
                prior = self._edited_conflict_proof
                if write or (prior and prior[0] == editor.session and prior[1].path == path):
                    self._edited_conflict_proof = (editor.session, document)
                if write:
                    self._controller.load_changes()

            def failed(failure):
                if self._conflict_editor is editor and serial == editor._serial:
                    editor.failed(failure.exception)
            task.succeeded.connect(delivered)
            task.failed.connect(failed)

        def save():
            if self._active_tab():
                self._manual_gate.run(lambda: start(True), owner=editor,
                    token=lambda: self._manual_selection(editor), require_tree=True, exclusive=False)
        def finished(*_):
            editor.permit.clear()
            if self._conflict_editor is editor:
                self._conflict_editor = None
            editor.deleteLater()
        editor.finished.connect(finished)
        editor.reload_requested.connect(lambda: start(False))
        editor.save_requested.connect(save)
        editor.show()
        start(False)

    def _on_mark_resolved_requested(self, path: str) -> None:
        if not self._active_tab():
            return
        kwargs = {}
        proof = self._edited_conflict_proof
        if proof and proof[0] == self._controller.conflict_editor_session and proof[1].path == path:
            kwargs["editor_document"] = proof[1]
        if not self._controller.mark_conflict_resolved(path, **kwargs):
            self._announce_changes_busy()

    def _on_operation_continue_requested(self) -> None:
        if not self._active_tab():
            return
        state = self._operation_state
        if state is None or not state.can_continue:
            return
        kwargs = self._rebase_confirmation_context(state)
        if state.rebase and (not kwargs or not self._confirm_operation(continue_confirmation(state))):
            return
        if not self._controller.continue_operation(expected_kind=state.kind, **kwargs):
            self._announce_changes_busy()

    def _on_operation_skip_requested(self) -> None:
        if not self._active_tab():
            return
        state = self._operation_state
        if state is None or not state.can_skip:
            return
        kwargs = self._rebase_confirmation_context(state)
        if (state.rebase and not kwargs) or not self._confirm_operation(skip_confirmation(state)):
            return
        if not self._controller.skip_operation(expected_kind=state.kind, **kwargs):
            self._announce_changes_busy()

    def _on_operation_abort_requested(self) -> None:
        if not self._active_tab():
            return
        state = self._operation_state
        if state is None or not state.can_abort:
            return
        kwargs = self._rebase_confirmation_context(state)
        if (state.rebase and not kwargs) or not self._confirm_operation(abort_confirmation(state)):
            return
        if not self._controller.abort_operation(expected_kind=state.kind, **kwargs):
            self._announce_changes_busy()

    def _on_bisect_mark_requested(self, mark):
        if not self._active_tab() or self._operation_state is None:
            return
        expected = self._operation_state.bisect
        if expected is None or not expected.can_mark:
            return
        label = {"good":tr('Работает'), "bad":tr('Не работает'), "skip":tr('Не могу проверить')}.get(mark.value)
        if label is None:
            return
        confirmation = OperationConfirmation(
            title=tr('Подтвердите ответ Bisect'),
            question=f"{label}: {expected.candidate}",
            warning=tr('Git отметит только этот коммит и может переключить рабочее дерево.'),
            details=tr('Исходная ветка: {0}\nИсходный OID: {1}', expected.branch, expected.original_head),
        )
        if self._confirm_operation(confirmation):
            self._perform_bisect_action(expected, mark)

    def _on_bisect_finish_requested(self):
        if not self._active_tab() or self._operation_state is None:
            return
        expected = self._operation_state.bisect
        if expected is None or not expected.can_finish:
            return
        confirmation = OperationConfirmation(
            title=tr('Завершить Bisect'),
            question=tr('Исходная ветка: {0}\nИсходный OID: {1}', expected.branch, expected.original_head),
            warning=(tr('Git завершит поиск и вернётся только к неизменившейся исходной ветке. Несохранённые изменения не сбрасываются.') if expected.native_active else
                     tr('Git уже закончил однозначный поиск; дополнительного reset не будет.')),
            details="",
        )
        if self._confirm_operation(confirmation):
            self._perform_bisect_action(expected, None)

    def _perform_bisect_action(self, expected, mark):
        if not self._active_tab() or self._operation_state is None or self._operation_state.bisect != expected:
            return
        def finished(outcome, error, read_error):
            self.operation_dialog.set_busy(False)
            if error or read_error:
                text = explain_bisect(error or read_error)
                self.operation_dialog.set_status(text, error=True)
                self.action_problem(text)
            elif mark is None:
                self.statusBar().showMessage(tr('Bisect завершён; исходный checkout подтверждён.'))
            else:
                self.operation_dialog.set_status(tr('Состояние Git проверено.'))
        if not self._controller.perform_bisect_action(expected, mark, finished):
            self._announce_changes_busy()
            return
        self.operation_dialog.set_busy(True)
        self.operation_dialog.set_status(tr('Выполняется Git; проверяется действительное состояние…'))

    def _rebase_confirmation_context(self, state: GitOperationState) -> dict:
        if state.rebase:
            snapshot = self._controller.displayed_operation
            if snapshot is not None and snapshot.state == state:
                return {"expected_snapshot": snapshot}
        return {}

    def _confirm_operation(self, confirmation: OperationConfirmation) -> bool:
        """Подтверждение операции с безопасной кнопкой по умолчанию."""
        parent = self.operation_dialog if self.operation_dialog.isVisible() else self
        box = QMessageBox(parent)
        box.setWindowTitle(confirmation.title)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(confirmation.question)
        box.setInformativeText(confirmation.warning)
        box.setDetailedText(confirmation.details)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.setEscapeButton(QMessageBox.StandardButton.No)
        box.button(QMessageBox.StandardButton.No).setFocus(Qt.FocusReason.OtherFocusReason)
        box.button(QMessageBox.StandardButton.Yes).setText(tr('Да, выполнить'))
        box.button(QMessageBox.StandardButton.No).setText(tr('Нет, отмена'))
        return box.exec() == QMessageBox.StandardButton.Yes

    def _announce_changes_busy(self) -> None:
        message = tr('Другая операция Git уже выполняется…')
        self.operation_dialog.set_status(message, error=True)
        self.action_problem(message)

    # --- stage/unstage: действия пользователя ---

    def _on_stage_requested(
        self, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        self._start_files_operation("stage", changed_files)

    def _on_unstage_requested(
        self, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        self._start_files_operation("unstage", changed_files)

    # --- Partial Stage/Unstage: выбранный hunk ---

    def _on_hunk_action_requested(self, selection: HunkSelection) -> None:
        """Запускает Stage/Unstage выбранного hunk в фоновой задаче.

        Панель выбора hunk не запускает Git: снимок diff и индекс hunk приходят
        отдельным слоем, а здесь выполняется та же сериализация, что у полного
        Stage/Unstage (общий ключ ``changes-operation``).
        """
        if not self._is_current_worktree_file(
            selection.changed_file.path, selection.staged
        ):
            return
        operation = "unstage-hunk" if selection.staged else "stage-hunk"
        self._partial_operation = selection
        self._changes_operation = operation
        self._pending_worktree_diff_refresh = None
        self._pending_partial_message = None
        self.partial_stage.set_running()

        submit = (
            self._controller.unstage_hunk
            if selection.staged
            else self._controller.stage_hunk
        )
        if not submit(
            selection.changed_file,
            hunk_index=selection.hunk_index,
            source_fingerprint=selection.source_fingerprint,
        ):
            self._changes_operation = None
            self._partial_operation = None
            self.partial_stage.set_error(
                tr('Другая операция с индексом уже выполняется.')
            )
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _on_partial_stage_succeeded(self, result: PartialStageResult) -> None:
        """Показывает успех только после перечитывания status и обоих diff.

        Application вернул оба diff, поэтому повторный Git-запрос не нужен.
        Панель остаётся в той секции, из которой пользователь выбирал hunk:
        после Stage показываются оставшиеся unstaged hunks, после Unstage —
        оставшиеся staged. На противоположную секцию панель переключается только
        тогда, когда в текущей изменений больше нет.
        """
        selection = self._partial_operation
        self._partial_operation = None
        message = partial_success_text(
            result.direction, hunk_index=result.hunk_index
        )
        self.statusBar().showMessage(message)
        if selection is None or self._diff_overlay_kind != "worktree":
            return
        if self._open_worktree_diff != (
            selection.changed_file.path,
            selection.staged,
        ):
            return

        target_staged = selection.staged
        diff = result.staged_diff if target_staged else result.unstaged_diff
        section = target_staged
        if diff is None:
            diff = result.unstaged_diff if target_staged else result.staged_diff
            section = not target_staged
        panel = self.workspace_page.changes_panel
        if diff is None:
            panel.clear_selection()
            self._hide_diff_overlay()
            self.statusBar().showMessage(
                tr('{0} Изменений в файле больше нет.', message)
            )
            return
        if not panel.select_file(result.path, staged=section):
            self._hide_diff_overlay()
            return
        changed_file = panel.selected_file
        if changed_file is None:
            self._hide_diff_overlay()
            return
        self._diff_overlay_kind = "worktree"
        self._open_worktree_diff = (result.path, section)
        self.diff_overlay.show_worktree_diff(changed_file, section, diff)
        self.partial_stage.show_diff(changed_file, section, diff)
        self.partial_stage.set_success(message)

    def _start_files_operation(
        self, operation: str, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        """Запускает Application-операцию с выделенными файлами.

        Diff переключается только для одиночного выделения: при нескольких
        файлах непонятно, какой diff показывать, поэтому панель diff закрывается.
        """
        files = tuple(changed_files)
        if not files:
            return
        target_staged = operation == "stage"
        current_staged = not target_staged
        pending: tuple[str, bool] | None = None
        if (
            len(files) == 1
            and self._diff_overlay_kind == "worktree"
            and self._is_current_worktree_file(files[0].path, current_staged)
        ):
            # После stage открытый unstaged-diff станет staged-diff (и наоборот):
            # ту же строку ищем в противоположной секции, когда придёт новый статус.
            pending = (files[0].path, target_staged)
        self._pending_worktree_diff_refresh = pending
        self._changes_operation = (
            f"{operation}-file" if len(files) == 1 else f"{operation}-files"
        )
        if len(files) > 1:
            self._hide_diff_overlay()

        submit = (
            self._controller.stage_files
            if operation == "stage"
            else self._controller.unstage_files
        )
        if not submit(files):
            self._changes_operation = None
            self._pending_worktree_diff_refresh = None
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _on_stage_all_requested(self) -> None:
        self._start_bulk_operation("stage")

    def _on_unstage_all_requested(self) -> None:
        self._start_bulk_operation("unstage")

    def _start_bulk_operation(self, operation: str) -> None:
        """Подтверждает область действия массовой операции и запускает её."""
        panel = self.workspace_page.changes_panel
        changes = panel.changes
        files = (
            ChangesService.stageable(changes)
            if operation == "stage"
            else ChangesService.staged(changes)
        )
        if not files:
            return
        conflicts = tuple(
            change for change in changes if change.is_conflicted
        )
        if not self._confirm_bulk_operation(operation, files, conflicts):
            return

        # Выбор строки после массовой операции непредсказуем: старый diff закрываем.
        self._hide_diff_overlay()
        panel.clear_selection()
        self._pending_worktree_diff_refresh = None
        self._changes_operation = f"{operation}-all"

        submit = (
            self._controller.stage_all
            if operation == "stage"
            else self._controller.unstage_all
        )
        if not submit():
            self._changes_operation = None
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _confirm_bulk_operation(
        self,
        operation: str,
        files: tuple[ChangedFile, ...],
        conflicts: tuple[ChangedFile, ...],
    ) -> bool:
        """Показывает файлы и категории, которые затронет массовое действие."""
        is_stage = operation == "stage"
        title = "Stage All" if is_stage else "Unstage All"
        if is_stage:
            question = tr('Добавить в индекс все изменения рабочей директории?')
        else:
            question = (
                tr('Убрать все изменения из индекса? Содержимое рабочей директории не изменится.')
            )

        informative = scope_summary(files, staged=not is_stage)
        # Короткий предпросмотр: какие именно файлы затронет действие. Полный
        # список — в «Подробнее», чтобы диалог не разрастался на больших наборах.
        details = scope_details(files, staged=not is_stage)
        preview = details.splitlines()[:8]
        if preview:
            informative += "\n\n" + "\n".join(preview)
            if len(files) > len(preview):
                informative += tr('\n…и ещё {0}', len(files) - len(preview))
        if conflicts:
            informative += (
                tr('\n\nКонфликтующие файлы ({0}) не затрагиваются: разрешение конфликтов не входит в MVP.', len(conflicts))
            )

        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setText(question)
        box.setInformativeText(informative)
        box.setDetailedText(details)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _on_discard_requested(
        self, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        """Подтверждает и запускает необратимую отмену изменений выделенных файлов."""
        repository = self._controller.repository
        files = tuple(
            change for change in changed_files if change.can_discard
        )
        if repository is None or not files:
            return
        if not self._controller.prepare_discard(files):
            self.action_problem(tr('Другая операция уже выполняется…'))

    def _on_discard_prepare_failed(self, failure: TaskFailure) -> None:
        self._show_error(tr('Не удалось подготовить отмену изменений'), failure.exception)

    def _on_discard_prepared(self, plan: DiscardPlan) -> None:
        self._manual_gate.run(lambda: self._confirm_prepared_discard(plan), require_tree=True,
                              token=lambda: self._manual_selection(None))

    def _confirm_prepared_discard(self, plan: DiscardPlan) -> None:
        if not self._active_tab():
            self.statusBar().showMessage(tr('Подтверждение отменено при переключении вкладки.'))
            return
        files = plan.changes
        if not self._confirm_discard(plan.confirmation_files, has_head=plan.state.head is not None):
            return

        # Отменённые файлы исчезнут из списков (или перестанут быть
        # отслеживаемыми): открытый diff и запомненное обновление относятся к
        # прежнему состоянию.
        self._hide_diff_overlay()
        self._pending_worktree_diff_refresh = None
        self.workspace_page.changes_panel.clear_selection()
        self._changes_operation = (
            "discard-file" if len(files) == 1 else "discard-files"
        )
        if not self._controller.discard_confirmed(plan):
            self._changes_operation = None
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _confirm_discard(
        self,
        changed_files: tuple[ChangedFile, ...],
        *,
        has_head: bool,
    ) -> bool:
        """Показывает предупреждение о необратимости отмены изменений."""
        confirmation = discard_confirmation(
            changed_files, has_head=has_head
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(confirmation.title)
        box.setText(confirmation.question)
        box.setInformativeText(confirmation.warning)
        box.setDetailedText(confirmation.details)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        # По умолчанию — отмена: потерять изменения случайным Enter нельзя.
        style_dialog_button(box.button(QMessageBox.StandardButton.Yes), role="danger")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _on_changes_operation_started(self) -> None:
        self.workspace_page.changes_panel.set_busy(True)
        message = translated_static(_OPERATION_PROGRESS).get(self._changes_operation)
        if message:
            self.statusBar().showMessage(message)

    def _on_changes_operation_succeeded(self) -> None:
        # Статус обновит контроллер; diff переключится в _on_changes_loaded.
        self._changes_operation = None

    def _on_changes_operation_failed(self, failure: TaskFailure) -> None:
        operation = self._changes_operation
        self._changes_operation = None
        title = translated_static(_OPERATION_ERROR_TITLES).get(
            operation, tr('Не удалось изменить индекс')
        )
        if operation in ("stage-hunk", "unstage-hunk"):
            selection = self._partial_operation
            self._partial_operation = None
            message = user_message(failure.exception)
            self.partial_stage.set_error(message)
            self.workspace_page.changes_panel.set_busy(False)
            # Diff устарел или patch отклонён: возвращаем тот же файл и
            # перечитываем diff, чтобы выбор hunk опирался на свежий снимок.
            if (
                selection is not None
                and self._diff_overlay_kind == "worktree"
                and self._open_worktree_diff
                == (selection.changed_file.path, selection.staged)
            ):
                self._pending_worktree_diff_refresh = (
                    selection.changed_file.path,
                    selection.staged,
                )
                self._pending_partial_message = ("error", message)
            else:
                self._hide_diff_overlay()
            self.statusBar().showMessage(tr('Не удалось изменить индекс.'))
            self._show_error(title, failure.exception)
            return

        self._pending_worktree_diff_refresh = None
        self.workspace_page.changes_panel.set_busy(False)
        # Панель diff показывала состояние до операции: не оставляем устаревший diff.
        self._hide_diff_overlay()
        self._show_error(title, failure.exception)

    # --- Stash: вкладка панели Changes ---

    def _update_stash_context(self) -> None:
        """Передаёт вкладке Stash признаки HEAD, изменений и unmerged.

        Create доступен только при существующем HEAD, отсутствии конфликтов и
        наличии изменений; Apply/Pop — только при чистой рабочей директории и
        индексе. Точные проверки повторяются в Application перед запуском Git.
        """
        repository = self._controller.repository
        panel = self.workspace_page.changes_panel
        changes = panel.changes
        panel.set_stash_context(
            has_head=repository is not None and not repository.is_unborn,
            has_changes=bool(changes),
            has_unmerged=any(change.is_conflicted for change in changes),
        )

    def _on_stash_tab_activated(self) -> None:
        """Вкладка Stash открыта: список читается лениво при первом показе."""
        self._ensure_stashes_loaded()

    def _ensure_stashes_loaded(self) -> None:
        """Загружает список Stash, если вкладка открыта и он ещё не загружен."""
        if self._controller.repository is None:
            return
        panel = self.workspace_page.changes_panel
        if not panel.is_stash_tab_active:
            return
        if panel.stash_panel.is_loaded or panel.stash_panel.is_loading:
            return
        if not self._controller.load_stashes():
            self.statusBar().showMessage(tr('Список Stash уже загружается…'))

    def _on_stash_refresh_requested(self) -> None:
        """Ручное обновление списка Stash (кнопка вкладки)."""
        if self._controller.repository is None:
            return
        if not self._controller.load_stashes():
            self.action_problem(tr('Список Stash уже загружается…'))

    def _on_stash_create_requested(self, message: str) -> None:
        """Сохраняет staged/unstaged/untracked изменения в новый Stash."""
        if self._controller.repository is None:
            return
        self._hide_stash_diff()
        self._pending_stash_success = None
        self._pending_stash_partial = None
        if not self._controller.create_stash(message):
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _on_stash_show_requested(self, entry: StashEntry) -> None:
        """Открывает содержимое записи в существующем DiffOverlay."""
        if self._controller.repository is None:
            return
        if not self._controller.load_stash_content(entry):
            self.action_problem(
                tr('Содержимое этой записи Stash уже загружается…')
            )

    def _on_stash_apply_requested(self, entry: StashEntry) -> None:
        """Применяет Stash, сохраняя запись (FR-STASH-04)."""
        if self._controller.repository is None:
            return
        if not self._stash_worktree_is_clean():
            self.action_problem(
                tr('Перед восстановлением Stash сохраните или уберите текущие изменения.')
            )
            return
        self._hide_stash_diff()
        self._pending_stash_success = None
        self._pending_stash_partial = None
        if not self._controller.apply_stash(entry):
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _on_stash_pop_requested(self, entry: StashEntry) -> None:
        """Применяет Stash и удаляет запись только при успехе (FR-STASH-05)."""
        if self._controller.repository is None:
            return
        if not self._stash_worktree_is_clean():
            self.action_problem(
                tr('Перед восстановлением Stash сохраните или уберите текущие изменения.')
            )
            return
        self._hide_stash_diff()
        self._pending_stash_success = None
        self._pending_stash_partial = None
        if not self._controller.pop_stash(entry):
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _on_stash_drop_requested(self, entry: StashEntry) -> None:
        """Удаляет одну запись после подтверждения с message и коротким hash."""
        if self._controller.repository is None:
            return
        if not self._confirm_stash_drop(entry):
            return
        self._pending_stash_success = None
        self._pending_stash_partial = None
        if not self._controller.drop_stash(entry):
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _on_stash_selection_changed(self) -> None:
        """Выбрана другая запись: открытый diff Stash относится к прежней."""
        if self._controller.local_refresh_applying:
            return
        if self._diff_overlay_kind == "stash":
            self._hide_diff_overlay()

    def _confirm_stash_drop(self, entry: StashEntry) -> bool:
        """Подтверждает необратимый Drop; по умолчанию выбран отказ."""
        confirmation = stash_drop_confirmation(entry)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(confirmation.title)
        box.setText(confirmation.question)
        box.setInformativeText(confirmation.warning)
        box.setDetailedText(confirmation.details)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        style_dialog_button(box.button(QMessageBox.StandardButton.Yes), role="danger")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _on_stash_loading(self) -> None:
        self.workspace_page.changes_panel.set_stash_loading()
        if self.workspace_page.changes_panel.is_stash_tab_active:
            self.statusBar().showMessage(tr('Загрузка списка Stash…'))

    def _on_stash_loaded(self, entries: tuple[StashEntry, ...]) -> None:
        panel = self.workspace_page.changes_panel
        panel.set_stash_entries(entries)
        self._update_stash_context()
        if (
            self._diff_overlay_kind == "stash"
            and panel.selected_stash_entry is None
        ):
            self._hide_diff_overlay()
        self._apply_pending_stash_result()

    def _on_stash_load_failed(self, failure: TaskFailure) -> None:
        panel = self.workspace_page.changes_panel
        panel.set_stash_error(tr('Не удалось загрузить список Stash.'))
        pending = self._pending_stash_success
        self._pending_stash_success = None
        self._pending_stash_partial = None
        if pending is not None:
            message = (
                tr('Операция со Stash выполнена, но обновить список Stash не удалось. Повторно выполнять её не нужно: нажмите «Обновить» на вкладке Stash.')
            )
            self.statusBar().showMessage(
                tr('Операция выполнена, но список Stash не обновлён.')
            )
            self._show_error(
                tr('Stash: не удалось обновить список'),
                failure.exception,
                message=message,
            )
            return
        self.statusBar().showMessage(tr('Не удалось загрузить список Stash.'))
        self._show_error(tr('Не удалось загрузить Stash'), failure.exception)

    def _apply_pending_stash_result(self) -> None:
        """Показывает итог операции после перечитывания списка Stash."""
        message = self._pending_stash_success
        partial = self._pending_stash_partial
        self._pending_stash_success = None
        self._pending_stash_partial = None
        if message is None:
            return
        self.workspace_page.changes_panel.set_stash_status(message)
        self.statusBar().showMessage(message)
        self._stash_status_holds = True
        if partial is not None:
            self._show_notice(tr('Stash применён частично'), partial)

    def _on_stash_operation_started(
        self, context: StashOperationContext
    ) -> None:
        self._pending_stash_success = None
        self._pending_stash_partial = None
        self.workspace_page.changes_panel.set_stash_busy(True)
        # Stash меняет index/worktree: Stage/Unstage/Commit не должны стартовать
        # параллельно, даже если пользователь переключится на вкладку Changes.
        self.workspace_page.changes_panel.set_busy(True)
        self._hide_stash_diff()
        self.statusBar().showMessage(stash_progress_text(context.operation))

    def _on_stash_operation_succeeded(
        self, context: StashOperationContext, result: object
    ) -> None:
        panel = self.workspace_page.changes_panel
        panel.set_stash_busy(False)
        panel.set_busy(False)
        if context.operation == "create":
            panel.clear_stash_message()
        message = stash_success_text(context.operation, result)
        self._pending_stash_success = message
        if stash_pop_is_partial(result):
            self._pending_stash_partial = message
        self.statusBar().showMessage(tr('Обновление списка Stash…'))

    def _on_stash_operation_failed(
        self, context: StashOperationContext, failure: TaskFailure
    ) -> None:
        self._pending_stash_success = None
        self._pending_stash_partial = None
        panel = self.workspace_page.changes_panel
        panel.set_stash_busy(False)
        panel.set_busy(False)
        self._hide_stash_diff()
        title = stash_error_title(context.operation)
        message = stash_user_message(
            failure.exception,
            operation=context.operation,
            entry=context.entry,
        )
        if isinstance(failure.exception, StashApplyConflictError):
            # Конфликт показываем существующим механизмом Changes: переключаемся
            # на список файлов, где unmerged-файлы уже отображаются.
            panel.show_changes_tab()
        self.statusBar().showMessage(f"{title}.")
        self._show_error(title, failure.exception, message=message)

    def _on_stash_content_loading(self, entry: StashEntry) -> None:
        if not self._is_selected_stash(entry):
            return
        self._diff_overlay_kind = "stash"
        self.partial_stage.clear()
        self.diff_overlay.show_stash_loading(entry)

    def _on_stash_content_loaded(self, entry: StashEntry, diff: Diff) -> None:
        if self._diff_overlay_kind != "stash" or not self._is_selected_stash(entry):
            return
        self._diff_overlay_kind = "stash"
        self.diff_overlay.show_stash_content(entry, diff)

    def _on_stash_content_failed(
        self, entry: StashEntry, failure: TaskFailure
    ) -> None:
        if self._diff_overlay_kind != "stash" or not self._is_selected_stash(entry):
            return
        self._diff_overlay_kind = "stash"
        self.diff_overlay.show_stash_error(
            entry, tr('Не удалось загрузить содержимое Stash.')
        )
        self._show_error(stash_error_title("show"), failure.exception)

    def _is_selected_stash(self, entry: StashEntry) -> bool:
        selected = self.workspace_page.changes_panel.selected_stash_entry
        return (
            selected is not None
            and selected.commit_hash == entry.commit_hash
        )

    def _stash_worktree_is_clean(self) -> bool:
        """Apply/Pop разрешены только при пустом status (включая untracked)."""
        return not self.workspace_page.changes_panel.changes

    def _hide_stash_diff(self) -> None:
        if self._diff_overlay_kind == "stash":
            self._hide_diff_overlay()

    # --- создание коммита ---

    def _open_commit_overlay(self) -> None:
        """Открывает окно ввода сообщения, если в индексе есть изменения."""
        if self._controller.repository is None:
            return
        panel = self.workspace_page.changes_panel
        if not panel.staged_files:
            return
        # Коммит меняет индекс и HEAD: открытый diff рабочей директории устареет.
        self._hide_diff_overlay()
        self._pending_worktree_diff_refresh = None
        draft = panel.message_edit.toPlainText()
        if not draft.strip():
            self.commit_overlay.show_overlay(staged_count=len(panel.staged_files))
            return
        if self.commit_overlay.isVisible():
            return
        # The caller already passed through the guarded write action. Inline
        # commit always creates an ordinary commit, never a hidden Amend.
        self._submit_commit(draft, amend_head=None)

    def _on_revert_requested(self, commit: Commit) -> None:
        repository = self._controller.repository
        if repository is None:
            return
        confirmation = OperationConfirmation(
            title=tr('Отменить коммит (Revert)'),
            question=f"{commit.subject}\n{commit.hash}",
            warning=(
                tr('Git создаст новый коммит в текущей ветке «{0}», чтобы отменить изменения выбранного коммита.', repository.current_branch)
            ),
            details="",
        )
        if not self._confirm_operation(confirmation):
            return
        if repository is self._controller.repository and not self._controller.revert(commit.hash):
            self._announce_changes_busy()

    def _on_cherry_pick_requested(self, commit: Commit) -> None:
        repository = self._controller.repository
        if repository is None:
            return
        confirmation = OperationConfirmation(
            title=tr('Применить коммит к текущей ветке (Cherry-pick)'),
            question=f"{commit.subject}\n{commit.hash}",
            warning=tr('Git применит изменения к текущей ветке «{0}».', repository.current_branch),
            details="",
        )
        if not self._confirm_operation(confirmation):
            return
        if (
            repository is self._controller.repository
            and not self._controller.cherry_pick(commit.hash)
        ):
            self._announce_changes_busy()

    def _on_amend_requested(self, head_hash: str) -> None:
        if self._controller.prepare_amend(head_hash):
            self.statusBar().show_important_message(tr('Проверка возможности Amend…'))
        else:
            self.action_problem(tr('Подождите завершения текущей операции.'))

    def _on_amend_prepared(self, preview: AmendPreview) -> None:
        self.statusBar().showMessage(tr('Amend: данные подготовлены.'))
        self._hide_diff_overlay()
        self._pending_worktree_diff_refresh = None
        self.commit_overlay.show_overlay(staged_count=preview.staged_count, amend=preview)

    def _on_amend_prepare_failed(self, failure: TaskFailure) -> None:
        self.statusBar().showMessage(tr('Не удалось открыть Amend.'))
        self._show_error(tr('Не удалось открыть Amend'), failure.exception)

    def _on_commit_submitted(self, message: str) -> None:
        """Запускает коммит staged changes в фоне."""
        if self._controller.repository is None:
            self.commit_overlay.hide_overlay()
            return
        self._submit_commit(message, amend_head=self.commit_overlay.amend_head)

    def _submit_commit(self, message: str, *, amend_head: str | None) -> None:
        self._hide_diff_overlay()
        self._amend_replace_selection = (
            amend_head is not None and self.selected_commit_hash == amend_head
        )
        submitted = (
            self._controller.commit(message)
            if amend_head is None
            else self._controller.commit(message, amend_head=amend_head)
        )
        if not submitted:
            self.commit_overlay.set_busy(False)
            self.action_problem(
                tr('Другая операция с индексом уже выполняется…')
            )

    def _on_commit_started(self) -> None:
        self.workspace_page.changes_panel.set_busy(True)
        self.workspace_page.changes_panel.message_edit.setReadOnly(True)
        self.commit_overlay.set_busy(True)
        self.workspace_page.graph_view.set_amend_enabled(False)
        self.statusBar().showMessage(
            tr('Изменение последнего коммита…')
            if self.commit_overlay.amend_head is not None
            else tr('Создание коммита…')
        )

    def _on_commit_succeeded(self) -> None:
        self.workspace_page.changes_panel.message_edit.setReadOnly(False)
        # Сообщение больше не нужно; контроллер сразу переоткрывает репозиторий
        # и заново загружает историю, граф, refs и Changes.
        self._amend_reload_head = self.commit_overlay.amend_head
        if self._amend_reload_head is None:
            self.workspace_page.changes_panel.message_edit.clear()
        self.commit_overlay.hide_overlay()
        self.statusBar().showMessage(
            tr('Последний коммит изменён. Обновление данных…')
            if self._amend_reload_head is not None
            else tr('Коммит создан. Обновление данных…')
        )

    def _on_commit_failed(self, failure: TaskFailure) -> None:
        panel = self.workspace_page.changes_panel
        panel.set_busy(False)
        panel.message_edit.setReadOnly(False)
        # Окно не закрываем: сообщение сохраняется, чтобы можно было повторить.
        self.commit_overlay.set_busy(False)
        self._amend_reload_head = self.commit_overlay.amend_head
        title = (
            tr('Не удалось изменить последний коммит')
            if self._amend_reload_head is not None
            else tr('Не удалось создать коммит')
        )
        self.statusBar().showMessage(f"{title}.")
        self._show_error(
            title,
            failure.exception,
            message=commit_user_message(failure.exception),
        )

    # --- создание и переключение веток ---

    def _on_branch_create_requested(
        self, name: str, start_point: object
    ) -> None:
        """Создаёт ветку от текущего HEAD или от выбранного коммита."""
        if self._controller.repository is None:
            return
        start_hash = start_point if isinstance(start_point, str) else None
        if start_hash is not None:
            commit = self._find_commit(start_hash)
            if commit is None:
                self.action_problem(
                    tr('Выбранный коммит больше не найден: обновите историю.')
                )
                return
            if not self._confirm_branch_head_change("create", name, commit):
                return

        self._reset_branch_operation()
        self._branch_start_point = start_hash
        if not self._controller.create_branch(name, start_point=start_hash):
            self._reset_branch_operation()
            self.action_problem(
                tr('Другая операция с индексом или смена HEAD уже выполняется…')
            )

    def _open_interactive_rebase(self, base_oid):
        if self._branch_review_dialog:
            self._branch_review_dialog.raise_()
            self._branch_review_dialog.activateWindow()
            return
        view = self._controller.open_interactive_review(base_oid)
        if view is None:
            self.action_problem(self._controller.rebase_reason() or tr('Выбранный коммит недоступен.'))
            return
        dialog = self._branch_review_dialog = InteractiveRebaseDialog(self._controller, view, self)
        dialog.finished.connect(lambda: setattr(self, "_branch_review_dialog", None))
        dialog.stopped.connect(self._open_operation_dialog)
        dialog.show()
        dialog.load()

    def _open_bisect(self, bad_oid):
        if self._branch_review_dialog:
            self._branch_review_dialog.raise_()
            self._branch_review_dialog.activateWindow()
            return
        view = self._controller.open_bisect_review(bad_oid)
        if view is None:
            self.action_problem(self._controller.rebase_reason() or tr('Выбранный коммит недоступен.'))
            return
        dialog = self._branch_review_dialog = BisectDialog(self._controller, view, bad_oid,
                                                          self._controller.workspace.commits, self)
        dialog.finished.connect(lambda: setattr(self, "_branch_review_dialog", None))
        # stopped is emitted only after the reviewed write has reconciled the
        # fresh workspace and operation/status snapshot in the same GUI turn.
        # Opening that already-updated view must not launch its second read.
        # Explicit reopen and Refresh Status still read a new snapshot.
        dialog.stopped.connect(lambda: self._show_operation_dialog(reconciled=True))
        dialog.show()

    def _open_branch_rebase(self, ref):
        self._open_branch_review(ref, "rebase")

    def _open_branch_review(self, ref, kind):
        if self._branch_review_dialog:
            self._branch_review_dialog.show()
            self._branch_review_dialog.raise_()
            self._branch_review_dialog.activateWindow()
            return
        view = self._controller.open_branch_review(ref, kind=kind)
        if view is None:
            return
        dialog_type = LeaseDialog if kind == "lease_push" else RebaseDialog
        dialog = self._branch_review_dialog = dialog_type(self._controller, view, self)
        def closed():
            self._branch_review_dialog = None
            self.workspace_page.branches_panel.tree.setFocus()
        dialog.finished.connect(closed)
        if isinstance(dialog, RebaseDialog):
            dialog.stopped.connect(self._open_operation_dialog)
        dialog.show()
        dialog.cancel.setFocus()
        dialog.load()

    def _on_branch_merge_requested(self, source_ref: str) -> None:
        repository = self._controller.repository
        if repository is None:
            return

        manual_intent = self._manual_gate.current_intent

        def confirm(error: BaseException | None) -> None:
            def actual():
                confirm_now(error)
            self._manual_gate.continue_intent(manual_intent, actual)

        def confirm_now(error: BaseException | None) -> None:
            if not self._active_tab():
                self.statusBar().showMessage(tr('Подтверждение слияния отменено при переключении вкладки.'))
                return
            if error is not None:
                self._show_error(tr('Слияние недоступно'), error)
                return
            source_branch = source_ref.removeprefix("refs/heads/")
            confirmation = OperationConfirmation(
                title=tr('Слить в текущую ветку'),
                question=(
                    tr('Исходная ветка «{0}»\nТекущая ветка «{1}»', source_branch, repository.current_branch)
                ),
                warning=(
                    tr('Git обновит текущую ветку. Возможен fast-forward или создание коммита слияния.')
                ),
                details="",
            )
            if (
                self._confirm_operation(confirmation)
                and repository is self._controller.repository
                and not self._controller.merge(source_ref)
            ):
                self._announce_changes_busy()

        if not self._controller.prepare_merge(source_ref, confirm):
            self._announce_changes_busy()

    def _on_branch_switch_requested(self, name: str) -> None:
        """Переключает на существующую локальную ветку."""
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        branch = next(
            (
                candidate
                for candidate in data.branches
                if candidate.name == name and not candidate.is_remote
            ),
            None,
        )
        if branch is None or branch.is_current:
            self.action_problem(
                tr('Ветка не найдена или уже текущая: обновите список веток.')
            )
            return
        if not self._confirm_branch_head_change("switch", name, None):
            return

        self._reset_branch_operation()
        if not self._controller.switch_branch(name):
            self._reset_branch_operation()
            self.action_problem(
                tr('Другая операция с индексом или смена HEAD уже выполняется…')
            )

    def _on_branch_track_requested(
        self, remote_branch: str, local_name: str
    ) -> None:
        """Создаёт локальную tracking branch из выбранной remote-tracking ветки.

        Remote-tracking ref должен быть уже получен Fetch: приложение не делает
        сетевых запросов и не меняет настройки Remote. При dirty working tree
        безопасность переключения обеспечивает Git: если он откажет, изменения
        не будут удалены или спрятаны (stash/reset/discard не выполняются).
        """
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        branch = next(
            (
                candidate
                for candidate in data.branches
                if candidate.is_remote and candidate.name == remote_branch
            ),
            None,
        )
        if branch is None:
            self.action_problem(
                tr('Remote-tracking ветка не найдена: обновите список веток.')
            )
            return

        self._reset_branch_operation()
        self._branch_tracking_remote = remote_branch
        if not self._controller.create_tracking_branch(remote_branch, local_name):
            self._reset_branch_operation()
            self.action_problem(
                tr('Другая операция с индексом или смена HEAD уже выполняется…')
            )

    def _on_branch_set_upstream_requested(
        self, name: str, upstream: str
    ) -> None:
        """Назначает upstream выбранной локальной ветке.

        Ветка не обязана быть текущей, а HEAD может быть detached: операция
        меняет только tracking-конфигурацию. Сеть не используется — upstream уже
        загружен последним Fetch.
        """
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        branch = next(
            (
                candidate
                for candidate in data.branches
                if candidate.name == name and not candidate.is_remote
            ),
            None,
        )
        if branch is None:
            self.action_problem(
                tr('Ветка не найдена: обновите список веток и повторите.')
            )
            return
        self._reset_branch_operation()
        self._branch_upstream = upstream
        if not self._controller.set_upstream(name, upstream):
            self._reset_branch_operation()
            self.action_problem(
                tr('Другая операция с индексом или смена HEAD уже выполняется…')
            )

    def _on_branch_unset_upstream_requested(self, name: str) -> None:
        """Снимает upstream с выбранной локальной ветки (ветка и коммит остаются)."""
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        branch = next(
            (
                candidate
                for candidate in data.branches
                if candidate.name == name and not candidate.is_remote
            ),
            None,
        )
        if branch is None or branch.upstream is None:
            self.action_problem(
                tr('У выбранной ветки нет настроенного upstream: обновите список веток.')
            )
            return
        self._reset_branch_operation()
        if not self._controller.unset_upstream(name):
            self._reset_branch_operation()
            self.action_problem(
                tr('Другая операция с индексом или смена HEAD уже выполняется…')
            )

    def _on_branch_rename_requested(
        self, old_name: str, new_name: str
    ) -> None:
        """Переименовывает локальную ветку (FR-BRANCH-12).

        Подтверждение не требуется (ТЗ 24.1, п. 5): окно переименования уже
        показало старое и новое имена до выполнения. Работает и для текущей, и
        для не текущей ветки; HEAD и upstream сохраняет Git.
        """
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        branch = next(
            (
                candidate
                for candidate in data.branches
                if candidate.name == old_name and not candidate.is_remote
            ),
            None,
        )
        if branch is None:
            self.action_problem(
                tr('Ветка не найдена: обновите список веток и повторите.')
            )
            return
        new_name = new_name.strip()
        if not new_name or new_name == old_name:
            self.action_problem(
                tr('Новое имя должно отличаться от текущего имени ветки.')
            )
            return

        self._reset_branch_operation()
        self._branch_rename_new_name = new_name
        if not self._controller.rename_branch(old_name, new_name):
            self._reset_branch_operation()
            self.action_problem(
                tr('Другая операция с индексом или смена HEAD уже выполняется…')
            )

    def _on_branch_delete_requested(self, name: str) -> None:
        """Удаляет локальную ветку после подтверждения (FR-BRANCH-13).

        Текущая ветка блокируется и в панели, и здесь. Удаление выполняет только
        ``git branch --delete``: если Git считает ветку неслитой или занятой, он
        отказывает, а приложение показывает причину и не предлагает ``-D``.
        """
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        branch = next(
            (
                candidate
                for candidate in data.branches
                if candidate.name == name and not candidate.is_remote
            ),
            None,
        )
        if branch is None:
            self.action_problem(
                tr('Ветка не найдена: обновите список веток и повторите.')
            )
            return
        if branch.is_current:
            self._show_notice(
                tr('Удаление ветки невозможно'),
                tr('Ветка «{0}» текущая. Переключитесь на другую ветку и повторите; текущую ветку удалить нельзя.', name),
            )
            return
        if not self._confirm_delete_local_branch(branch):
            self.statusBar().showMessage(tr('Удаление ветки отменено.'))
            return

        self._reset_branch_operation()
        if not self._controller.delete_branch(name):
            self._reset_branch_operation()
            self.action_problem(
                tr('Другая операция с индексом или смена HEAD уже выполняется…')
            )

    def _on_branch_delete_remote_requested(
        self, remote_name: str, branch_name: str
    ) -> None:
        """Удаляет ветку на remote после подтверждения (FR-BRANCH-14).

        Подтверждение показывает точный объект ``remote/branch`` и предупреждает,
        если удаляемую ветку отслеживают локальные ветки. Их upstream не
        снимается автоматически, а одноимённая локальная ветка не удаляется.
        Сетевая операция выполняется существующим ``RemoteService``.
        """
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        if not any(remote.name == remote_name for remote in data.remotes):
            self._show_notice(
                tr('Удаление удалённой ветки невозможно'),
                tr('Remote «{0}» не настроен в этом репозитории. Обновите список remote и повторите.', remote_name),
            )
            return
        tracked_by = self._local_branches_tracking(
            data.branches, remote_name, branch_name
        )
        if not self._confirm_delete_remote_branch(
            remote_name, branch_name, tracked_by
        ):
            self.statusBar().showMessage(tr('Удаление удалённой ветки отменено.'))
            return

        if not self._controller.delete_remote_branch(remote_name, branch_name):
            self._announce_remote_busy()

    @staticmethod
    def _local_branches_tracking(
        branches: Sequence[Branch], remote_name: str, branch_name: str
    ) -> tuple[str, ...]:
        """Локальные ветки, чей upstream указывает на удаляемую remote-ветку.

        Учитывается короткое имя ``<remote>/<branch>`` в том же формате, что
        ``Branch.upstream`` (решение 18). Используется только для предупреждения;
        upstream этих веток приложением не снимается.
        """
        upstream = f"{remote_name}/{branch_name}"
        return tuple(
            branch.name
            for branch in branches
            if not branch.is_remote and branch.upstream == upstream
        )

    def _confirm_delete_local_branch(self, branch: Branch) -> bool:
        """Подтверждает удаление локальной ветки с её точным именем."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr('Удаление локальной ветки'))
        box.setText(tr('Удалить локальную ветку «{0}»?', branch.name))
        box.setInformativeText(
            tr('git branch --delete {0}\n\nGit удалит ветку только в том случае, если она уже слита. Принудительное удаление (-D) не выполняется. Действие необратимо: если ветка содержит неслитые коммиты, Git откажет и ничего не изменит.', branch.name)
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        style_dialog_button(box.button(QMessageBox.StandardButton.Yes), role="danger")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _confirm_delete_remote_branch(
        self,
        remote_name: str,
        branch_name: str,
        tracked_by: Sequence[str],
    ) -> bool:
        """Подтверждает удаление ветки на remote и предупреждает про upstream."""
        target = f"{remote_name}/{branch_name}"
        lines = [
            tr('Удалить ветку «{0}» на удалённом репозитории?', target),
            "",
            f"git push --delete {remote_name} {branch_name}",
            "",
            tr('Это сетевая и необратимая операция: ветка будет удалена на сервере. Одноимённая локальная ветка и её коммиты не удаляются.'),
        ]
        if tracked_by:
            lines += [
                "",
                tr('Внимание: эту удалённую ветку отслеживают локальные ветки: {0}. Их upstream не будет снят автоматически, и он станет недоступным (upstream «gone»).', ', '.join(tracked_by)),
            ]
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr('Удаление ветки на remote'))
        box.setText(tr('Удалить ветку «{0}» на remote «{1}»?', target, remote_name))
        box.setInformativeText("\n".join(lines))
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        style_dialog_button(box.button(QMessageBox.StandardButton.Yes), role="danger")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _confirm_branch_head_change(
        self, operation: str, name: str, commit: Commit | None
    ) -> bool:
        """Предупреждает о незакоммиченных изменениях перед сменой HEAD.

        Приложение не удаляет и не перезаписывает их: Git либо безопасно перенесёт
        изменения на другую ветку, либо откажет. Подтверждение показывает, что
        операция это учитывает, но не заменяет проверку Git.
        """
        changes = self.workspace_page.changes_panel.changes
        if not changes:
            return True
        title = tr('Создание ветки') if operation == "create" else tr('Переключение ветки')
        if operation == "create" and commit is not None:
            question = (
                tr('Создать ветку «{0}» от коммита {1}?', name, commit.short_hash)
            )
        else:
            question = tr('Переключиться на ветку «{0}»?', name)
        informative = (
            tr('В рабочей директории есть незакоммиченные изменения: {0}. Git перенесёт их только если это безопасно, а при конфликте откажет в операции. Изменения не будут удалены или перезаписаны приложением.', len(changes))
        )
        details = "\n".join(change.path for change in changes)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setText(question)
        box.setInformativeText(informative)
        box.setDetailedText(details)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _on_branch_operation_started(self, operation: str, _name: str) -> None:
        self.workspace_page.set_busy(True)
        # Операции с индексом делят с ветками ключ в контроллере, но и в UI они
        # недоступны, пока Git меняет HEAD/рабочую директорию.
        self.workspace_page.changes_panel.set_busy(True)
        if operation in ("create", "switch", "track", "rename"):
            # Смена HEAD (в том числе имени текущей ветки) делает открытый diff
            # устаревшим; изменение upstream файлов и индекса не касается.
            self._hide_diff_overlay()
            self._pending_worktree_diff_refresh = None
            self._changes_operation = None
        message = translated_static(_BRANCH_PROGRESS).get(operation, tr('Операция с веткой…'))
        self.statusBar().showMessage(message)

    def _on_branch_operation_succeeded(self, operation: str, name: str) -> None:
        if operation == "create":
            self._pending_workspace_status = (
                tr('Ветка «{0}» создана и стала текущей.', name)
            )
        elif operation == "switch":
            self._pending_workspace_status = (
                tr('Переключение на ветку «{0}» выполнено.', name)
            )
        elif operation == "track":
            remote = self._branch_tracking_remote or tr('удалённую ветку')
            self._pending_workspace_status = (
                tr('Локальная ветка «{0}» создана и отслеживает «{1}».', name, remote)
            )
        elif operation == "set-upstream":
            upstream = self._branch_upstream or tr('выбранная ветка')
            self._pending_workspace_status = (
                tr('Ветка «{0}» отслеживает «{1}».', name, upstream)
            )
        elif operation == "unset-upstream":
            self._pending_workspace_status = (
                tr('Upstream снят с ветки «{0}».', name)
            )
        elif operation == "rename":
            new_name = self._branch_rename_new_name or tr('новое имя')
            self._pending_workspace_status = (
                tr('Ветка «{0}» переименована в «{1}».', name, new_name)
            )
        elif operation == "delete":
            self._pending_workspace_status = tr('Ветка «{0}» удалена.', name)
        self._reset_branch_operation()

    def _on_branch_operation_failed(
        self, operation: str, name: str, failure: TaskFailure
    ) -> None:
        start_point = self._branch_start_point
        upstream = self._branch_upstream
        tracking_remote = self._branch_tracking_remote
        new_name = self._branch_rename_new_name
        self._reset_branch_operation()
        self._pending_workspace_status = None
        self.workspace_page.set_busy(False)
        self.workspace_page.changes_panel.set_busy(False)
        title = translated_static(_BRANCH_ERROR_TITLES).get(operation, tr('Не удалось изменить ветку'))
        self.statusBar().showMessage(f"{title}.")
        self._show_error(
            title,
            failure.exception,
            message=branch_user_message(
                failure.exception,
                operation=operation,
                branch_name=name,
                start_point=start_point,
                upstream=upstream,
                remote_branch=tracking_remote,
                new_name=new_name,
            ),
        )

    def _reset_branch_operation(self) -> None:
        self._branch_start_point = None
        self._branch_upstream = None
        self._branch_tracking_remote = None
        self._branch_rename_new_name = None

    # --- теги: создание, удаление, Push, удаление на remote ---

    def _on_tag_create_requested(
        self, name: str, commit_hash: str, annotated: bool, message: str
    ) -> None:
        """Создаёт lightweight/annotated-тег на выбранном коммите.

        Выбранный коммит должен присутствовать в загруженной истории: тег
        создаётся только на существующем коммите. Сообщение annotated-тега
        передаётся как есть (многострочный текст сохраняется дословно); пустое
        сообщение отклоняет Application.
        """
        if self._controller.repository is None:
            return
        commit = self._find_commit(commit_hash)
        if commit is None:
            self.action_problem(
                tr('Выбранный коммит больше не найден: обновите историю.')
            )
            return
        self._tag_commit_hash = commit.hash
        if annotated:
            submitted = self._controller.create_annotated_tag(
                name, commit.hash, message
            )
        else:
            submitted = self._controller.create_lightweight_tag(name, commit.hash)
        if not submitted:
            self._tag_commit_hash = None
            self.action_problem(
                tr('Другая операция с refs или сетью уже выполняется…')
            )

    def _on_tag_delete_requested(self, name: str) -> None:
        """Удаляет выбранный локальный тег после подтверждения (FR-TAG-04)."""
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return
        tag = self._find_tag(name)
        if tag is None:
            self.action_problem(
                tr('Тег не найден: обновите список тегов и повторите.')
            )
            return
        if not self._confirm_delete_tag(tag):
            self.statusBar().showMessage(tr('Удаление тега отменено.'))
            return
        if not self._controller.delete_tag(name):
            self.action_problem(
                tr('Другая операция с refs или сетью уже выполняется…')
            )

    def _on_tag_push_requested(self, name: str) -> None:
        """Отправляет один тег на выбранный в TopBar remote (FR-TAG-05)."""
        tag = self._find_tag(name)
        if tag is None:
            self.action_problem(
                tr('Тег не найден: обновите список тегов и повторите.')
            )
            return
        remote = self.workspace_page.top_bar.selected_remote
        if remote is None:
            self._show_notice(
                tr('Push тега невозможен'),
                tr('В репозитории не настроен ни один remote. Добавьте remote и выберите его в верхней панели.'),
            )
            return
        if not self._controller.push_tag(remote, name):
            self._announce_remote_busy()

    def _on_tag_delete_remote_requested(self, name: str) -> None:
        """Удаляет тег на выбранном remote после подтверждения (FR-TAG-07).

        Подтверждение показывает точное имя тега и remote; локальный тег,
        остальные теги и ветки не удаляются. Сетевая операция выполняется
        существующим ``RemoteService`` с таймаутом 120 с.
        """
        tag = self._find_tag(name)
        if tag is None:
            self.action_problem(
                tr('Тег не найден: обновите список тегов и повторите.')
            )
            return
        remote = self.workspace_page.top_bar.selected_remote
        if remote is None:
            self._show_notice(
                tr('Удаление тега на remote невозможно'),
                tr('В репозитории не настроен ни один remote. Добавьте remote и выберите его в верхней панели.'),
            )
            return
        if not self._confirm_delete_remote_tag(remote, tag):
            self.statusBar().showMessage(tr('Удаление тега на remote отменено.'))
            return
        if not self._controller.delete_remote_tag(remote, name):
            self._announce_remote_busy()

    def _find_tag(self, name: str) -> Tag | None:
        data = self.workspace_page.workspace_data
        if data is None:
            return None
        return next((tag for tag in data.tags if tag.name == name), None)

    def _find_tag_ref(self, full_ref: str) -> Tag | None:
        """Находит тег по полному ref (``refs/tags/<name>``)."""
        data = self.workspace_page.workspace_data
        if data is None:
            return None
        return next((tag for tag in data.tags if tag.ref_name == full_ref), None)

    # --- переход к тегу на графе ---

    def _reveal_branch_tip(self, oid):
        data = self.workspace_page.workspace_data
        if data is None or not any(branch.commit_hash == oid for branch in data.branches):
            return
        self._cancel_pending_blame(message=tr('Переход отменён новым запросом.'))
        self._pending_reveal = _PendingReveal(commit_hash=oid, search_local_only=True)
        self._continue_pending_reveal()

    def _on_workspace_mode(self, index):
        if index != 1:
            return
        panel = self.workspace_page.changes_panel
        if panel.selected_file and len(panel.selected_files) == 1 and self.diff_overlay.isHidden():
            self._on_worktree_diff_requested(panel.selected_file, panel.selected_is_staged)

    def _on_tag_show_on_graph_requested(self, full_ref: str) -> None:
        """Показывает коммит выбранного тега в центре графа.

        Тег ищется по полному ref: короткое имя неоднозначно, если в списке
        показывается не весь набор тегов. Если коммит ещё не загружен, история
        догружается существующим механизмом страниц; отдельного запроса истории
        здесь нет. Недоступный тег или коммит не переключает экран, а сообщает
        причину.
        """
        data = self.workspace_page.workspace_data
        if data is None:
            self.action_problem(
                tr('Данные репозитория ещё загружаются: повторите через мгновение.')
            )
            return
        tag = self._find_tag_ref(full_ref)
        if tag is None:
            self._report_unavailable_tag(
                full_ref,
                tr('Тег «{0}» отсутствует в загруженном списке тегов. Обновите историю и повторите.', self._tag_display_name(full_ref)),
            )
            return
        if tag.target_commit_hash is None:
            self._report_unavailable_tag(
                full_ref,
                tr('Тег «{0}» не указывает на коммит, поэтому показать его на графе нельзя.', tag.name),
            )
            return
        self._cancel_pending_blame(message=tr('Переход отменён новым запросом.'))
        self._show_graph_screen()
        self._pending_reveal = _PendingReveal(
            commit_hash=tag.target_commit_hash, tag_ref=tag.ref_name
        )
        self._continue_pending_reveal()

    def _blame_reveal_dialog(self, pending):
        dialog = self._snapshot_file_dialog
        if (pending is not None and pending.is_blame and dialog is not None
                and dialog.view == pending.blame_view and dialog.is_reveal_current(pending.commit_hash)):
            return dialog
        return None

    def _cancel_pending_blame(self, view=None, *, message=None):
        pending = self._pending_reveal
        if pending is None or not pending.is_blame or (view is not None and view != pending.blame_view):
            return
        dialog = self._blame_reveal_dialog(pending)
        self._pending_reveal = None
        if dialog is not None and message:
            dialog.show_reveal_status(message, done=True)

    def _on_blame_show_on_graph_requested(self, view, oid):
        dialog = self._snapshot_file_dialog
        if dialog is None or dialog.view != view or not dialog.is_reveal_current(oid):
            return
        if (self.workspace_page.workspace_data is None
                or not self._controller.snapshot_blame_oid_available(view, oid)):
            dialog.show_reveal_status(tr('Коммит Blame недоступен для перехода.'), done=True)
            return
        previous = self._pending_reveal
        if previous is not None and not previous.is_tag and not previous.is_blame:
            self.search_overlay.set_error(tr('Переход отменён новым запросом.'))
        self._show_graph_screen()
        self._pending_reveal = _PendingReveal(commit_hash=oid, blame_view=view)
        dialog.show_reveal_status(search_reveal_progress_text(self._loaded_commit_count()))
        self._continue_pending_reveal()

    def _show_graph_screen(self) -> None:
        """Переключает на экран с графом, если открыт другой экран."""
        if self.stack.currentWidget() is not self.workspace_page:
            self.stack.setCurrentWidget(self.workspace_page)
        self.workspace_page.set_mode('history')
        self.workspace_page.graph_view.setFocus()

    def _continue_pending_reveal(self) -> None:
        """Продолжает отложенный переход к коммиту после загрузки данных/сцены.

        Механизм общий для тега, поиска и Blame (FR-GRAPH-13): целевой hash
        уже запомнен в ``_pending_reveal``, а коммит либо есть в загруженной части
        графа, либо страницы основной истории догружаются существующим
        механизмом. Второго механизма перехода не создаётся.
        """
        pending = self._pending_reveal
        if pending is None or self._workspace_update_in_progress:
            return
        if pending.is_blame and self._blame_reveal_dialog(pending) is None:
            self._pending_reveal = None
            return
        data = self.workspace_page.workspace_data
        if data is None:
            if pending.is_blame:
                self._finish_search_reveal(tr('Репозиторий недоступен для перехода.'))
            else:
                self._pending_reveal = None
            return
        if pending.is_tag:
            self._continue_tag_reveal(pending)
        else:
            self._continue_search_reveal(pending)

    def _continue_tag_reveal(self, pending: _PendingReveal) -> None:
        """Продолжает переход к тегу (сообщения и выделение метки — как раньше)."""
        full_ref = pending.tag_ref or ""
        data = self.workspace_page.workspace_data
        tag = self._find_tag_ref(full_ref)
        if tag is None:
            self._report_unavailable_tag(
                full_ref,
                tr('Тег «{0}» больше не существует. Обновите историю и теги.', self._tag_display_name(full_ref)),
            )
            return
        if tag.target_commit_hash is None:
            self._report_unavailable_tag(
                full_ref,
                tr('Тег «{0}» не указывает на коммит, поэтому показать его на графе нельзя.', tag.name),
            )
            return
        # Целевой коммит мог измениться только вместе с самим тегом; берём
        # актуальное значение из загруженного списка.
        self._pending_reveal = _PendingReveal(
            commit_hash=tag.target_commit_hash, tag_ref=tag.ref_name
        )
        commit_hash = tag.target_commit_hash
        graph = self.workspace_page.graph_view
        loaded = any(commit.hash == commit_hash for commit in data.commits)
        if loaded:
            if graph.is_building:
                # Положение применится после graph_ready, иначе завершение
                # сборки перезапишет его автоматическим вписыванием.
                return
            if graph.reveal_tag(commit_hash, full_ref):
                self._pending_reveal = None
                graph.select_commit(commit_hash, emit_signal=True)
                self.statusBar().showMessage(
                    tr('Тег «{0}» показан на графе.', tag.name)
                )
                return
            self._report_unavailable_tag(
                full_ref,
                tr('Коммит тега «{0}» не отображается на графе. Обновите историю и повторите.', tag.name),
            )
            return
        if not data.has_more_history:
            self._report_unavailable_tag(
                full_ref,
                tr('Коммит тега «{0}» недоступен в загруженной истории. Возможно, тег указывает на объект вне загруженных веток.', tag.name),
            )
            return
        # Коммит на ещё не загруженной странице: используем существующую
        # догрузку истории. Если она уже идёт, ждём её сигнала о завершении.
        if not self._controller.load_more_history():
            if self.workspace_page.workspace_data is data:
                return

    def _continue_search_reveal(self, pending: _PendingReveal) -> None:
        """Продолжает переход к коммиту из поиска или Blame без искусственных узлов."""
        data = self.workspace_page.workspace_data
        if data is None:
            return
        commit_hash = pending.commit_hash
        short = commit_hash[:12]
        graph = self.workspace_page.graph_view
        if any(commit.hash == commit_hash for commit in data.commits):
            if graph.is_building:
                # Выбор и центрирование применим после graph_ready.
                return
            if pending.is_blame:
                dialog = self._blame_reveal_dialog(pending)
                if dialog is None:
                    self._pending_reveal = None
                    return
                self._blame_selecting = True
                try:
                    selected = graph.select_commit(commit_hash, emit_signal=True)
                    centered = graph.center_on_commit(commit_hash, ensure_visible=True)
                finally:
                    self._blame_selecting = False
                if not selected or not centered:
                    self._finish_search_reveal(tr('Коммит Blame не отображается на графе. Обновите историю.'))
                    return
                self._pending_reveal = None
                parent = dialog.parent()
                dialog.show_reveal_status(search_reveal_success_text(short), done=True)
                dialog.close()
                if parent is self._repository_tree_dialog and parent is not None:
                    # Keep the tree's selected node/scroll without obscuring
                    # the graph; reopening the tree activates the same window.
                    parent.hide()
                self._show_graph_screen()
                self.statusBar().showMessage(search_reveal_success_text(short))
                return
            self._search_local_selecting = pending.search_local_only
            try:
                selected = graph.select_commit(commit_hash, emit_signal=True)
                centered = graph.center_on_commit(commit_hash, ensure_visible=True)
            finally:
                self._search_local_selecting = False
            if pending.search_local_only and (not selected or not centered):
                self._finish_search_reveal(search_reveal_failed_text(short))
                return
            self._pending_reveal = None
            self._cancel_search_view()
            self.search_overlay.hide_overlay()
            self._show_graph_screen()
            message = search_reveal_success_text(short)
            self.statusBar().showMessage(message)
            return
        unavailable = (tr('Коммит {0} из Blame не найден в доступной истории. Возможно, он недостижим из текущих refs или история изменилась. Обновите историю и повторите переход.', short) if pending.is_blame
                       else search_reveal_exhausted_text(short))
        if not data.has_more_history:
            self._finish_search_reveal(unavailable)
            return
        workspace = self._controller.workspace
        if workspace is None or not workspace.has_more_history:
            # Данные окна и контроллера разошлись: догружать нечего.
            self._finish_search_reveal(unavailable)
            return
        # Страница уже загружается: догрузка продолжается по её сигналу.
        if pending.is_blame:
            if self._controller.load_more_history(local_only=True):
                self._blame_history_read_view = pending.blame_view
        elif pending.search_local_only:
            if self._controller.load_more_history(local_only=True):
                self._search_history_read_view = pending
        else:
            self._controller.load_more_history()

    def _finish_search_reveal(self, message: str) -> None:
        """Сообщает, почему переход не удался, не создавая искусственный узел."""
        pending = self._pending_reveal
        dialog = self._blame_reveal_dialog(pending)
        self._pending_reveal = None
        if dialog is not None:
            dialog.show_reveal_status(message, done=True)
            self.statusBar().showMessage(message)
            show_action_feedback(dialog, tr('Не удалось перейти к коммиту'), message)
        elif pending is None or not pending.is_blame:
            self.search_overlay.set_error(message)
            self.action_problem(message, title=tr('Не удалось перейти к коммиту'))

    def _on_graph_ready(self) -> None:
        """Reveal the initial scene and continue a deferred search/tag jump."""
        self._reveal_initial_workspace()
        self._continue_pending_reveal()

    def _report_unavailable_tag(self, full_ref: str, message: str) -> None:
        """Сообщает, почему тег нельзя показать, вместо перехода к графу."""
        self._pending_reveal = None
        self.statusBar().showMessage(message)
        self._show_notice(
            tr('Не удалось показать тег'),
            tr('{0}\n\nТег: {1}', message, full_ref),
        )

    @staticmethod
    def _tag_display_name(full_ref: str) -> str:
        return full_ref.removeprefix("refs/tags/") or full_ref

    # --- поиск коммитов (FR-HIST-09) ---

    def _open_search_overlay(self) -> None:
        """Open the existing search; an already-open window keeps its state."""
        if self._controller.repository is None:
            self.action_problem(tr('Сначала откройте репозиторий.'))
            return
        data = self.workspace_page.workspace_data
        if data is None:
            self.action_problem(tr('Данные репозитория ещё загружаются: повторите через мгновение.'))
            return
        if self.search_overlay.isHidden():
            self._cancel_search_view()
            self.search_overlay.set_branches(data.branches)
        self.search_overlay.show_overlay()

    def _cancel_search_view(self) -> None:
        self._controller.cancel_search()
        self._search_query = None
        self._search_submitted = None
        self._search_has_more = False
        pending = self._pending_reveal
        if pending is not None and not pending.is_tag and not pending.is_blame:
            self._pending_reveal = None

    def _reset_search(self) -> None:
        """Clear fields/results on repository close/change."""
        self._cancel_search_view()
        self._search_history_read_view = None
        self.search_overlay.reset()

    def _on_search_reset_requested(self) -> None:
        self._cancel_search_view()
        self.statusBar().showMessage(tr('Фильтры и результаты поиска сброшены.'))

    def _on_search_closed(self) -> None:
        self._cancel_search_view()
        def restore_focus():
            if self.search_overlay.isHidden() and self.workspace_page.isVisible():
                self.workspace_page.details_panel.search_button.setFocus()
        restore_focus()
        QTimer.singleShot(0, restore_focus)

    def _on_search_requested(self, query: str | SearchFilters) -> None:
        """New query cancels old selection/reveal, even if a worker is still running."""
        advanced = isinstance(query, SearchFilters)
        if (advanced and self._search_submitted == query and self._search_query is None
                and self.search_overlay.is_loading):
            return
        self._cancel_pending_blame(message=tr('Переход отменён новым поиском.'))
        self._pending_reveal = None
        self._search_submitted = query
        self._search_query = query if isinstance(query, str) else None
        self._search_has_more = False
        self.search_overlay.set_searching(advanced=advanced)
        if not self._controller.search_commits(query):
            message = tr('Не удалось начать поиск. Проверьте репозиторий и выбранную ветку.')
            self.search_overlay.set_error(message)
            self.action_problem(message)

    def _on_search_started(self) -> None:
        self.statusBar().showMessage(tr('Поиск коммитов…'))

    def _on_search_loaded(self, results: CommitSearchResults) -> None:
        self._search_query = results.prepared_query if results.prepared_query is not None else results.query
        self._search_has_more = results.has_more
        self.search_overlay.set_results(
            results.commits, query=results.query, has_more=results.has_more, append=results.append,
            prepared=results.prepared_query,
        )
        if results.append:
            message = tr('Найдено коммитов: {0}.', self.search_overlay.result_count)
        elif results.commits:
            suffix = tr(' Есть ещё результаты.') if results.has_more else ""
            message = tr('Найдено коммитов: {0}.{1}', len(results.commits), suffix)
        elif results.prepared_query is not None:
            message = tr('По заданным фильтрам ничего не найдено.')
        else:
            message = tr('По запросу «{0}» ничего не найдено.', results.query)
        self.statusBar().showMessage(message)

    def _on_search_failed(self, failure: TaskFailure) -> None:
        error = failure.exception
        if isinstance(error, InvalidSearchQueryError):
            message = search_query_error_text(error)
        elif isinstance(error, BranchPairUnavailable):
            message = tr('Выбранная ветка исчезла, стала символической или её вершина недоступна. Обновите список веток.')
        elif isinstance(error, SearchPcreUnavailable):
            message = user_message(error)
        elif isinstance(error, GitTimeoutError) and isinstance(self._search_submitted, SearchFilters):
            message = tr('Превышено время ожидания Git. Повторите поиск.')
        else:
            self.search_overlay.set_error(user_message(error))
            self.statusBar().showMessage(tr('Не удалось выполнить поиск.'))
            self._show_error(tr('Не удалось выполнить поиск'), error)
            return
        self.search_overlay.set_error(message)
        self.action_problem(message)

    def _on_search_load_more_requested(self) -> None:
        query = self._search_query
        if query is None or not self._search_has_more:
            return
        skip = self.search_overlay.result_count
        self.search_overlay.set_loading_more(True)
        if not self._controller.search_commits(query, skip=skip, append=True):
            self.search_overlay.set_loading_more(False)
            self.action_problem(tr('Поиск уже выполняется или запрос устарел.'))

    def _on_search_show_on_graph_requested(self, commit_hash: str) -> None:
        """Reuse graph reveal with a local-only chain for an advanced result."""
        if self.workspace_page.workspace_data is None:
            self.action_problem(tr('Данные репозитория ещё загружаются: повторите через мгновение.'))
            return
        local_only = isinstance(self._search_query, SearchQuery)
        if local_only and not self.search_overlay.contains_commit(commit_hash):
            self.action_problem(tr('Выберите результат текущего поиска.'))
            return
        self._show_graph_screen()
        self._cancel_pending_blame(message=tr('Переход отменён новым запросом.'))
        self._pending_reveal = _PendingReveal(commit_hash=commit_hash, search_local_only=local_only)
        self.search_overlay.set_revealing()
        if self.search_overlay.isVisible():
            self.search_overlay.setFocus()
        self.statusBar().showMessage(search_reveal_progress_text(self._loaded_commit_count()))
        self._continue_pending_reveal()

    def _confirm_delete_tag(self, tag: Tag) -> bool:
        """Подтверждает удаление локального тега с его точным именем."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr('Удаление тега'))
        box.setText(tr('Удалить локальный тег «{0}»?', tag.name))
        target = (
            tr('Коммит: {0}\n', tag.target_commit_hash[:12])
            if tag.target_commit_hash is not None
            else tr('Тег не указывает на коммит.\n')
        )
        box.setInformativeText(
            tr('git tag --delete {0}\n\n{1}Удаляется только локальная ссылка тега; целевой коммит и остальные refs не меняются. Тег на remote не удаляется. Действие необратимо.', tag.name, target)
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        style_dialog_button(box.button(QMessageBox.StandardButton.Yes), role="danger")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _confirm_delete_remote_tag(self, remote: str, tag: Tag) -> bool:
        """Подтверждает удаление тега на remote с именем remote и тега."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr('Удаление тега на remote'))
        box.setText(
            tr('Удалить тег «{0}» на remote «{1}»?', tag.name, remote)
        )
        box.setInformativeText(
            tr('git push {0} :refs/tags/{1}\n\nЭто сетевая и необратимая операция: тег будет удалён на сервере. Локальный тег останется, другие теги и ветки не затрагиваются. Force push не выполняется.', remote, tag.name)
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        style_dialog_button(box.button(QMessageBox.StandardButton.Yes), role="danger")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _on_tag_operation_started(self, operation: str, _name: str) -> None:
        self.workspace_page.set_busy(True)
        self.workspace_page.changes_panel.set_busy(True)
        self.statusBar().showMessage(
            translated_static(_TAG_PROGRESS).get(operation, tr('Операция с тегом…'))
        )

    def _on_tag_operation_succeeded(self, operation: str, name: str) -> None:
        self._tag_commit_hash = None
        if operation == "create-lightweight":
            self._pending_workspace_status = tr('Тег «{0}» создан.', name)
        elif operation == "create-annotated":
            self._pending_workspace_status = tr('Annotated-тег «{0}» создан.', name)
        elif operation == "delete-local":
            self._pending_workspace_status = tr('Тег «{0}» удалён.', name)

    def _on_tag_operation_failed(
        self, operation: str, name: str, failure: TaskFailure
    ) -> None:
        commit_hash = self._tag_commit_hash
        self._tag_commit_hash = None
        self._pending_workspace_status = None
        self.workspace_page.set_busy(False)
        self.workspace_page.changes_panel.set_busy(False)
        title = translated_static(_TAG_ERROR_TITLES).get(operation, tr('Не удалось изменить тег'))
        self.statusBar().showMessage(f"{title}.")
        self._show_error(
            title,
            failure.exception,
            message=tag_user_message(
                failure.exception,
                operation=operation,
                tag_name=name,
                commit_hash=commit_hash,
            ),
        )

    # --- сетевые операции: Fetch, Pull, Push ---

    def _on_fetch_requested(self, tags: bool = False) -> None:
        """Fetch выбранного remote, с одноразовым явным --tags из split-меню."""
        if self._controller.repository is None:
            return
        remote = self.workspace_page.top_bar.selected_remote
        if remote is None:
            self._show_notice(
                tr('Fetch невозможен'),
                tr('В репозитории не настроен ни один remote. Добавьте remote в Git и обновите данные репозитория.'),
            )
            return
        if not self._controller.fetch(remote, tags=tags):
            self._announce_remote_busy()

    def _on_pull_requested(self) -> None:
        """Pull текущей ветки только fast-forward (--ff-only)."""
        branch = self._current_branch()
        if not self._check_remote_operation_ready(branch, action="Pull"):
            return
        assert branch is not None
        if branch.upstream is None:
            message = (
                tr('У ветки «{0}» не настроен upstream. Pull только fast-forward невозможен. Настройте upstream (например, выполните первый Push с параметром -u) и повторите.', branch.name)
            )
            self.workspace_page.top_bar.show_remote_result(
                tr('Pull невозможен: upstream не настроен.'),
                short_text=tr('Pull невозможен'),
                error=True,
                details=message,
            )
            self._show_notice(tr('Pull невозможен'), message)
            return
        if not self._controller.pull():
            self._announce_remote_busy()

    def _on_push_requested(self) -> None:
        """Push текущей ветки в upstream или первый Push с явным выбором remote."""
        branch = self._current_branch()
        if not self._check_remote_operation_ready(branch, action="Push"):
            return
        assert branch is not None
        if branch.upstream is None:
            remote = self.workspace_page.top_bar.selected_remote
            if remote is None:
                self._show_notice(
                    tr('Push невозможен'),
                    tr('В репозитории не настроен ни один remote. Добавьте remote, чтобы отправить ветку.'),
                )
                return
            if not self._confirm_initial_push(branch.name, remote):
                return
            if not self._controller.push_initial(remote):
                self._announce_remote_busy()
            return
        if not self._controller.push():
            self._announce_remote_busy()

    def _current_branch(self) -> Branch | None:
        """Текущая локальная ветка по загруженным данным."""
        data = self.workspace_page.workspace_data
        if data is None:
            return None
        return next(
            (
                branch
                for branch in data.branches
                if branch.is_current and not branch.is_remote
            ),
            None,
        )

    def _check_remote_operation_ready(
        self, branch: Branch | None, *, action: str
    ) -> bool:
        """Общие проверки перед сетевой операцией, не запуская Git."""
        data = self.workspace_page.workspace_data
        if data is None or self._controller.repository is None:
            return False
        if data.repository.is_unborn:
            self._show_notice(
                tr('{0} невозможен', action),
                tr('В репозитории ещё нет коммитов: отправлять и получать нечего.'),
            )
            return False
        if data.repository.is_detached or branch is None:
            self._show_notice(
                tr('{0} невозможен', action),
                tr('HEAD не указывает на локальную ветку (detached HEAD). Переключитесь на локальную ветку и повторите.'),
            )
            return False
        if not data.remotes:
            self._show_notice(
                tr('{0} невозможен', action),
                tr('В репозитории не настроен ни один remote. Добавьте remote в Git и обновите данные репозитория.'),
            )
            return False
        return True

    def _announce_remote_busy(self) -> None:
        if not self._controller.remote_request_waiting:
            self.action_problem(self._controller.remote_busy_message())

    def _remote_request_still_visible(self, context: RemoteOperationContext) -> bool:
        if self._closing or not self.isVisible() or not self._active_tab() or QApplication.activeModalWidget() is not None:
            return False
        bar = self.workspace_page.top_bar
        if context.tag is not None:
            selected = self.workspace_page.branches_panel.selected_tag
            if selected is None or selected.name != context.tag:
                return False
        if context.remote is not None and bar.selected_remote != context.remote:
            return False
        # Fetch mode now belongs to the immutable pending operation context,
        # not to a mutable UI checkbox. The remote/owner/session guards remain.
        return True

    def _clear_remote_wait_notice(self):
        notice = self.findChild(ActionFeedback, "action_feedback", Qt.FindChildOption.FindDirectChildrenOnly)
        if notice is not None:
            notice.clear_waiting()

    def _on_remote_operation_waiting(self, context: RemoteOperationContext) -> None:
        self.workspace_page.set_busy(True, tr('Ожидание локального обновления…'),
                                     phrases=(tr('Ждём обновления'),tr('Запрос в очереди')))
        self.workspace_page.changes_panel.set_busy(True)
        target = context.tag or context.branch
        target_text = f" «{target}»" if target else ""
        remote_text = f" → «{context.remote}»" if context.remote else ""
        description = (tr('{0}{1}{2}. Запрос ждёт локального обновления (до 12 секунд); при изменении данных будет отменён. Крестик отменяет запрос.', remote_progress_short_text(context).rstrip(':'), target_text, remote_text))
        show_action_feedback(
            self, tr('Ожидание локального обновления'), description,
            on_dismiss=lambda: self._controller.cancel_pending_remote(tr('Сетевой запрос отменён пользователем.')))
        self.statusBar().showMessage(tr('Сетевой запрос ожидает локального обновления…'))

    def _on_remote_operation_cancelled(self, reason: str) -> None:
        self._clear_remote_wait_notice()
        self.workspace_page.set_busy(False)
        self.workspace_page.changes_panel.set_busy(False)
        self.action_problem(reason, title=tr('Сетевой запрос отменён'))

    def _confirm_initial_push(self, branch_name: str, remote: str) -> bool:
        """Спрашивает подтверждение первого Push с настройкой upstream (-u)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr('Первый Push'))
        box.setText(tr('У ветки «{0}» не настроен upstream.', branch_name))
        box.setInformativeText(
            tr('Выполнить первый Push в remote «{0}» с параметром -u?\n\ngit push --set-upstream {1} {2}\n\nПосле этого Pull и Push будут работать без аргументов. Force push не выполняется.', remote, remote, branch_name)
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def _on_remote_operation_started(self, context: RemoteOperationContext) -> None:
        self._clear_remote_wait_notice()
        self._remote_context = context
        self._pending_remote_result = None
        # Pull меняет рабочую директорию, Fetch — remote-tracking refs: открытый diff
        # и незавершённый ввод коммита относятся к прежнему состоянию.
        self._hide_diff_overlay()
        self.commit_overlay.hide_overlay()
        self._pending_worktree_diff_refresh = None
        self._changes_operation = None
        self._partial_operation = None
        text = remote_progress_text(context)
        short_text = remote_progress_short_text(context)
        # Сетевой индикатор передаёт конкретную операцию; общая метка
        # занятости не дублирует тот же запрос.
        self.workspace_page.set_busy(True)
        self.workspace_page.changes_panel.set_busy(True)
        self.workspace_page.top_bar.show_remote_progress(
            text, short_text=short_text, phrases=remote_loading_phrases(context.operation)
        )
        self.statusBar().showMessage(text)

    def _on_remote_operation_succeeded(
        self, result: RemoteOperationResult
    ) -> None:
        # Контроллер сразу перечитывает репозиторий; результат показываем после
        # загрузки, чтобы сообщение не затёрлось счётчиками коммитов.
        self._pending_remote_result = result
        self.workspace_page.top_bar.show_remote_progress(
            tr('Сетевая операция завершена; обновление данных репозитория.'),
            short_text=tr('Обновление данных…'), phrases=(tr('Обновляем данные'),tr('Читаем состояние Git')))

    def _on_remote_operation_failed(
        self, context: RemoteOperationContext, failure: TaskFailure
    ) -> None:
        self._remote_context = None
        self._pending_remote_result = None
        self.workspace_page.set_busy(False)
        self.workspace_page.changes_panel.set_busy(False)
        if isinstance(failure.exception, RemoteRequestCancelled):
            self.workspace_page.top_bar.show_remote_result(
                tr('Сетевой запрос отменён'), short_text=tr('Отменён'), details=str(failure.exception), error=True)
            self.action_problem(str(failure.exception), title=tr('Сетевой запрос отменён'))
            return
        partial_success = isinstance(failure.exception, RemoteBranchCleanupError)
        if partial_success:
            title = tr('Ветка удалена на сервере, локальная ссылка не очищена')
        else:
            title = remote_error_title(context.operation)
        branch = self._current_branch()
        tag_operation = context.operation in ("push-tag", "delete-tag")
        branch_name = None
        upstream = None
        if not tag_operation:
            branch_name = (
                context.branch
                if context.operation == "delete-branch"
                else (branch.name if branch is not None else None)
            )
            upstream = (
                None
                if context.operation == "delete-branch"
                else (branch.upstream if branch is not None else None)
            )
        message = remote_user_message(
            failure.exception,
            operation=context.operation,
            remote_name=context.remote,
            remote_url=self._remote_url(
                context.remote,
                push=context.operation in ("push", "delete-branch", "push-tag", "delete-tag"),
            ),
            branch_name=branch_name,
            tag_name=context.tag,
            upstream=upstream,
        )
        self.statusBar().showMessage(
            tr('Операция выполнена частично.') if partial_success else f"{title}."
        )
        short_text = (
            tr('Ссылка не очищена')
            if partial_success
            else remote_error_short_text(context.operation)
        )
        self.workspace_page.top_bar.show_remote_result(
            f"{title}.",
            short_text=short_text,
            details=message,
            error=not partial_success,
        )
        self._show_error(title, failure.exception, message=message)

    def _apply_pending_remote_result(self) -> None:
        """Показывает итог сетевой операции после перезагрузки данных."""
        result = self._pending_remote_result
        self._pending_remote_result = None
        self._remote_context = None
        if result is None:
            return
        text = remote_result_text(result)
        self.workspace_page.top_bar.show_remote_result(
            text,
            short_text=remote_result_short_text(result),
            details=result.output, transient=True,
        )
        self.statusBar().showMessage(text,2500)

    def _remote_url(self, remote_name: str | None, *, push: bool) -> str | None:
        data = self.workspace_page.workspace_data
        if data is None or remote_name is None:
            return None
        remote = next(
            (item for item in data.remotes if item.name == remote_name), None
        )
        if remote is None:
            return None
        if push:
            return remote.push_url or remote.fetch_url
        return remote.fetch_url or remote.push_url

    def _reset_remote_operation(self) -> None:
        self._remote_context = None
        self._pending_remote_result = None

    def action_problem(self, message: str, *, title: str | None = None) -> None:
        """User-triggered refusal: status is secondary; do not steal keyboard focus."""
        title = tr("Действие не выполнено") if title is None else title
        self.statusBar().showMessage(message)
        if self._closing:
            return
        if not self._active_tab():
            self._pending_action_feedback = (title, message)
            self._tab_host.mark_attention(self)
            return
        active = QApplication.activeModalWidget() or QApplication.activeWindow()
        owner = active if isinstance(active, QDialog) and self.isAncestorOf(active) else self
        show_action_feedback(owner, title, message)

    def _show_notice(self, title: str, message: str) -> None:
        """Информационное сообщение: действие не запущено."""
        if self._closing:
            # Окно закрывается: модальный диалог заблокировал бы завершение.
            return
        if not self._active_tab():
            self._defer_tab_message(lambda: self._show_notice(title, message))
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setText(message)
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        box.exec()

    def _apply_pending_diff_refresh(self) -> None:
        """После операции выбирает файл в новой секции и перезагружает его diff."""
        pending = self._pending_worktree_diff_refresh
        self._pending_worktree_diff_refresh = None
        if pending is None:
            return
        # Выбор файла программно закрывает прежний diff и очищает отложенное
        # сообщение панели hunk; для ошибки Partial Stage его нужно вернуть.
        partial_message = self._pending_partial_message
        self._pending_partial_message = None
        path, staged = pending
        if not self.workspace_page.changes_panel.select_file(path, staged=staged):
            self._hide_diff_overlay()
            return
        # select_file испускает file_selected, который закрывает прежний diff:
        # открываем diff заново уже для новой секции выбранного файла.
        changed_file = self.workspace_page.changes_panel.selected_file
        if changed_file is None:
            self._hide_diff_overlay()
            return
        self._pending_partial_message = partial_message
        self._on_worktree_diff_requested(changed_file, staged)

    def _on_worktree_file_selected(
        self, changed_file: ChangedFile, staged: bool
    ) -> None:
        """Клик по файлу только выбирает его: diff открывается кнопкой ``Diff``."""
        # Открытый diff относился к прежнему выбору; новый файл не должен
        # оставаться за устаревшей панелью. Невыполненное обновление diff после
        # операции тоже отменяется — пользователь выбрал другой файл.
        self._pending_worktree_diff_refresh = None
        if self._diff_overlay_kind == "worktree":
            self._hide_diff_overlay()
        panel = self.workspace_page.changes_panel
        if not panel._restoring_file and self.workspace_page.mode_stack.currentIndex() == 1 and len(panel.selected_files) == 1:
            self._on_worktree_diff_requested(changed_file, staged)

    def _on_worktree_diff_requested(
        self, changed_file: ChangedFile, staged: bool
    ) -> None:
        """Открывает diff выбранного файла по отдельной кнопке."""
        self._diff_overlay_kind = "worktree"
        self._open_worktree_diff = None
        # Пока новый diff не загружен, панель hunks не должна показывать старый.
        self.partial_stage.clear()
        # У неотслеживаемого файла diff нет: Git не знает о нём до `git add`.
        if changed_file.is_untracked:
            self.diff_overlay.show_untracked(changed_file, staged)
            return
        if not self._controller.load_worktree_diff(changed_file, staged=staged):
            self.action_problem(tr('Diff этого файла уже загружается…'))

    def _on_worktree_diff_loading(self, path: str, staged: bool) -> None:
        if self._diff_overlay_kind != 'worktree' or not self._is_current_worktree_file(path, staged):
            return
        changed_file = self.workspace_page.changes_panel.selected_file
        if changed_file is None:
            return
        self._diff_overlay_kind = "worktree"
        self._open_worktree_diff = None
        self.partial_stage.clear()
        self.diff_overlay.show_worktree_loading(changed_file, staged)

    def _on_worktree_diff_loaded(self, path: str, staged: bool, diff: Diff) -> None:
        if self._diff_overlay_kind != 'worktree' or not self._is_current_worktree_file(path, staged):
            return
        changed_file = self.workspace_page.changes_panel.selected_file
        if changed_file is None:
            return
        self._diff_overlay_kind = "worktree"
        self._open_worktree_diff = (path, staged)
        self._last_worktree_diff = diff
        self.diff_overlay.show_worktree_diff(changed_file, staged, diff)
        self.partial_stage.show_diff(changed_file, staged, diff)
        self._apply_pending_partial_message()

    def _on_worktree_diff_failed(
        self, path: str, staged: bool, failure: TaskFailure
    ) -> None:
        if self._diff_overlay_kind != 'worktree' or not self._is_current_worktree_file(path, staged):
            return
        self._pending_partial_message = None
        self.partial_stage.clear()
        changed_file = self.workspace_page.changes_panel.selected_file
        if changed_file is not None:
            self._diff_overlay_kind = "worktree"
            self.diff_overlay.show_worktree_error(
                changed_file, staged, tr('Не удалось загрузить diff файла.')
            )
        self._show_error(tr('Не удалось загрузить diff'), failure.exception)

    def _apply_pending_partial_message(self) -> None:
        """Показывает итог Partial Stage после перечитывания diff."""
        pending = self._pending_partial_message
        self._pending_partial_message = None
        if pending is None:
            return
        kind, message = pending
        if kind == "success":
            self.partial_stage.set_success(message)
        else:
            self.partial_stage.set_error(message)

    def _is_current_worktree_file(self, path: str, staged: bool) -> bool:
        panel = self.workspace_page.changes_panel
        selected = panel.selected_file
        return (
            selected is not None
            and len(panel.selected_files) == 1
            and selected.path == path
            and panel.selected_is_staged == staged
        )

    # --- диалоги ---

    def _show_error(
        self,
        title: str,
        error: BaseException,
        *,
        message: str | None = None,
        init_suggestion_path: Path | None = None,
    ) -> None:
        if isinstance(error, ManualActionCancelled):
            self.action_problem(str(error), title=tr('Ручной запрос отменён'))
            return
        if self._closing:
            # Ошибка фоновой операции при закрытии: диалог не открывается, иначе
            # он остановил бы завершение приложения. Технические подробности
            # остаются в TaskFailure до конца жизни задачи.
            return
        if not self._active_tab():
            self._defer_tab_message(lambda: self._show_error(title, error, message=message, init_suggestion_path=init_suggestion_path))
            return
        parent = self
        blocked_write = isinstance(error, OperationWriteBlockedError)
        if blocked_write:
            title = tr('Действие заблокировано')
            message = operation_write_blocked_text(error.state)
        active = QApplication.activeWindow()
        if active is self.operation_dialog or (
            blocked_write and isinstance(active, QDialog) and active.parentWidget() is self
        ):
            parent = active
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        if blocked_write:
            box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(user_message(error) if message is None else message)
        box.setDetailedText(technical_details(error))
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        if init_suggestion_path is not None:
            # Решение 60: из ошибки открытия обычной папки можно перейти в тот же
            # сценарий Init. Действие только предлагает его — без автоматического
            # создания репозитория.
            box.setInformativeText(
                tr('Можно создать Git-репозиторий прямо в этой папке. Существующие файлы не будут удалены или перезаписаны.')
            )
            create_button = box.addButton(
                tr('Создать репозиторий здесь'),
                QMessageBox.ButtonRole.ActionRole,
            )
            create_button.setObjectName("create_repository_here_button")
            create_button.clicked.connect(
                lambda: self._start_repository_init(str(init_suggestion_path))
            )
        box.exec()


def _is_existing_directory(path: str) -> bool:
    """Существует ли путь и является ли он каталогом (без исключений ОС)."""
    try:
        return Path(path).is_dir()
    except (OSError, ValueError):
        # Некорректный для ОС путь — такой же несуществующий репозиторий.
        return False
