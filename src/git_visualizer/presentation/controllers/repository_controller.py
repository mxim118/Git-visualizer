"""Координация Application Services для главного окна.

Контроллер выполняет открытие репозитория, проверку Git, загрузку данных истории,
состояния рабочей директории, diff файла, создание коммита и операции с ветками в
фоновых задачах ``TaskRunner``. Он не знает о виджетах: результат сообщается
сигналами, которые MainWindow связывает с интерфейсом. Бизнес-логика остаётся в
Application Services.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from os.path import normcase
from pathlib import Path
from threading import Lock
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal

from git_visualizer.application.errors import (
    RepositoryLocationChangedError,
    CloneValidationError,
    ManualActionCancelled,
    AmendUnavailableError,
    InvalidSearchQueryError,
    SEARCH_QUERY_BRANCH,
    CherryPickUnavailableError,
    MergeUnavailableError,
    OperationWriteBlockedError,
    RevertUnavailableError,
)
from git_visualizer.application.services.branch_service import (
    BranchService,
    MergeResult,
    build_ref_labels,
)
from git_visualizer.application.services.changes_service import (
    ChangesService,
    PartialStageResult,
)
from git_visualizer.application.services.commit_service import AmendPreview, CommitService
from git_visualizer.application.services.diff_service import DiffService, DEFAULT_COMPARISON_TIMEOUT_SECONDS
from git_visualizer.application.services.git_environment_service import (
    GitEnvironmentService,
)
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.local_refresh_service import LocalRefreshService
from git_visualizer.application.services.history_service import (
    DEFAULT_HISTORY_LIMIT,
    FileHistoryPage,
    HistoryPage,
    HistoryService,
)
from git_visualizer.application.services.identity_service import (
    IdentityService,
    IdentityUpdateResult,
)
from git_visualizer.application.services.operation_service import (
    ConflictResolutionResult,
    GitOperationService,
    GitOperationSnapshot,
)
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.remote_service import (
    RemoteConfigurationContext,
    RemoteConfigurationResult,
    RemoteOperationContext,
    RemoteOperationResult,
    RemoteService,
)
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.domain.enums import IdentityScope
from git_visualizer.domain.models.discard import DiscardPlan
from git_visualizer.domain.models.repository_location import OpenedRepository, RepositoryLocation
from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.domain.models.auto_fetch import AutoFetchOutcome, AutoFetchResult
from git_visualizer.domain.models.git_journal import GitCommandSource
from git_visualizer.domain.models.branch import BranchTip, validate_branch_pair
from git_visualizer.domain.models.comparison import BranchComparison
from git_visualizer.domain.models.search import SearchFilters, SearchQuery
from git_visualizer.domain.models.operation import REASON_AMBIGUOUS_MARKERS
from git_visualizer.domain.models import (
    Branch,
    BranchTrackingStatus,
    ChangedFile,
    Commit,
    CommitComparison,
    Diff,
    FileChange,
    GitIdentity,
    GitOperationKind,
    GitOperationState,
    GraphLayout,
    RefLabel,
    Remote,
    Repository,
    StashEntry,
    Tag,
)
from git_visualizer.infrastructure.git.git_errors import GitError, GitLocalReadUnavailable
from git_visualizer.presentation.workers.task_runner import (
    ResourceKey, TaskFailure, TaskRunner, TaskRunnerScope,
)
from .reset_flow import ResetFlow
from .rebase_flow import RebaseFlow
from .tree_flow import TreeFlow
from .snapshot_file_flow import SnapshotFileFlow
from .ignore_flow import IgnoreFlow
from .lfs_flow import LFSFlow
from .worktree_flow import WorktreeFlow
from .submodule_flow import SubmoduleFlow
from .git_config_flow import GitConfigFlow
from git_visualizer.application.services.snapshot_service import SnapshotService


@dataclass(frozen=True, kw_only=True)
class WorkspaceData:
    """Всё, что нужно основному окну для отображения открытого репозитория.

    ``has_more_history`` — загружены не все коммиты: среди refs репозитория есть
    более старые, и их можно догрузить (ТЗ FR-HIST-07). Признак приходит из
    ``HistoryPage`` и показывается пользователю в рабочей области.
    """

    repository: Repository
    commits: tuple[Commit, ...]
    branches: tuple[Branch, ...]
    remotes: tuple[Remote, ...]
    ref_labels: Mapping[str, tuple[RefLabel, ...]]
    layout: GraphLayout
    has_more_history: bool
    # Локальные теги для секции «Теги» и меток графа (FR-TAG-01, FR-GRAPH-12).
    tags: tuple[Tag, ...] = ()
    # Ahead/Behind локальных веток: имя → счётчики или None (не удалось). Ветки
    # без upstream и с исчезнувшим upstream в словаре отсутствуют.
    tracking_statuses: Mapping[str, BranchTrackingStatus | None] = field(
        default_factory=dict
    )
    # Verification evidence is not displayed; changing it alone must not rebuild any UI.
    remote_request_fingerprint: str | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, kw_only=True)
class CommitSearchResults:
    """Страница результатов поиска коммитов (FR-HIST-09).

    ``query`` — нормализованный запрос (без внешних пробелов): по нему окно
    поиска показывает фрагмент совпадения. ``append`` — страница дописана к уже
    показанным результатам, а не заменяет их. ``has_more`` — есть ещё страницы.
    """

    query: str
    commits: tuple[Commit, ...]
    has_more: bool
    skip: int
    append: bool
    prepared_query: SearchQuery | None = None


@dataclass(frozen=True, kw_only=True)
class StashOperationContext:
    """Параметры запущенной операции Stash для сообщений и подтверждений.

    ``operation`` — ``"create"``, ``"apply"``, ``"pop"`` или ``"drop"``.
    ``entry`` заполнен для действий с записью, ``message`` — только для создания.
    Контекст не зависит от Qt и передаётся через сигналы ``stash_operation_*``.
    """

    operation: str
    entry: StashEntry | None = None
    message: str | None = None


class RemoteRequestCancelled(ValueError):
    """No network command was started for a deferred user request."""


class RemoteRequestPermit:
    """One-shot handoff: a GUI cancellation or transport claim wins, never both."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._available = True

    def is_set(self) -> bool:
        with self._lock:
            return self._available

    def clear(self) -> None:
        with self._lock:
            self._available = False

    def claim(self, deadline: float) -> bool:
        with self._lock:
            if not self._available or monotonic() >= deadline:
                return False
            self._available = False
            return True


@dataclass(frozen=True)
class PendingRemoteRequest:
    context: RemoteOperationContext
    repository: Repository
    fingerprint: str
    session: int
    location: RepositoryLocation
    deadline: float
    permit: RemoteRequestPermit
    work: Callable[..., object]


# This is a one-click continuation behind an already running local sample,
# not a persistent queue or a network retry policy.
REMOTE_READ_WAIT_MS = 12000
_REMOTE_STALE_TEXT = (
    "Сетевой запрос отменён: HEAD, ссылки, upstream или настройки remote "
    "изменились либо их не удалось проверить. Обновите данные и повторите действие."
)


class RepositoryController(ResetFlow, RebaseFlow, TreeFlow, SnapshotFileFlow, WorktreeFlow, SubmoduleFlow, IgnoreFlow, GitConfigFlow, LFSFlow, QObject):
    """Фоновые операции открытия и обновления репозитория.

    Один экземпляр на главное окно. Ожидаемые отказы приходят сигналами
    ``open_failed``/``load_failed`` с ``TaskFailure`` (исходное исключение —
    ``TaskFailure.exception``), поэтому Presentation переводит их в русский текст.
    """

    git_environment_ready = Signal(object)  # GitEnvironment
    git_environment_failed = Signal(object)  # TaskFailure

    repository_opening = Signal(str)
    repository_opened = Signal(object)  # Repository
    open_failed = Signal(object)  # TaskFailure

    repository_init_started = Signal(str)
    repository_initialized = Signal(object)  # Repository
    init_failed = Signal(object)  # TaskFailure
    clone_failed = Signal(object)  # TaskFailure

    history_loading = Signal()
    repository_loaded = Signal(object)  # WorkspaceData
    local_refresh_started = Signal()
    local_refresh_applied = Signal(object)
    local_refresh_failed = Signal(bool)
    manual_local_refresh_failed = Signal(bool)
    load_failed = Signal(object)  # TaskFailure

    older_history_loading = Signal()
    older_history_loaded = Signal(object)  # WorkspaceData
    older_history_failed = Signal(object)  # TaskFailure

    search_started = Signal()
    search_loaded = Signal(object)  # CommitSearchResults
    search_failed = Signal(object)  # TaskFailure

    commit_files_loading = Signal(str)  # commit hash
    commit_files_loaded = Signal(str, object)  # commit hash, tuple[FileChange, ...]
    commit_files_failed = Signal(str, object)  # commit hash, TaskFailure

    file_diff_loading = Signal(str, str)  # commit hash, path
    file_diff_loaded = Signal(str, str, object)  # commit hash, path, Diff
    file_diff_failed = Signal(str, str, object)  # commit hash, path, TaskFailure

    file_history_loading = Signal(str, str, int)  # start hash, path, skip
    file_history_loaded = Signal(str, str, int, object)  # ..., FileHistoryPage
    file_history_failed = Signal(str, str, int, object)  # ..., TaskFailure

    file_history_diff_loading = Signal(str, str)  # entry commit hash, path
    file_history_diff_loaded = Signal(str, str, object)  # entry commit, path, Diff
    file_history_diff_failed = Signal(str, str, object)  # ..., TaskFailure

    comparison_loading = Signal(str, str)  # base hash, target hash
    comparison_loaded = Signal(str, str, object)  # base, target, CommitComparison
    comparison_failed = Signal(str, str, object)  # base, target, TaskFailure
    branch_comparison_loaded = Signal(object, object)  # refs, BranchComparison
    branch_comparison_failed = Signal(object, object)  # refs, TaskFailure

    comparison_diff_loading = Signal(str, str, str)  # base, target, path
    comparison_diff_loaded = Signal(str, str, str, object)  # base, target, path, Diff
    comparison_diff_failed = Signal(
        str, str, str, object
    )  # base, target, path, TaskFailure

    changes_loading = Signal()
    changes_loaded = Signal(object)  # tuple[ChangedFile, ...]
    changes_failed = Signal(object)  # TaskFailure

    # Состояние незавершённой Git-операции (FR-GITOPS-01): объект
    # GitOperationState или None. Публикуется вместе с changes, но отдельным
    # сигналом: Presentation не вычисляет состояние самостоятельно.
    operation_state_changed = Signal(object)
    revert_availability_changed = Signal(object)  # причина блокировки или None
    operation_action_started = Signal(str)
    operation_action_succeeded = Signal(str)
    operation_action_failed = Signal(str, object)  # действие, TaskFailure
    conflict_mark_started = Signal(str)  # путь
    conflict_resolution_finished = Signal(str, bool)  # путь, снят ли конфликт

    changes_operation_started = Signal()
    changes_operation_succeeded = Signal()
    changes_operation_failed = Signal(object)  # TaskFailure
    partial_stage_succeeded = Signal(object)  # PartialStageResult

    stash_loading = Signal()
    stash_loaded = Signal(object)  # tuple[StashEntry, ...]
    stash_load_failed = Signal(object)  # TaskFailure

    stash_operation_started = Signal(object)  # StashOperationContext
    stash_operation_succeeded = Signal(object, object)  # контекст, результат
    stash_operation_failed = Signal(object, object)  # контекст, TaskFailure

    stash_content_loading = Signal(object)  # StashEntry
    stash_content_loaded = Signal(object, object)  # StashEntry, Diff
    stash_content_failed = Signal(object, object)  # StashEntry, TaskFailure

    discard_prepared = Signal(object)  # DiscardPlan
    discard_prepare_failed = Signal(object)  # TaskFailure
    amend_prepared = Signal(object)  # AmendPreview
    amend_prepare_failed = Signal(object)  # TaskFailure

    commit_started = Signal()
    commit_succeeded = Signal()
    commit_failed = Signal(object)  # TaskFailure

    blame_loading = Signal(int)
    blame_ready = Signal(int, object)
    blame_failed = Signal(int, object)
    snapshot_file_loading = Signal(int, object)
    snapshot_file_ready = Signal(int, object, object)
    snapshot_file_failed = Signal(int, object, object)
    tree_loading = Signal(int, object)
    tree_ready = Signal(int, object, object)
    tree_failed = Signal(int, object, object)
    tree_reset = Signal(int)
    tree_link_loading = Signal(int, object)
    tree_link_ready = Signal(int, object, object)
    tree_link_failed = Signal(int, object, object)
    reflog_page = Signal(int, object)
    reflog_failed = Signal(int, object)
    reset_prepared = Signal(int, object, object)
    reset_finished = Signal(int, object, object)
    reset_refresh = Signal()
    lease_finished = Signal(int, object, object, object)
    branch_review_ready = Signal(int, object, object)
    branch_review_finished = Signal(int, object, object)
    reflog_loading = Signal(int)
    recovery_started = Signal(int)
    recovery_finished = Signal(int, str, object, object)

    branch_operation_started = Signal(str, str)  # операция, имя ветки
    branch_operation_succeeded = Signal(str, str)  # операция, имя ветки
    branch_operation_failed = Signal(str, str, object)  # операция, имя, TaskFailure

    tag_operation_started = Signal(str, str)  # операция, имя тега
    tag_operation_succeeded = Signal(str, str)  # операция, имя тега
    tag_operation_failed = Signal(str, str, object)  # операция, имя, TaskFailure

    remote_operation_waiting = Signal(object)  # RemoteOperationContext
    remote_operation_cancelled = Signal(str)
    remote_operation_started = Signal(object)  # RemoteOperationContext
    remote_operation_succeeded = Signal(object)  # RemoteOperationResult
    remote_operation_failed = Signal(object, object)  # контекст, TaskFailure

    remote_configuration_started = Signal(object)  # RemoteConfigurationContext
    remote_configuration_succeeded = Signal(object)  # RemoteConfigurationResult
    remote_configuration_failed = Signal(object, object)  # контекст, TaskFailure

    identity_loading = Signal()
    identity_loaded = Signal(object)  # GitIdentity
    identity_load_failed = Signal(object)  # TaskFailure

    identity_update_started = Signal(object)  # IdentityScope
    identity_update_succeeded = Signal(object)  # IdentityUpdateResult
    identity_update_failed = Signal(object, object)  # IdentityScope, TaskFailure

    worktree_diff_loading = Signal(str, bool)  # path, staged
    worktree_diff_loaded = Signal(str, bool, object)  # path, staged, Diff
    worktree_diff_failed = Signal(str, bool, object)  # path, staged, TaskFailure

    repository_closed = Signal()

    def __init__(
        self,
        *,
        repository_service: RepositoryService,
        history_service: HistoryService,
        branch_service: BranchService,
        tag_service: TagService,
        graph_service: GraphService,
        diff_service: DiffService,
        changes_service: ChangesService,
        commit_service: CommitService,
        operation_service: GitOperationService,
        remote_service: RemoteService,
        identity_service: IdentityService,
        git_environment_service: GitEnvironmentService,
        snapshot_service: SnapshotService | None = None,
        local_refresh_service: LocalRefreshService | None = None,
        history_limit: int = DEFAULT_HISTORY_LIMIT,
        task_runner: TaskRunner | TaskRunnerScope | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        if history_limit < 1:
            raise ValueError(f"History limit must be positive, got {history_limit}")
        self._repository_service = repository_service
        self._history_service = history_service
        self._branch_service = branch_service
        self._tag_service = tag_service
        self._graph_service = graph_service
        self._local_refresh_service = local_refresh_service
        self._local_refs = None
        self.local_refresh_applying = False
        self._diff_service = diff_service
        self._changes_service = changes_service
        self._commit_service = commit_service
        self._operation_service = operation_service
        self._remote_service = remote_service
        self._identity_service = identity_service
        self._git_environment_service = git_environment_service
        self._history_limit = history_limit
        self._runner = task_runner or TaskRunner(self)
        self._location: RepositoryLocation | None = None
        self._pending_remote: PendingRemoteRequest | None = None
        self._remote_permit: RemoteRequestPermit | None = None
        self.foreground_action_waiting = False
        self.foreground_action_depth = 0
        self.foreground_action_dispatch = None
        self.remote_request_guard: Callable[[RemoteOperationContext], bool] = lambda _context: False
        self._remote_wait_timer = QTimer(self)
        self._remote_wait_timer.setSingleShot(True)
        self._remote_wait_timer.timeout.connect(self._expire_remote_request)
        self._init_tree(snapshot_service)
        self._init_snapshot_file()
        self._historical_diff_number = 0
        self._historical_diff_pending = None

        self._confirmed_write_name = None
        self._init_worktrees()
        self._init_submodules()
        self._init_git_config()
        self._branch_review_kind = None
        self._branch_review_view = self._branch_review_request = 0
        self._branch_review_target = self._branch_review_ticket = None
        self._reset_view = self._reset_request = 0
        self._reset_preview = self._reset_oid = None
        self._reflog_view = self._reflog_request = 0
        self._reflog_open = self._reflog_more = False
        self._reflog_rows = ()
        self._reflog_target = self._recovery_ticket = None
        self.recovery_busy = self.recovery_read_failed = False
        self._session = 0
        self.clone_summary = None
        # Идентификатор поиска: новый запрос отменяет прежний, а его результат
        # (даже пришедший позже) не перезаписывает актуальную выдачу.
        self._search_id = 0
        self._advanced_search_number = 0
        self._advanced_search_pending = None
        self._advanced_search_result = None
        # Идентификатор сравнения: новое сравнение (или сброс точки A) отменяет
        # результаты прежнего, включая diff файла.
        self._comparison_id = 0
        self._branch_comparison_ticket = None
        self._branch_comparison_result = None
        # Идентификатор истории файла: новый стартовый коммит/путь отменяет
        # результаты прежней истории и её diff (FR-HIST-10).
        self._file_history_id = 0
        self._repository: Repository | None = None
        self._workspace: WorkspaceData | None = None
        self._write_keys: dict[str, str] = {}
        self._changes: tuple[ChangedFile, ...] = ()
        # Последнее опубликованное состояние операции и её поколение. Результаты
        # задач, запущенных для прежнего состояния/сессии, не применяются.
        self._operation_state: GitOperationState | None = None
        self._operation_id = 0
        self._operation_kind: GitOperationKind | None = None
        self._displayed_snapshot: GitOperationSnapshot | None = None
        self._changes_request = 0
        self._changes_submission: tuple[int, int | None, int] | None = None
        self._rebase_workspace_unreadable = False
        self._changes_view: int | None = None
        self._rebase_busy = False
        self._awaiting_rebase_read = False
        self._rebase_read_failed = False

    @property
    def location(self) -> RepositoryLocation | None:
        return self._location

    @property
    def task_scope(self) -> TaskRunnerScope | None:
        return self._runner if isinstance(self._runner, TaskRunnerScope) else None

    @property
    def write_in_progress(self) -> bool:
        scope = self.task_scope
        return bool(self.foreground_action_waiting or self.foreground_action_depth or self._pending_remote is not None or (scope and scope.has_writes()) or self.confirmed_write_busy
                    or self.recovery_busy or self.rebase_write_busy)

    def _set_location(self, location: RepositoryLocation | None) -> None:
        self._location = location
        if self.task_scope is not None:
            if location is None:
                self.task_scope.set_journal_repository(None)
            self.task_scope.set_read_guard(
                partial(self._repository_service.verify_directories, location) if location else None
            )

    def verify_opened_directories(self, location: RepositoryLocation) -> bool:
        try:
            self._repository_service.verify_directories(location)
        except (RepositoryLocationChangedError, OSError, RuntimeError, ValueError):
            return False
        return True

    def check_favorite_locations(self, entries: tuple[FavoriteRepository, ...], *, on_checked, on_failed) -> bool:
        def work():
            # Filesystem identity/pointer checks only; no Git commands on startup.
            return tuple((entry, self._repository_service.favorite_unavailable_reason(entry)) for entry in entries)
        task = self._runner.submit(work, name='favorites-check', key='favorites-check',
                                   journal_source=GitCommandSource.BACKGROUND)
        if task is None:
            return False
        task.succeeded.connect(on_checked)
        task.failed.connect(on_failed)
        return True

    def probe_repository(self, path: str, *, on_opened, on_failed, local_drop=False) -> bool:
        """Validate a candidate without changing the owner of the active view."""
        def open_candidate():
            if local_drop:
                from git_visualizer.application.services.drop_paths import validate_dropped_directory
                return self._repository_service.open_context(validate_dropped_directory(path))
            return self._repository_service.open_context(path)
        task = self._runner.submit(
            open_candidate,
            name="probe-repository", key="probe-repository",
        )
        if task is None:
            return False
        task.succeeded.connect(on_opened)
        task.failed.connect(on_failed)
        return True

    def probe_close_operation(self, *, on_checked, on_failed) -> bool:
        repository, session = self._repository, self._session
        if repository is None:
            return False
        task = self._runner.submit(
            partial(self._operation_service.has_operation_markers, repository),
            name="close-tab-state", key=f"close-tab:{session}",
        )
        if task is None:
            return False
        def deliver(markers_present):
            if session == self._session and repository is self._repository:
                on_checked(markers_present)
            else:
                on_failed(None)
        task.succeeded.connect(deliver)
        task.failed.connect(on_failed)
        return True

    def adopt_repository(self, opened: OpenedRepository) -> None:
        """A new owner adopts the successfully checked candidate, not another tab."""
        session = self._begin_repository_session()
        self.repository_opening.emit(str(opened.repository.path))
        self._handle_repository_opened(session, opened)

    def _destination_key(self, path: str, legacy: str) -> str | ResourceKey:
        if self.task_scope is None:
            return legacy
        try:
            destination = normcase(str(Path(path).resolve(strict=False)))
        except (OSError, RuntimeError, ValueError):
            destination = normcase(str(Path(path).absolute()))
        return ResourceKey(resources=(f"destination:{destination}",))

    def _open_candidate(self, path: str):
        if self.task_scope is not None:
            return self._repository_service.open_context(path)
        return self._repository_service.open_repository(path)

    def _init_candidate(self, path: str, *, confirmed: bool):
        result = self._repository_service.init_repository(path, confirmed=confirmed)
        return self._repository_service.context_for(result) if self.task_scope else result

    def _clone_candidate(self, *, source: str, destination: str, options=None, target_plan=None):
        if options is None:
            result = self._repository_service.clone_repository(source=source, destination=destination)
        else:
            result = self._repository_service.clone_repository(source=source, destination=destination,
                options=options, target_plan=target_plan)
        if isinstance(result, OpenedRepository):
            return result
        return self._repository_service.context_for(result) if self.task_scope else result

    @property
    def repository(self) -> Repository | None:
        return self._repository

    @property
    def workspace(self) -> WorkspaceData | None:
        return self._workspace

    @property
    def changes(self) -> tuple[ChangedFile, ...]:
        """Последний загруженный статус рабочей директории."""
        return self._changes

    @property
    def operation_state(self) -> GitOperationState | None:
        """Последнее обнаруженное состояние незавершённой операции."""
        return self._operation_state

    @property
    def is_loading(self) -> bool:
        """Идёт ли загрузка данных текущего открытого репозитория."""
        return self._runner.is_running(self._load_key())

    @property
    def history_limit(self) -> int:
        """Лимит коммитов, который применяется к следующим загрузкам истории."""
        return self._history_limit

    def set_history_limit(self, limit: int) -> None:
        """Меняет лимит загрузки коммитов (пользовательская настройка).

        Уже загруженная история не перезагружается: новое значение действует при
        следующем открытии репозитория или ручном обновлении.

        :raises ValueError: ``limit`` меньше 1.
        """
        if limit < 1:
            raise ValueError(f"History limit must be positive, got {limit}")
        self._history_limit = limit

    @property
    def rebase_write_busy(self) -> bool:
        return self._rebase_busy

    @property
    def displayed_operation(self) -> GitOperationSnapshot | None:
        return self._displayed_snapshot

    def close_operation_view(self, view: int) -> None:
        if self._changes_view == view:
            self._changes_view = None
            self._changes_request += 1
            # Do not publish a result or modal error belonging to the closed view.
            if self._awaiting_rebase_read:
                self.load_changes()

    def check_git_environment(self) -> None:
        """Проверяет наличие и версию Git в фоне."""
        task = self._runner.submit(
            self._git_environment_service.check,
            name="git-environment",
            key="git-environment", journal_source=GitCommandSource.BACKGROUND,
        )
        if task is None:
            return
        task.succeeded.connect(self.git_environment_ready)
        task.failed.connect(self.git_environment_failed)

    def _begin_repository_session(self) -> int:
        self.cancel_pending_remote(tr('Репозиторий изменился.'))
        self.close_branch_review(self._branch_review_view)
        self.close_reset(self._reset_view)
        self.close_reflog(self._reflog_view)
        self.close_repository_tree(self._tree_view)
        self.close_snapshot_file(self._snapshot_file_view)
        self.cancel_worktree_view()
        self.cancel_submodule_view()
        self.cancel_git_config_view()
        self._snapshot_file_sources(None)
        self._set_location(None)
        self.recovery_read_failed = False
        self.cancel_comparison()
        self.cancel_search()
        self._session += 1
        self.clone_summary = None
        if self.task_scope is not None:
            self.task_scope.generation = self._session
        self._repository = None
        self._workspace = None
        self._changes = ()
        self._operation_state = None
        self._operation_id += 1
        self._operation_kind = None
        self._displayed_snapshot = None
        self._changes_submission = None
        self._rebase_workspace_unreadable = False
        self._rebase_read_failed = False
        self._changes_view = None
        return self._session

    def open_repository(self, path: str) -> None:
        """Открывает репозиторий по выбранному пути и загружает его данные."""
        if self._rebase_busy or self.recovery_busy or self.confirmed_write_busy:
            return
        session = self._begin_repository_session()
        self.repository_opening.emit(path)

        task = self._runner.submit(
            partial(self._open_candidate, path),
            name="open-repository",
            key=f"open:{session}",
        )
        if task is None:
            return
        task.succeeded.connect(partial(self._handle_repository_opened, session))
        task.failed.connect(partial(self._handle_open_failed, session))

    def init_repository(self, path: str, *, confirmed: bool = False) -> bool:
        """Создаёт новый репозиторий и загружает его данные в фоне.

        Проверки пути и подтверждение непустой/отсутствующей папки выполняет
        ``RepositoryService``; при необходимости подтверждения задача завершается
        ``init_failed`` с ``InitConfirmationRequiredError``, а Presentation
        повторяет вызов с ``confirmed=True``. После успеха сервис открывает
        репозиторий существующим сценарием, а контроллер ведёт себя как при
        обычном открытии: сохраняет модель и загружает историю, ветки и remote.
        """
        if self._rebase_busy or self.recovery_busy or self.confirmed_write_busy:
            return False
        key = self._destination_key(path, f"init:{self._session+1}")
        if self._runner.is_running(key):
            return False
        session = self._begin_repository_session()

        task = self._runner.submit(
            partial(self._init_candidate, path, confirmed=confirmed),
            name="init-repository", key=key,
        )
        if task is None:
            return False
        self.repository_init_started.emit(path)
        task.succeeded.connect(
            partial(self._handle_repository_initialized, session)
        )
        task.failed.connect(partial(self._handle_init_failed, session))
        return True

    def clone_repository(self, *, source: str, destination: str, options=None) -> bool:
        """Клонирует в фоне и передаёт открытую модель обычному обработчику."""
        if self._rebase_busy or self.recovery_busy or self.confirmed_write_busy:
            return False
        if self.task_scope is not None:
            self.task_scope.generation = self._session + 1
        key = self._destination_key(destination, "clone-repository")
        candidate = partial(self._clone_candidate, source=source, destination=destination)
        if options is not None:
            try:
                plan = self._repository_service.prepare_clone_target(destination)
                candidate = partial(self._clone_candidate, source=source, destination=destination,
                                    options=options, target_plan=plan)
                if self.task_scope is not None:
                    key = ResourceKey(resources=(f"destination:{normcase(str(plan.path))}",
                                                 f"destination-parent:{plan.parent.key}"))
            except CloneValidationError as error:
                def rejected(error=error):
                    raise error
                candidate = rejected
        task = self._runner.submit(candidate, name="clone-repository", key=key)
        if task is None:
            if self.task_scope is not None:
                self.task_scope.generation = self._session
            return False
        session = self._begin_repository_session()
        task.succeeded.connect(partial(self._handle_repository_opened, session))
        task.failed.connect(partial(self._handle_clone_failed, session))
        self.repository_opening.emit(destination)
        return True

    def _handle_clone_failed(self, session: int, failure: TaskFailure) -> None:
        if session == self._session:
            self.clone_failed.emit(failure)

    def request_local_refresh(self, diff_target, accept, on_finished,
                              *, journal_source=GitCommandSource.BACKGROUND, cancelled=None) -> bool:
        from git_visualizer.domain.models.local_refresh import LocalRefreshObsolete, check_local_refresh

        baseline, location, scope = self._workspace, self._location, self.task_scope
        if (baseline is None or location is None or scope is None or self._local_refresh_service is None
                or self.write_in_progress or scope.active_tasks()):
            return False
        key = self._write_key(baseline.repository)
        if scope.is_running(key):
            return False
        session = self._session
        def applied(result):
            if result is None:
                # A deliberately obsolete sample has no data or permission
                # to publish. Its worker still finished normally; waiting
                # foreground actions independently reprove their own view.
                return
            if session != self._session or self._workspace is not baseline or not accept():
                return
            self._repository = result.workspace.repository
            self._workspace = result.workspace
            self._local_refs = result.refs
            self.local_refresh_applying = True
            try:
                self._apply_snapshot(result.snapshot)
                self.local_refresh_applied.emit(result)
            finally:
                self.local_refresh_applying = False
        def failed(failure):
            if session == self._session and accept():
                unavailable = isinstance(failure.exception, GitLocalReadUnavailable)
                self.local_refresh_failed.emit(unavailable)
                if journal_source is GitCommandSource.MANUAL:
                    self.manual_local_refresh_failed.emit(unavailable)
        refs, limit = self._local_refs, self._history_limit
        def work():
            try:
                check_local_refresh(cancelled)
                result = (self._local_refresh_service.collect(baseline, refs, diff_target, limit)
                          if cancelled is None else
                          self._local_refresh_service.collect(baseline, refs, diff_target, limit, cancelled))
                self._repository_service.verify_directories(location)
                check_local_refresh(cancelled)
                return result
            except LocalRefreshObsolete:
                # Intentional abandonment of a read-only sample is not a
                # failed Git operation. Keep its reservation until this
                # return; no result is applied, and a pending foreground
                # action still validates all fresh evidence after finished.
                # All genuine Git/IO/proof errors continue through failed.
                return None
        task = scope.submit(work, name='local-refresh', journal_source=journal_source,
                            key=ResourceKey(resources=key.resources,
                                writing=False, validate=partial(self._repository_service.verify_directories, location)))
        if task is None:
            return False
        task.succeeded.connect(applied)
        task.failed.connect(failed)
        task.finished.connect(on_finished)
        self.local_refresh_started.emit()
        return True

    def refresh(self) -> bool:
        """Запускает повторную загрузку истории и веток.

        :return: ``True``, если задача поставлена; ``False``, если репозиторий
            не открыт или загрузка уже идёт.
        """
        if self.recovery_busy or self.confirmed_write_busy:
            return False
        self.reset_refresh.emit()
        if self._tree_commit is not None:
            self.refresh_repository_tree(self._tree_view)
        if self._snapshot_file_target is not None:
            self.refresh_snapshot_file(self._snapshot_file_view)
        if self.recovery_read_failed:
            return self._reconcile_recovery(None)
        if self._reflog_open:
            self.request_reflog(self._reflog_view)
        if self._operation_kind is GitOperationKind.REBASE or self._rebase_read_failed:
            self._changes_request += 1
            self._changes_view = None
        return self._load_workspace()


    def open_reflog(self) -> int:
        self._reflog_view += 1
        self._reflog_rows = ()
        self._reflog_more = False
        self._reflog_open = True
        return self._reflog_view

    def close_reflog(self, view: int) -> None:
        if self._reflog_open and view == self._reflog_view and not self.recovery_busy:
            self._reflog_open = self._reflog_more = False
            self._reflog_rows = ()
            self._reflog_request += 1
            self._reflog_target = self._recovery_ticket = None

    def request_reflog(self, view: int, *, more: bool = False) -> bool:
        repository = self.repository
        if not repository or not self._reflog_open or view != self._reflog_view or self.recovery_busy or self.confirmed_write_busy:
            return False
        if self.recovery_read_failed:
            return self._reconcile_recovery(None)
        if more and (not self._reflog_more or not self._reflog_rows):
            return False
        skip = len(self._reflog_rows) if more else 0
        target = (self._session, view, skip)
        if more and self._reflog_target == target:
            return False
        self._reflog_target = target
        self._reflog_request += 1
        number = self._reflog_request
        anchor = self._reflog_rows[0] if more else None
        key = f"reflog:{self._session}:{view}"

        def current() -> bool:
            return (self._session == target[0] and self._reflog_open and self._reflog_view == view
                    and self._reflog_request == number and self._reflog_target == target)

        def start() -> None:
            if not current():
                return
            task = self._runner.submit(partial(self._history_service.get_reflog_page, repository,
                skip=skip, first=anchor), name="reflog", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            def ready(page) -> None:
                if current():
                    self._reflog_target = None
                    self._publish_reflog_page(view, page)
            def failed(failure) -> None:
                if current():
                    self._reflog_target = None
                    self.reflog_failed.emit(view, failure.exception)
            task.succeeded.connect(ready)
            task.failed.connect(failed)

        self.reflog_loading.emit(view)
        start()
        return True

    def _publish_reflog_page(self, view, page) -> None:
        self._reflog_rows = (self._reflog_rows if page.offset else ()) + page.entries
        self._reflog_more = page.has_more
        self.reflog_page.emit(view, page)

    def prepare_recovery(self, view: int, oid: str) -> bool:
        if (not self.repository or self.recovery_busy or self._rebase_busy or self._rebase_read_failed
                or self.recovery_read_failed or self._displayed_snapshot is None or self._operation_state
                or not self._reflog_open or self._reflog_view != view
                or not any(row.oid == oid for row in self._reflog_rows)):
            return False
        self._recovery_ticket = (self._session, view, oid)
        return True

    def recover_reflog(self, view: int, name: str, oid: str) -> bool:
        if (self._recovery_ticket != (self._session, view, oid) or not self._reflog_open
                or self._reflog_view != view or self._operation_state or self._rebase_busy
                or self._rebase_read_failed or self.recovery_read_failed or self.recovery_busy
                or self.is_loading):
            return False
        self._recovery_ticket = None
        return self._reconcile_recovery((name, oid))

    def _reconcile_recovery(self, target: tuple[str, str] | None) -> bool:
        repository = self.repository
        if not repository or self.recovery_busy or self.confirmed_write_busy:
            return False
        session, view = self._session, self._reflog_view
        limit = max(self.history_limit, len(self.workspace.commits) if self.workspace else 0)
        def work():
            error = None
            if target:
                try:
                    self._branch_service.create_recovery_branch(repository, name=target[0], oid=target[1])
                except Exception as exc:
                    error = exc
            # Keep the writer lock through reconciliation, including refusals and timeouts.
            try:
                snapshot, revert_error = self._load_changes_with_revert_availability(repository)
                workspace = self._open_and_load(repository.path, history_limit=limit)
                page = self._history_service.get_reflog_page(workspace.repository)
            except Exception as exc:
                return error, exc, None
            return error, None, (snapshot, revert_error, workspace, page)

        task = self._runner.submit(work, key=self._write_key(repository), name="reflog-recovery")
        if task is None:
            return False
        self.recovery_busy = True
        self._changes_request += 1
        self._reflog_request += 1
        self._reflog_target = None
        self.recovery_started.emit(view)
        def done(result):
            if session != self._session:
                return
            error, read_error, data = result
            self.recovery_read_failed = read_error is not None
            if data:
                snapshot, revert_error, workspace, page = data
                self._handle_reloaded_workspace(session, workspace)
                self._apply_snapshot(snapshot)
                self.revert_availability_changed.emit(revert_error)
                if self._reflog_open and view == self._reflog_view:
                    self._publish_reflog_page(view, page)
            self.recovery_busy = False
            self.recovery_finished.emit(view, target[0] if target else "", error, read_error)
        task.succeeded.connect(done)
        task.failed.connect(lambda f: done((f.exception, None if isinstance(f.exception, ManualActionCancelled) else f.exception, None)))
        return True

    def load_more_history(self, *, local_only: bool = False) -> bool:
        """Догружает страницу более старой истории (ТЗ FR-HIST-07).

        Следующая страница запрашивается со смещением, равным числу уже
        загруженных коммитов, и добавляется к ним: граф продолжается вниз, а
        координаты уже загруженных узлов не меняются (раскладка назначает дорожки
        сверху вниз). Ветки, remote и метки refs не изменились и переиспользуются.

        Задача делит ключ с загрузкой истории, поэтому не выполняется параллельно
        с ней и с ручным обновлением.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт, история загружена полностью или загрузка уже идёт.
        """
        repository = self._repository
        workspace = self._workspace
        if (
            repository is None
            or workspace is None
            or self.recovery_busy or self.confirmed_write_busy
            or not workspace.has_more_history
        ):
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._load_older_history, repository, workspace,
                    **({"local_only": True} if local_only else {})),
            name="load-older-history",
            key=self._load_key(),
        )
        if task is None:
            return False
        self.older_history_loading.emit()
        task.succeeded.connect(partial(self._handle_older_history_loaded, session))
        task.failed.connect(partial(self._handle_older_history_failed, session))
        return True

    def cancel_search(self):
        self._search_id += 1
        self._advanced_search_number += 1
        self._advanced_search_pending = None
        self._advanced_search_result = None

    def _search_advanced(self, query, *, skip: int, append: bool) -> bool:
        repository = self._repository
        if repository is None or not isinstance(query, (SearchFilters, SearchQuery)) or (not append and skip != 0):
            return False
        session = self._session
        if append:
            snapshot = self._advanced_search_result
            if (not isinstance(query, SearchQuery) or snapshot is None
                    or snapshot[:2] != (session, self._search_id)
                    or snapshot[2] != query or snapshot[3] != skip or not snapshot[4]):
                return False
        else:
            pending = self._advanced_search_pending
            if pending is not None and pending[0] == session and pending[3:] == (query, skip, False):
                return False
            if isinstance(query, SearchFilters) and query.branch_ref is not None:
                candidates = {branch.ref_name for branch in self._workspace.branches
                              if branch.is_comparable} if self._workspace is not None else set()
                if query.branch_ref not in candidates:
                    self.cancel_search()
                    self.search_failed.emit(TaskFailure.from_exception(InvalidSearchQueryError(SEARCH_QUERY_BRANCH)))
                    return True
            self.cancel_search()
        if append and self._advanced_search_pending is not None:
            return False
        self._advanced_search_number += 1
        search_id = self._search_id
        ticket = (session, search_id, self._advanced_search_number, query, skip, append)
        self._advanced_search_pending = ticket
        key = f"advanced_search:{session}:{id(self)}"
        self.search_started.emit()

        def current():
            return (self._session == session and self._search_id == search_id
                    and self._advanced_search_pending == ticket)

        def publish(result, error=False):
            if not current():
                return
            self._advanced_search_pending = None
            if error:
                self.search_failed.emit(result)
                return
            prepared, page = result
            self._advanced_search_result = (session, search_id, prepared, skip + len(page.commits), page.has_more)
            self.search_loaded.emit(CommitSearchResults(
                query=prepared.text, commits=page.commits, has_more=page.has_more,
                skip=skip, append=append, prepared_query=prepared,
            ))

        def start():
            if not current():
                return
            task = self._runner.submit(partial(self._advanced_search_worker, repository, query, skip),
                                       name="advanced-search", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active is not None:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            task.succeeded.connect(publish)
            task.failed.connect(lambda failure: publish(failure, True))
        start()
        return True

    def _advanced_search_worker(self, repository: Repository, query, skip: int):
        prepared = (self._history_service.prepare_advanced_search(repository, query)
                    if isinstance(query, SearchFilters) else query)
        return prepared, self._history_service.search_commits(repository, query=prepared, skip=skip)

    def search_commits(
        self, query: str | SearchFilters | SearchQuery, *, skip: int = 0, append: bool = False
    ) -> bool:
        """Запускает поиск коммитов по сообщениям в фоновой задаче (FR-HIST-09).

        Новый запрос увеличивает ``_search_id``: результат прежнего поиска
        отбрасывается, даже если придёт позже. Каждая страница идёт отдельной
        задачей с уникальным ключом, поэтому новый поиск не блокируется
        незавершённой страницей прежнего, а повтор той же страницы блокируется.

        ``skip`` — число уже показанных результатов; ``append=True`` дописывает
        следующую страницу к ним. Размер страницы задаёт Application
        (``SEARCH_RESULT_LIMIT``), настройка ``history/limit`` не применяется.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или запрос этой страницы уже выполняется.
        """
        if not isinstance(query, str):
            return self._search_advanced(query, skip=skip, append=append)
        repository = self._repository
        if repository is None:
            return False
        if not append:
            self.cancel_search()
        search_id = self._search_id
        session = self._session
        # Запрос как есть: проверку и нормализацию выполняет Application до Git.
        task = self._runner.submit(
            partial(self._search_commits, repository, query, skip),
            name="search-commits",
            key=f"search-commits:{session}:{search_id}:{skip}",
        )
        if task is None:
            return False
        self.search_started.emit()
        task.succeeded.connect(
            partial(
                self._handle_search_loaded,
                session,
                search_id,
                query,
                skip,
                append,
            )
        )
        task.failed.connect(
            partial(self._handle_search_failed, session, search_id)
        )
        return True

    def close_repository(self) -> None:
        """Закрывает текущий репозиторий; результаты старых задач игнорируются."""
        if self._rebase_busy or self.recovery_busy or self.confirmed_write_busy or self.write_in_progress:
            return
        self.close_branch_review(self._branch_review_view)
        self.close_reset(self._reset_view)
        self.close_reflog(self._reflog_view)
        self.close_repository_tree(self._tree_view)
        self.close_snapshot_file(self._snapshot_file_view)
        self.cancel_worktree_view()
        self.cancel_submodule_view()
        self.cancel_git_config_view()
        self._snapshot_file_sources(None)
        self._set_location(None)
        self.recovery_read_failed = False
        self.cancel_comparison()
        self.cancel_search()
        self._session += 1
        if self.task_scope is not None:
            self.task_scope.generation = self._session
        self._repository = None
        self._workspace = None
        self._changes = ()
        self._operation_state = None
        self._operation_id += 1
        self._operation_kind = None
        self._displayed_snapshot = None
        self._changes_submission = None
        self._rebase_workspace_unreadable = False
        self._rebase_read_failed = False
        self._changes_view = None
        self.repository_closed.emit()

    def load_commit_files(self, commit_hash: str, *, local_only: bool = False) -> bool:
        """Запускает фоновую загрузку файлов выбранного коммита.

        :return: ``True``, если задача поставлена. ``False`` — коммит не найден,
            репозиторий закрыт или такая загрузка уже идёт.
        """
        self._snapshot_file_sources(commit_hash)
        repository = self._repository
        commit = self._find_commit(commit_hash)
        if repository is None or commit is None:
            return False

        session = self._session
        task = self._runner.submit(
            partial(self._load_commit_files, repository, commit,
                    **({"local_only": True} if local_only else {})),
            name="commit-files",
            key=f"commit-files:{session}:{commit_hash}",
        )
        if task is None:
            return False
        self.commit_files_loading.emit(commit_hash)
        task.succeeded.connect(
            partial(self._handle_commit_files_loaded, session, commit_hash)
        )
        task.failed.connect(
            partial(self._handle_commit_files_failed, session, commit_hash)
        )
        return True

    def _request_historical_diff(self, *, name, target, work, loading, ready, failed, valid=None):
        """One latest-request lane per DiffOverlay; no stale results on reopen."""
        session = self._session
        pending = self._historical_diff_pending
        if pending is not None and pending[0] == session and pending[2] == target:
            return False
        self._historical_diff_number += 1
        ticket = (session, self._historical_diff_number, target)
        self._historical_diff_pending = ticket
        loading()
        key = f"side_by_side:{session}:{id(self)}"

        def current():
            return (self._session == session and self._historical_diff_pending == ticket
                    and (valid is None or valid()))

        def publish(result, error=False):
            if current():
                self._historical_diff_pending = None
                (failed if error else ready)(result)

        def start():
            if not current():
                return
            task = self._runner.submit(work, name=name, key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active is not None:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            task.succeeded.connect(publish)
            task.failed.connect(lambda failure: publish(failure, True))
        start()
        return True

    def cancel_historical_diff(self):
        self._historical_diff_number += 1
        self._historical_diff_pending = None

    @staticmethod
    def _historical_change_key(change):
        return (change.path, change.old_path, change.change_type, change.raw_path, change.raw_old_path)

    def load_file_diff(self, commit_hash: str, file_change: FileChange) -> bool:
        repository = self._repository
        commit = self._find_commit(commit_hash)
        if repository is None or commit is None:
            return False
        args = (commit_hash, file_change.path)
        return self._request_historical_diff(
            name="file-diff", target=("commit", commit_hash, self._historical_change_key(file_change)),
            work=partial(self._load_file_diff, repository, commit, file_change),
            loading=partial(self.file_diff_loading.emit, *args),
            ready=partial(self.file_diff_loaded.emit, *args),
            failed=partial(self.file_diff_failed.emit, *args),
        )

    def load_file_history(
        self, start_commit_hash: str, path: str, *, skip: int = 0
    ) -> bool:
        """Запускает фоновую загрузку истории одного файла (FR-HIST-10).

        ``skip`` — сколько записей уже показано; Infrastructure получает записи с
        начала до кумулятивного лимита, а страницу отбрасывает Application.
        Запрос с ``skip == 0`` начинает новую историю и отменяет результаты
        прежней (``_file_history_id``), включая diff её записи.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий закрыт,
            путь или hash пуст либо такая страница уже загружается.
        """
        repository = self._repository
        if repository is None or not start_commit_hash or not path or skip < 0:
            return False
        if skip == 0:
            self._file_history_id += 1
        request_id = self._file_history_id
        session = self._session
        task = self._runner.submit(
            partial(self._load_file_history, repository, start_commit_hash, path, skip),
            name="file-history",
            key=f"file-history:{session}:{request_id}:{skip}",
        )
        if task is None:
            return False
        self.file_history_loading.emit(start_commit_hash, path, skip)
        task.succeeded.connect(
            partial(
                self._handle_file_history_loaded,
                session,
                request_id,
                start_commit_hash,
                path,
                skip,
            )
        )
        task.failed.connect(
            partial(
                self._handle_file_history_failed,
                session,
                request_id,
                start_commit_hash,
                path,
                skip,
            )
        )
        return True

    def load_file_history_diff(self, commit: Commit, file_change: FileChange) -> bool:
        repository = self._repository
        if repository is None:
            return False
        request_id = self._file_history_id
        args = (commit.hash, file_change.path)
        return self._request_historical_diff(
            name="file-history-diff",
            target=("history", request_id, commit.hash, self._historical_change_key(file_change)),
            work=partial(self._load_file_history_diff, repository, commit, file_change),
            loading=partial(self.file_history_diff_loading.emit, *args),
            ready=partial(self.file_history_diff_loaded.emit, *args),
            failed=partial(self.file_history_diff_failed.emit, *args),
            valid=lambda: request_id == self._file_history_id,
        )

    def cancel_comparison(self):
        self._comparison_id += 1
        self._branch_comparison_ticket = None
        self._branch_comparison_result = None

    def compare_branches(self, refs: tuple[str, str]) -> bool:
        repository = self._repository
        if repository is None:
            return False
        try:
            validate_branch_pair(refs)
        except ValueError:
            return False
        workspace = self._workspace
        if workspace is None:
            return False
        candidates = {branch.ref_name for branch in workspace.branches
                      if branch.is_comparable}
        if not all(ref in candidates for ref in refs):
            return False
        session = self._session
        ticket = self._branch_comparison_ticket
        if ticket is not None and ticket[0] == session and ticket[2] == refs:
            return False
        self.cancel_comparison()
        number = self._comparison_id
        ticket = (session, number, refs)
        self._branch_comparison_ticket = ticket
        key = f"branch_comparison:{session}:{id(self)}"

        def current():
            return (self._session == session and self._comparison_id == number
                    and self._branch_comparison_ticket == ticket)

        def publish(result, error=False):
            if not current():
                return
            self._branch_comparison_ticket = None
            if error:
                self.branch_comparison_failed.emit(refs, result)
            else:
                self._branch_comparison_result = (session, number, result)
                self.branch_comparison_loaded.emit(refs, result)

        def start():
            if not current():
                return
            task = self._runner.submit(partial(self._compare_branches, repository, refs),
                                       name="branch-comparison", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active is not None:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            task.succeeded.connect(publish)
            task.failed.connect(lambda failure: publish(failure, True))
        start()
        return True

    def _compare_branches(self, repository: Repository, refs: tuple[str, str]) -> BranchComparison:
        timeout = DEFAULT_COMPARISON_TIMEOUT_SECONDS
        a, b = self._branch_service.resolve_branch_pair(repository, refs=refs, timeout=timeout)
        return self._diff_service.compare_branch_tips(
            repository, BranchTip(ref_name=refs[0], hash=a), BranchTip(ref_name=refs[1], hash=b),
            timeout=timeout,
        )

    def compare_commits(self, base_hash: str, target_hash: str) -> bool:
        """Запускает фоновое сравнение двух коммитов (FR-DIFF-09).

        Оба коммита уже загружены в граф. Каждое новое сравнение увеличивает
        ``_comparison_id``: результаты прежнего сравнения и его diff файла
        отбрасываются, даже если придут позже. Сравнение коммита с самим собой
        сюда не ставится — его отклоняет UI, а Application дополнительно
        поднимает ``ValueError``, если проверку обошли.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий или
            коммит не найдены, A и B совпадают либо такая задача уже выполняется.
        """
        repository = self._repository
        base = self._find_commit(base_hash)
        target = self._find_commit(target_hash)
        if repository is None or base is None or target is None:
            return False
        if base_hash == target_hash:
            return False

        self.cancel_comparison()
        comparison_id = self._comparison_id
        session = self._session
        task = self._runner.submit(
            partial(self._compare_commits, repository, base, target),
            name="commit-comparison",
            key=f"commit-comparison:{session}:{comparison_id}",
        )
        if task is None:
            return False
        self.comparison_loading.emit(base_hash, target_hash)
        task.succeeded.connect(
            partial(
                self._handle_comparison_loaded,
                session,
                comparison_id,
                base_hash,
                target_hash,
            )
        )
        task.failed.connect(
            partial(
                self._handle_comparison_failed,
                session,
                comparison_id,
                base_hash,
                target_hash,
            )
        )
        return True

    def load_comparison_diff(self, base_hash: str, target_hash: str, file_change: FileChange) -> bool:
        repository = self._repository
        comparison_id = self._comparison_id
        if repository is None or base_hash == target_hash:
            return False
        fixed = self._branch_comparison_result
        if fixed is not None and fixed[:2] == (self._session, comparison_id):
            result = fixed[2]
            base, target = result.base, result.target
            if (base.hash != base_hash or target.hash != target_hash
                    or not any(file.change is file_change for file in result.comparison.files)):
                return False
        else:
            base = self._find_commit(base_hash)
            target = self._find_commit(target_hash)
            if base is None or target is None:
                return False
        args = (base_hash, target_hash, file_change.path)
        return self._request_historical_diff(
            name="comparison-file-diff",
            target=("comparison", comparison_id, base_hash, target_hash, self._historical_change_key(file_change)),
            work=partial(self._comparison_file_diff, repository, base, target, file_change),
            loading=partial(self.comparison_diff_loading.emit, *args),
            ready=partial(self.comparison_diff_loaded.emit, *args),
            failed=partial(self.comparison_diff_failed.emit, *args),
            valid=lambda: comparison_id == self._comparison_id,
        )

    def wait_for_done(self, msecs: int = -1) -> bool:
        """Дожидается завершения фоновых задач (используется при закрытии окна)."""
        return self._runner.wait_for_done(msecs)

    def active_task_names(self) -> tuple[str, ...]:
        """Имена незавершённых фоновых задач (pending/running) без повторов.

        Presentation использует список при закрытии окна: по именам видно, какие
        операции ещё выполняются, и пользователь решает, ждать их или нет.
        Вызывается только в GUI-потоке.
        """
        names: dict[str, None] = {}
        for task in self._runner.active_tasks():
            names.setdefault(task.name)
        return tuple(names)

    def load_changes(self, *, view: int | None = None, replace: bool = False, guarded_clone: bool = False) -> bool:
        """Запускает фоновое обновление изменений и состояния операции.

        Один worker читает status и markers и публикует согласованный снимок:
        ``changes_loaded`` и ``operation_state_changed``. Поэтому состояние
        операции обновляется при открытии репозитория, ручном Refresh Changes,
        после успеха/ошибки/таймаута любой операции записи и после перезагрузки
        репозитория — отдельного механизма/второго parser-а нет.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или статус уже загружается.
        """
        repository = self._repository
        if repository is None:
            return False

        session = self._session
        if self._rebase_workspace_unreadable:
            return self.refresh()
        if self.confirmed_write_busy or self.recovery_busy or (self._rebase_busy and not self._awaiting_rebase_read):
            return False
        key = f"rebase_state:{session}:{view}" if view is not None else f"changes:{session}"
        task = self._runner.submit(
            partial(self._load_changes_with_revert_availability, repository, guarded_clone=True) if guarded_clone else
            partial(self._load_changes_with_revert_availability, repository), name="changes", key=key)
        if task is None and not replace and self._changes_submission == (session, view, self._changes_request):
            return False  # the same live read already owns the result
        self._changes_request += 1
        number = self._changes_request
        self._changes_view = view

        def current() -> bool:
            return session == self._session and number == self._changes_request and view == self._changes_view

        if task is None:
            active = self._runner.active_task(key)
            if active is not None:
                active.finished.connect(lambda: QTimer.singleShot(0, lambda: current() and self.load_changes(view=view, **({'guarded_clone': True} if guarded_clone else {}))))
            return False
        self._changes_submission = (session, view, number)
        if view is None:
            self.changes_loading.emit()
        task.succeeded.connect(lambda result: current() and self._handle_changes_snapshot_loaded(session, *result))
        task.failed.connect(lambda failure: current() and self._handle_changes_failed(session, failure))
        return True

    @property
    def conflict_editor_session(self):
        return (self._session, self._operation_id)

    def conflict_editor_task(self, path, session, kind, permit, *, document=None, text=None):
        repository = self._repository
        def current():
            return permit.is_set() and session == self.conflict_editor_session
        if not current() or repository is None:
            return None
        if document is None:
            work = partial(self._operation_service.read_conflict_stages, repository, path,
                           expected_kind=kind, expected_location=self._location)
            return self._runner.submit(work, name="conflict-editor-read",
                                       key=f"conflict-editor:{session}:{id(permit)}")
        if self._rebase_busy or self._rebase_read_failed or self.recovery_read_failed:
            return None
        work = partial(self._operation_service.save_resolution, repository, document, text, is_current=current)
        return self._runner.submit(work, name="conflict-editor-save", key=self._write_key(repository))

    def mark_conflict_resolved(self, path: str, *, editor_document=None) -> bool:
        """Отмечает разрешённым конфликтный путь в фоновой задаче.

        Application заново проверяет, что путь входит в актуальный список
        unmerged-записей, и передаёт Git ровно этот путь.
        После команды status и operation state
        перечитываются; результат публикуется только для той же сессии и
        поколения операции.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        if self._rebase_busy or self._rebase_read_failed or self.recovery_read_failed:
            return False
        operation_id = self._operation_id
        is_rebase = self._operation_kind is GitOperationKind.REBASE
        kwargs = {"expected_snapshot": self._displayed_snapshot} if is_rebase else {}
        if editor_document is not None:
            kwargs["editor_document"] = editor_document
        task = self._runner.submit(
            partial(self._operation_service.mark_resolved, repository, path, **kwargs),
            name="mark-conflict-resolved",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        if is_rebase:
            self._rebase_busy = True
            self._changes_request += 1
        self.conflict_mark_started.emit(path)
        task.succeeded.connect(
            partial(
                self._handle_conflict_resolved,
                session,
                operation_id,
                path,
            )
        )
        task.failed.connect(
            partial(self._handle_conflict_resolution_failed, session, path)
        )
        return True

    def continue_operation(
        self, *, expected_kind: GitOperationKind | None = None,
        expected_snapshot: GitOperationSnapshot | None = None,
    ) -> bool:
        """Продолжает текущую поддерживаемую операцию."""
        return self._submit_operation_action(
            "continue",
            partial(self._operation_service.continue_operation, expected_kind=expected_kind,
                    **({"expected_snapshot": expected_snapshot} if expected_snapshot is not None else {})),
        )

    def skip_operation(
        self, *, expected_kind: GitOperationKind | None = None,
        expected_snapshot: GitOperationSnapshot | None = None,
    ) -> bool:
        """Пропускает текущий шаг Cherry-pick/Revert/Rebase."""
        return self._submit_operation_action(
            "skip",
            partial(self._operation_service.skip_operation, expected_kind=expected_kind,
                    **({"expected_snapshot": expected_snapshot} if expected_snapshot is not None else {})),
        )

    def abort_operation(
        self, *, expected_kind: GitOperationKind | None = None,
        expected_snapshot: GitOperationSnapshot | None = None,
    ) -> bool:
        """Отменяет текущую поддерживаемую операцию."""
        return self._submit_operation_action(
            "abort",
            partial(self._operation_service.abort_operation, expected_kind=expected_kind,
                    **({"expected_snapshot": expected_snapshot} if expected_snapshot is not None else {})),
        )

    def revert(self, commit_hash: str) -> bool:
        commit = self._find_commit(commit_hash)
        if commit is None or self.is_loading:
            return False
        return self._submit_operation_action(
            "revert", lambda repository: self._commit_service.revert(repository, commit)
        )

    def check_cherry_pick_availability(
        self, commit_hash: str, on_checked: Callable[[BaseException | None], None]
    ) -> None:
        repository = self._repository
        commit = self._find_commit(commit_hash)
        session = self._session
        if repository is None or commit is None or self.is_loading:
            on_checked(CherryPickUnavailableError("busy"))
            return
        write_key = self._write_key(repository)
        if self.has_nonlocal_blocker(write_key):
            on_checked(CherryPickUnavailableError("busy"))
            return

        def deliver(error: BaseException | None) -> None:
            if session != self._session:
                return
            if self.has_nonlocal_blocker(write_key):
                error = CherryPickUnavailableError("busy")
            on_checked(error)

        task = self._runner.submit(
            partial(self._commit_service.check_cherry_pick, repository, commit),
            name="check-cherry-pick",
        )
        if task is not None:
            task.succeeded.connect(lambda _result: deliver(None))
            task.failed.connect(lambda failure: deliver(failure.exception))

    def cherry_pick(self, commit_hash: str) -> bool:
        commit = self._find_commit(commit_hash)
        if commit is None or self.is_loading:
            return False
        return self._submit_operation_action(
            "cherry-pick",
            lambda repository: self._commit_service.cherry_pick(repository, commit),
        )

    def has_nonlocal_blocker(self, key) -> bool:
        scope = self.task_scope
        if scope is None:
            return self._runner.is_running(key)
        return any(t.writing or t.name != "local-refresh" for t in scope.blocking_tasks(key))

    def foreground_blockers(self, *, exclusive=False):
        if self.task_scope is None or self.repository is None:
            return ()
        return self.task_scope.blocking_tasks(self._write_key(self.repository, global_config=exclusive))

    def verify_foreground_evidence(self, repository, location, fingerprint, snapshot, *,
                                    require_tree=False, require_index=True):
        self._repository_service.verify_location(location)
        return self._local_refresh_service is not None and self._local_refresh_service.verify_manual_evidence(
            repository, fingerprint, snapshot, require_tree=require_tree, require_index=require_index)

    def prepare_merge(
        self, source_ref: str, on_checked: Callable[[BaseException | None], None]
    ) -> bool:
        """Проверяет Merge до подтверждения и отбрасывает результат старой сессии."""
        repository = self._repository
        session = self._session
        if repository is None or self.is_loading:
            return False
        write_key = self._write_key(repository)
        if self._runner.is_running(write_key):
            return False

        def deliver(error: BaseException | None) -> None:
            if session != self._session:
                return
            if self._runner.is_running(write_key):
                error = MergeUnavailableError("busy")
            on_checked(error)

        task = self._runner.submit(
            partial(self._branch_service.check_merge, repository, source_ref),
            name="check-merge",
            key=f"check-merge:{session}",
        )
        if task is None:
            return False
        task.succeeded.connect(lambda _result: deliver(None))
        task.failed.connect(lambda failure: deliver(failure.exception))
        return True

    def merge(self, source_ref: str) -> bool:
        if self.is_loading:
            return False
        return self._submit_operation_action(
            "merge",
            lambda repository: self._branch_service.merge(repository, source_ref),
        )

    def _submit_operation_action(
        self, action: str, operation: Callable[..., object]
    ) -> bool:
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        if self._rebase_busy or self._rebase_read_failed or self.recovery_read_failed:
            return False
        state = self.operation_state
        if state and state.rebase and state.rebase.owned_plan and action in ("continue", "skip", "abort"):
            def finished(result, error, read_error):
                if read_error is not None:
                    self._awaiting_rebase_read = True
                    self._rebase_workspace_unreadable = True
                    self._fail_closed_rebase_read()
                else:
                    self._rebase_busy = self._awaiting_rebase_read = False
                if error is not None or read_error is not None:
                    self.operation_action_failed.emit(
                        action, TaskFailure.from_exception(error or read_error))
                elif isinstance(result, GitOperationSnapshot):
                    outcome = (f"rebase-{action}-finished" if result.state is None
                               else "rebase-next-conflict")
                    self.operation_action_succeeded.emit(outcome)
            if not self._submit_reviewed_write("owned-rebase-" + action, operation, finished):
                return False
            self._rebase_busy = True
            self.operation_action_started.emit(action)
            return True
        operation_id = self._operation_id
        task = self._runner.submit(
            partial(operation, repository),
            name=f"operation-{action}",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        if self._operation_kind is GitOperationKind.REBASE and action in ("continue", "skip", "abort"):
            self._rebase_busy = True
            self._changes_request += 1
        self.operation_action_started.emit(action)
        task.succeeded.connect(
            partial(
                self._handle_operation_action_succeeded,
                session,
                operation_id,
                action,
            )
        )
        task.failed.connect(
            partial(self._handle_operation_action_failed, session, action)
        )
        return True

    def load_stashes(self) -> bool:
        """Запускает фоновое чтение списка Stash.

        Список читается отдельно от статуса рабочей директории и загружается
        лениво при открытии вкладки Stash, после операций и по кнопке обновления.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или список уже загружается.
        """
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._changes_service.get_stashes, repository),
            name="stashes",
            key=f"stashes:{session}",
        )
        if task is None:
            return False
        self.stash_loading.emit()
        task.succeeded.connect(partial(self._handle_stashes_loaded, session))
        task.failed.connect(partial(self._handle_stashes_failed, session))
        return True

    def create_stash(self, message: str) -> bool:
        """Сохраняет изменения в новый Stash в фоновой задаче (FR-STASH-01).

        Делит ключ с операциями с индексом и коммитом: создание Stash меняет
        рабочую директорию и индекс и не должно выполняться параллельно.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        context = StashOperationContext(operation="create", message=message)
        return self._submit_stash_operation(
            context,
            partial(self._changes_service.create_stash, repository, message),
        )

    def apply_stash(self, entry: StashEntry) -> bool:
        """Применяет Stash, сохраняя запись (FR-STASH-04)."""
        repository = self._repository
        if repository is None:
            return False
        context = StashOperationContext(operation="apply", entry=entry)
        return self._submit_stash_operation(
            context,
            partial(self._changes_service.apply_stash, repository, entry),
        )

    def pop_stash(self, entry: StashEntry) -> bool:
        """Применяет Stash и удаляет запись только при успехе (FR-STASH-05)."""
        repository = self._repository
        if repository is None:
            return False
        context = StashOperationContext(operation="pop", entry=entry)
        return self._submit_stash_operation(
            context,
            partial(self._changes_service.pop_stash, repository, entry),
        )

    def drop_stash(self, entry: StashEntry) -> bool:
        """Удаляет выбранную запись Stash в фоновой задаче (FR-STASH-06)."""
        repository = self._repository
        if repository is None:
            return False
        context = StashOperationContext(operation="drop", entry=entry)
        return self._submit_stash_operation(
            context,
            partial(self._changes_service.drop_stash, repository, entry),
        )

    def load_stash_content(self, entry: StashEntry) -> bool:
        """Запускает фоновое чтение содержимого Stash (FR-STASH-03).

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или содержимое этой записи уже загружается.
        """
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._changes_service.get_stash_content, repository, entry),
            name="stash-content",
            key=f"stash-content:{session}:{entry.commit_hash}",
        )
        if task is None:
            return False
        self.stash_content_loading.emit(entry)
        task.succeeded.connect(
            partial(self._handle_stash_content_loaded, session, entry)
        )
        task.failed.connect(
            partial(self._handle_stash_content_failed, session, entry)
        )
        return True

    def stage_file(self, changed_file: ChangedFile) -> bool:
        """Добавляет выбранный файл в индекс в фоновой задаче.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция с индексом уже выполняется.
        """
        return self._submit_changes_operation(
            "stage-file",
            self._changes_service.stage_file,
            changed_file,
        )

    def unstage_file(self, changed_file: ChangedFile) -> bool:
        """Убирает выбранный файл из индекса в фоновой задаче."""
        return self._submit_changes_operation(
            "unstage-file",
            self._changes_service.unstage_file,
            changed_file,
        )

    def stage_all(self) -> bool:
        """Добавляет в индекс все изменения в фоновой задаче."""
        return self._submit_changes_operation(
            "stage-all", self._changes_service.stage_all
        )

    def stage_files(self, changed_files: Sequence[ChangedFile]) -> bool:
        """Добавляет в индекс выбранные файлы в одной фоновой задаче.

        Presentation передаёт только файлы, которые можно добавить в индекс, но
        Application повторно проверяет каждый. Как и Stage All, операция
        сериализуется общим ключом с остальными действиями с индексом.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция с индексом уже выполняется.
        """
        return self._submit_changes_operation(
            "stage-files",
            self._changes_service.stage_files,
            tuple(changed_files),
        )

    def unstage_files(self, changed_files: Sequence[ChangedFile]) -> bool:
        """Убирает из индекса выбранные файлы в одной фоновой задаче."""
        return self._submit_changes_operation(
            "unstage-files",
            self._changes_service.unstage_files,
            tuple(changed_files),
        )

    def unstage_all(self) -> bool:
        """Убирает из индекса все файлы в фоновой задаче."""
        return self._submit_changes_operation(
            "unstage-all", self._changes_service.unstage_all
        )

    def prepare_discard(self, changed_files: Sequence[ChangedFile]) -> bool:
        repository = self._repository
        if repository is None or self.is_loading:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._changes_service.prepare_discard, repository, tuple(changed_files)),
            # The read-only preview can finish inside the confirmation callback;
            # the write must be able to acquire its own lock immediately.
            name="prepare-discard", key=f"prepare-discard:{session}",
        )
        if task is None:
            return False
        task.succeeded.connect(partial(self._handle_discard_prepared, session))
        task.failed.connect(partial(self._handle_discard_prepare_failed, session))
        return True

    def _handle_discard_prepared(self, session: int, plan: DiscardPlan) -> None:
        if session == self._session:
            self.discard_prepared.emit(plan)

    def _handle_discard_prepare_failed(self, session: int, failure: TaskFailure) -> None:
        if session == self._session:
            self.load_changes()
            self.discard_prepare_failed.emit(failure)

    def discard_confirmed(self, plan: DiscardPlan) -> bool:
        name = "discard-file" if len(plan.changes) == 1 else "discard-files"
        return self._submit_changes_operation(name, self._changes_service.discard_confirmed, plan)

    def discard_file(self, changed_file: ChangedFile) -> bool:
        """Отменяет незакоммиченные изменения выбранного файла в фоновой задаче.

        Операция необратима; подтверждение запрашивает MainWindow. Делит ключ с
        stage/unstage, коммитом и сменой HEAD, поэтому не выполняется параллельно
        с ними. После успеха или ошибки статус запрашивается заново.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        return self._submit_changes_operation(
            "discard-file", self._changes_service.discard_file, changed_file
        )

    def discard_files(self, changed_files: Sequence[ChangedFile]) -> bool:
        """Отменяет изменения выбранных файлов в одной фоновой задаче.

        Подтверждение и фильтрация конфликтов остаются в Presentation: сюда
        приходят только файлы с ``can_discard``. После успеха или ошибки статус
        перечитывается, поэтому частично выполненная отмена видна пользователю.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        return self._submit_changes_operation(
            "discard-files",
            self._changes_service.discard_files,
            tuple(changed_files),
        )

    def stage_hunk(
        self,
        changed_file: ChangedFile,
        *,
        hunk_index: int,
        source_fingerprint: str,
    ) -> bool:
        """Добавляет выбранный hunk в индекс в фоновой задаче (FR-CHANGES-09).

        Используется общий ключ ``changes-operation:<session>``: правки index не
        выполняются параллельно. Application заново сверяет fingerprint и только
        затем проверяет и применяет patch.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция с индексом уже выполняется.
        """
        return self._submit_partial_hunk_operation(
            "stage-hunk",
            self._changes_service.stage_hunk,
            changed_file,
            hunk_index=hunk_index,
            source_fingerprint=source_fingerprint,
        )

    def unstage_hunk(
        self,
        changed_file: ChangedFile,
        *,
        hunk_index: int,
        source_fingerprint: str,
    ) -> bool:
        """Убирает выбранный staged hunk из индекса в фоновой задаче."""
        return self._submit_partial_hunk_operation(
            "unstage-hunk",
            self._changes_service.unstage_hunk,
            changed_file,
            hunk_index=hunk_index,
            source_fingerprint=source_fingerprint,
        )

    def prepare_amend(self, head_hash: str) -> bool:
        repository = self._repository
        if repository is None or repository.head_commit != head_hash or self.is_loading:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._commit_service.prepare_amend, repository, head_hash),
            name="prepare-amend",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        task.succeeded.connect(partial(self._handle_amend_prepared, session))
        task.failed.connect(partial(self._handle_amend_prepare_failed, session))
        return True

    def commit(self, message: str, *, amend_head: str | None = None) -> bool:
        """Создаёт или изменяет коммит из индекса в фоновой задаче.

        Используется тот же ключ, что у операций с индексом: коммит и stage/unstage
        не должны выполняться одновременно — обе операции меняют индекс, а коммит
        дополнительно создаёт объект и сдвигает HEAD. После успеха контроллер
        переоткрывает репозиторий (снимок ``Repository`` описывает HEAD на момент
        открытия) и заново загружает историю, граф, ветки и refs; статус рабочей
        директории обновляет MainWindow по сигналу ``repository_loaded``.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не открыт
            или другая операция с индексом уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False

        if self.recovery_read_failed:
            return False
        session = self._session
        if amend_head is None:
            work = partial(
                self._guard_write,
                repository,
                partial(self._commit_service.commit, repository, message),
            )
        else:
            work = partial(self._commit_service.amend, repository, amend_head, message)
        task = self._runner.submit(
            work,
            name="amend" if amend_head is not None else "commit",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        self.commit_started.emit()
        amend = amend_head is not None
        task.succeeded.connect(partial(self._handle_commit_succeeded, session, amend))
        task.failed.connect(partial(self._handle_commit_failed, session, amend))
        return True

    def create_branch(self, name: str, *, start_point: str | None = None) -> bool:
        """Создаёт локальную ветку в фоновой задаче.

        ``start_point=None`` — от текущего HEAD, иначе от выбранного коммита.
        Делит ключ с операциями с индексом и коммитом: смена HEAD/рабочей
        директории не должна происходить параллельно с ними. После успеха
        контроллер переоткрывает репозиторий и заново загружает историю, граф,
        ветки/refs и remote; Changes обновляет MainWindow по ``repository_loaded``.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_branch_operation(
            "create",
            name,
            partial(
                self._branch_service.create_branch,
                repository,
                name,
                start_point=start_point,
            ),
        )

    def switch_branch(self, name: str) -> bool:
        """Переключается на существующую локальную ветку в фоновой задаче.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_branch_operation(
            "switch",
            name,
            partial(self._branch_service.switch_branch, repository, name),
        )

    def rename_branch(self, old_name: str, new_name: str) -> bool:
        """Переименовывает локальную ветку в фоновой задаче (FR-BRANCH-12).

        Делит ключ с операциями с индексом и коммитом: смена имени текущей ветки
        меняет HEAD, а параллельный Git не должен видеть промежуточное состояние
        refs. После успеха контроллер переоткрывает репозиторий и заново
        загружает историю, граф, ветки/refs, upstream и Ahead/Behind.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_branch_operation(
            "rename",
            old_name,
            partial(
                self._branch_service.rename_branch,
                repository,
                old_name,
                new_name,
            ),
        )

    def delete_branch(self, branch_name: str) -> bool:
        """Безопасно удаляет локальную ветку в фоновой задаче (FR-BRANCH-13).

        Подтверждение запрашивает Presentation. Делит ключ с остальными
        операциями с refs/index: удаление ветки не должно происходить
        параллельно с коммитом или переключением.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_branch_operation(
            "delete",
            branch_name,
            partial(self._branch_service.delete_branch, repository, branch_name),
        )

    def create_tracking_branch(
        self, remote_branch: str, local_name: str
    ) -> bool:
        """Создаёт локальную tracking branch и переключается на неё (FR-BRANCH-08).

        Сеть не используется: remote-tracking ref должен быть получен
        существующим Fetch. Делит ключ с операциями с индексом и коммитом: смена
        HEAD не должна происходить параллельно с ними. После успеха контроллер
        переоткрывает репозиторий и заново загружает HEAD, историю, граф,
        ветки/refs, upstream и Ahead/Behind.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_branch_operation(
            "track",
            local_name,
            partial(
                self._branch_service.create_tracking_branch,
                repository,
                remote_branch,
                local_name,
            ),
        )

    def set_upstream(self, branch_name: str, upstream: str) -> bool:
        """Назначает upstream выбранной локальной ветке в фоновой задаче.

        Операция не зависит от HEAD: ветка может быть не текущей, а HEAD —
        detached. Делит ключ с операциями с индексом и коммитом: параллельный Git
        не должен видеть промежуточное состояние конфигурации. После успеха
        контроллер перечитывает историю, граф, ветки/refs и Ahead/Behind.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_branch_operation(
            "set-upstream",
            branch_name,
            partial(
                self._branch_service.set_upstream,
                repository,
                branch_name,
                upstream,
            ),
        )

    def unset_upstream(self, branch_name: str) -> bool:
        """Снимает upstream с выбранной локальной ветки в фоновой задаче.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_branch_operation(
            "unset-upstream",
            branch_name,
            partial(self._branch_service.unset_upstream, repository, branch_name),
        )

    def create_lightweight_tag(
        self, name: str, commit_hash: str
    ) -> bool:
        """Создаёт lightweight-тег на выбранном коммите (FR-TAG-02).

        Делит ключ с остальными операциями с refs/index: тег не должен создаваться
        параллельно с коммитом, переключением ветки или сетевой операцией. После
        успеха контроллер перечитывает историю, граф, ветки/refs, теги и remote —
        новый тег сразу виден в панели и на графе.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_tag_operation(
            "create-lightweight",
            name,
            partial(
                self._tag_service.create_lightweight_tag,
                repository,
                name,
                commit_hash,
            ),
        )

    def create_annotated_tag(
        self, name: str, commit_hash: str, message: str
    ) -> bool:
        """Создаёт annotated-тег с сообщением через stdin (FR-TAG-03).

        Сообщение передаётся в фоновую задачу как есть и сохраняется Git
        дословно; проверка непустого сообщения и имени выполняется Application.
        После успеха состояние перечитывается, как и для lightweight-тега.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_tag_operation(
            "create-annotated",
            name,
            partial(
                self._tag_service.create_annotated_tag,
                repository,
                name,
                commit_hash,
                message,
            ),
        )

    def delete_tag(self, tag_name: str) -> bool:
        """Удаляет выбранный локальный тег в фоновой задаче (FR-TAG-04).

        Подтверждение запрашивает Presentation. Делит ключ с остальными
        операциями с refs: удаление тега не выполняется параллельно с коммитом,
        ветками или сетью. После успеха/отказа состояние перечитывается, чтобы
        список тегов и граф показывали фактическое содержимое refs.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_tag_operation(
            "delete-local",
            tag_name,
            partial(self._tag_service.delete_tag, repository, tag_name),
        )

    def inspect_auto_fetch(self, remote, *, on_checked, on_failed) -> bool:
        repository, location, scope = self._repository, self._location, self.task_scope
        if repository is None or location is None or scope is None or self.write_in_progress:
            return False
        key = self._write_key(repository)
        session = self._session
        task = scope.submit(
            partial(self._remote_service.inspect_auto_fetch, repository, location, remote),
            name="inspect-auto-fetch",
            key=ResourceKey(resources=key.resources, writing=False,
                            validate=partial(self._repository_service.verify_directories, location)),
        )
        if task is None:
            return False
        task.succeeded.connect(lambda evidence: on_checked(evidence) if session == self._session else on_failed())
        task.failed.connect(lambda _failure: on_failed())
        return True

    def request_auto_fetch(self, consent, *, allow_transport, on_result, on_finished) -> bool:
        repository, location, scope = self._repository, self._location, self.task_scope
        if (repository is None or location is None or scope is None or self._workspace is None
                or self.write_in_progress or scope.active_tasks() or self._operation_state is not None
                or self._rebase_read_failed or self.recovery_read_failed):
            return False
        if not consent.matches(location) or consent.paused is not None:
            return False
        key = self._write_key(repository)
        session = self._session
        def completed(result):
            if session == self._session:
                on_result(result)
        def failed(failure):
            outcome = (AutoFetchOutcome.RECONFIRM
                       if isinstance(failure.exception, RepositoryLocationChangedError)
                       else AutoFetchOutcome.ERROR)
            completed(AutoFetchResult(outcome=outcome))
        task = scope.submit(
            partial(self._remote_service.auto_fetch, repository, consent, allow_transport=allow_transport),
            name="auto-fetch", journal_source=GitCommandSource.BACKGROUND,
            key=ResourceKey(resources=(*key.resources, "automatic-fetch"),
                            validate=key.validate),
        )
        if task is None:
            return False
        task.succeeded.connect(completed)
        task.failed.connect(failed)
        task.finished.connect(on_finished)
        return True

    def fetch(self, remote_name: str, *, tags: bool = False) -> bool:
        """Запускает Fetch выбранного remote в фоновой задаче.

        ``tags=True`` — явная опция существующего Fetch: к команде добавляется
        ``--tags`` (FR-TAG-06). Обычный Fetch по умолчанию не меняется и
        выполняется без ``--tags``. Оба действия используют одну фоновую задачу,
        сервис и обработку ошибок; второго механизма Fetch нет.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая сетевая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_remote_operation(
            RemoteOperationContext(
                operation="fetch-tags" if tags else "fetch",
                remote=remote_name,
                branch=repository.current_branch,
            ),
            partial(self._remote_service.fetch, repository, remote_name, tags=tags),
        )

    def pull(self) -> bool:
        """Запускает Pull текущей ветки только с ``--ff-only`` в фоновой задаче.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая сетевая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_remote_operation(
            RemoteOperationContext(
                operation="pull", branch=repository.current_branch
            ),
            partial(self._remote_service.pull, repository),
        )

    def push(self) -> bool:
        """Запускает Push текущей ветки в настроенный upstream в фоновой задаче.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая сетевая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_remote_operation(
            RemoteOperationContext(
                operation="push", branch=repository.current_branch
            ),
            partial(self._remote_service.push, repository),
        )

    def push_initial(self, remote_name: str) -> bool:
        """Запускает первый Push с ``-u`` и явным remote в фоновой задаче.

        Вызывается только после явного подтверждения пользователя: когда upstream
        отсутствует, приложение не выбирает remote молча.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая сетевая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_remote_operation(
            RemoteOperationContext(
                operation="push",
                remote=remote_name,
                branch=repository.current_branch,
            ),
            partial(self._remote_service.push_initial, repository, remote_name),
        )

    def delete_remote_branch(self, remote_name: str, branch_name: str) -> bool:
        """Удаляет ветку на remote в фоновой задаче (FR-BRANCH-14).

        Сетевая операция идёт через существующий ``RemoteService`` с его
        таймаутом 120 с и общим ключом ``TaskRunner``. Подтверждение с точным
        remote/branch запрашивает Presentation до вызова метода. После успеха
        контроллер перечитывает историю, граф, ветки/refs и remote; при отказе
        сервера локальные refs не меняются, но состояние всё равно перечитывается.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_remote_operation(
            RemoteOperationContext(
                operation="delete-branch",
                remote=remote_name,
                branch=branch_name,
            ),
            partial(
                self._remote_service.delete_remote_branch,
                repository,
                remote_name,
                branch_name,
            ),
        )

    def push_tag(self, remote_name: str, tag_name: str) -> bool:
        """Отправляет один выбранный тег на remote в фоновой задаче (FR-TAG-05).

        Сетевая операция идёт через существующий ``RemoteService`` с его
        таймаутом 120 с и общим ключом Remote-операций в ``TaskRunner``. Другие
        теги не отправляются, ``--tags``/``--force`` не используются. После
        успеха/отказа состояние перечитывается.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_remote_operation(
            RemoteOperationContext(
                operation="push-tag", remote=remote_name, tag=tag_name
            ),
            partial(
                self._remote_service.push_tag,
                repository,
                remote_name,
                tag_name,
            ),
        )

    def delete_remote_tag(self, remote_name: str, tag_name: str) -> bool:
        """Удаляет один тег на remote в фоновой задаче (FR-TAG-07).

        Подтверждение с точным именем remote и тега запрашивает Presentation до
        вызова метода. Локальный тег остаётся; при отказе сервера/сети локальные
        refs не меняются, но состояние перечитывается. Сетевая операция —
        существующий ``RemoteService`` с таймаутом 120 с.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_remote_operation(
            RemoteOperationContext(
                operation="delete-tag", remote=remote_name, tag=tag_name
            ),
            partial(
                self._remote_service.delete_remote_tag,
                repository,
                remote_name,
                tag_name,
            ),
        )

    def add_remote(self, name: str, url: str) -> bool:
        """Добавляет remote в фоновой задаче.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция Git уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        context = RemoteConfigurationContext(
            operation="add", remote_name=name
        )
        return self._submit_remote_configuration(
            context,
            partial(self._remote_service.add_remote, repository, name, url),
        )

    def edit_remote(self, name: str, *, new_name: str, url: str) -> bool:
        """Меняет имя и/или URL remote в фоновой задаче.

        Обе правки выполняются одной задачей и последовательно: переименование
        штатно обновляет настройки веток, после чего меняется URL.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция Git уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        context = RemoteConfigurationContext(
            operation="edit", remote_name=name, new_name=new_name
        )
        return self._submit_remote_configuration(
            context,
            partial(
                self._remote_service.edit_remote,
                repository,
                name,
                new_name=new_name,
                url=url,
            ),
        )

    def remove_remote(self, name: str) -> bool:
        """Удаляет remote в фоновой задаче (после подтверждения в Presentation).

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция Git уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        context = RemoteConfigurationContext(
            operation="remove", remote_name=name
        )
        return self._submit_remote_configuration(
            context,
            partial(self._remote_service.remove_remote, repository, name),
        )

    # --- Git Identity ---

    def load_identity(self) -> bool:
        """Запускает чтение Local/Global/Effective Git Identity в фоне.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или чтение уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._identity_service.read, repository),
            name="identity-load",
            key=f"identity-load:{session}",
        )
        if task is None:
            return False
        self.identity_loading.emit()
        task.succeeded.connect(partial(self._handle_identity_loaded, session))
        task.failed.connect(
            partial(self._handle_identity_load_failed, session)
        )
        return True

    def update_local_identity(self, name: str, email: str) -> bool:
        """Запускает сохранение Local Git Identity в фоне.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция Git уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_identity_update(
            IdentityScope.LOCAL,
            partial(
                self._identity_service.update_local,
                repository,
                name=name,
                email=email,
            ),
        )

    def update_global_identity(self, name: str, email: str) -> bool:
        """Запускает сохранение Global Git Identity в фоне.

        Подтверждение влияния на другие репозитории запрашивает Presentation до
        вызова этого метода.

        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или другая операция Git уже выполняется.
        """
        repository = self._repository
        if repository is None:
            return False
        return self._submit_identity_update(
            IdentityScope.GLOBAL,
            partial(
                self._identity_service.update_global,
                repository,
                name=name,
                email=email,
            ),
        )

    def _submit_identity_update(
        self,
        scope: IdentityScope,
        work: Callable[[], object],
    ) -> bool:
        """Запускает запись Git Identity, не параллеля её с другими операциями Git.

        Запись меняет конфигурацию репозитория (Local) или пользователя (Global),
        поэтому используется общий ключ с операциями с индексом, коммитом,
        ветками и remote: параллельный Git не должен видеть промежуточное
        состояние конфигурации. При активной Git-операции запись блокируется.
        """
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._guard_write, repository, work),
            name=f"identity-update-{scope.value}",
            key=self._write_key(repository, global_config=scope is IdentityScope.GLOBAL),
        )
        if task is None:
            return False
        self.identity_update_started.emit(scope)
        task.succeeded.connect(
            partial(self._handle_identity_update_succeeded, session)
        )
        task.failed.connect(
            partial(self._handle_identity_update_failed, session, scope)
        )
        return True

    def _handle_identity_loaded(
        self, session: int, identity: GitIdentity
    ) -> None:
        if session != self._session:
            return
        self.identity_loaded.emit(identity)

    def _handle_identity_load_failed(
        self, session: int, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        self.identity_load_failed.emit(failure)

    def _handle_identity_update_succeeded(
        self, session: int, result: IdentityUpdateResult
    ) -> None:
        if session != self._session:
            return
        self.load_changes()
        self.identity_update_succeeded.emit(result)

    def _handle_identity_update_failed(
        self,
        session: int,
        scope: IdentityScope,
        failure: TaskFailure,
    ) -> None:
        if session != self._session:
            return
        self.load_changes()
        self.identity_update_failed.emit(scope, failure)

    def _submit_remote_configuration(
        self,
        context: RemoteConfigurationContext,
        work: Callable[[], object],
    ) -> bool:
        """Запускает настройку remote, не параллеля её с другими операциями Git.

        Ключ общий с индексом, коммитом, ветками и сетью: переименование remote
        меняет настройки веток и remote-tracking refs, поэтому параллельный Git
        не должен видеть промежуточное состояние конфигурации. При активной
        Git-операции запись блокируется.
        """
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._guard_write, repository, work),
            name=f"remote-config-{context.operation}",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        self.remote_configuration_started.emit(context)
        task.succeeded.connect(
            partial(self._handle_remote_configuration_succeeded, session)
        )
        task.failed.connect(
            partial(
                self._handle_remote_configuration_failed, session, context
            )
        )
        return True

    def _submit_remote_operation(
        self,
        context: RemoteOperationContext,
        work: Callable[[], object],
    ) -> bool:
        """Запускает одну сетевую операцию; повторные запуски блокируются ключом.

        Ключ общий с операциями с индексом, коммитом и ветками: Fetch мог бы
        обновить refs, а Pull — HEAD и рабочую директорию параллельно с ними.
        Пока сетевая операция выполняется, конфликтующие действия не запускаются.
        При активной Git-операции запись блокируется.
        """
        repository = self._repository
        if repository is None:
            return False
        if self._pending_remote is not None:
            return False
        if self._start_remote_operation(repository, context, work):
            return True
        scope, baseline, location = self.task_scope, self._workspace, self._location
        # A destructive remote delete needs a fresh explicit confirmation if
        # it cannot run immediately; a real competing write is never queued.
        if (scope is None or baseline is None or location is None
                or baseline.remote_request_fingerprint is None
                or context.operation in {"delete-branch", "delete-tag"}
                or not self.remote_request_guard(context)):
            return False
        blockers = scope.blocking_tasks(self._write_key(repository))
        if not blockers or any(task.writing or task.name != "local-refresh" for task in blockers):
            return False
        permit = RemoteRequestPermit()
        request = PendingRemoteRequest(context, repository, baseline.remote_request_fingerprint,
                                       self._session, location,
                                       monotonic() + REMOTE_READ_WAIT_MS / 1000, permit, work)
        self._pending_remote = request
        self._remote_permit = permit
        for blocker in blockers:
            blocker.finished.connect(partial(self._resume_remote_request, request))
            blocker.failed.connect(lambda _failure, r=request: self._cancel_if_pending(
                r, tr('Локальное обновление завершилось ошибкой. Повторите действие.')))
        self._remote_wait_timer.start(REMOTE_READ_WAIT_MS)
        self.remote_operation_waiting.emit(context)
        return True

    @property
    def remote_request_waiting(self) -> bool:
        return self._pending_remote is not None

    def remote_busy_message(self) -> str:
        scope, repository = self.task_scope, self._repository
        if scope is not None and repository is not None:
            blockers = scope.blocking_tasks(self._write_key(repository))
            if blockers and all(not t.writing and t.name == "local-refresh" for t in blockers):
                return tr('Идёт локальное обновление. Дождитесь его окончания и повторите действие.')
            if blockers and not any(
                t.name == "auto-fetch" or (t.name.startswith("remote-") and not t.name.startswith("remote-config-"))
                for t in blockers):
                return tr('Другая операция Git уже выполняется. Дождитесь её окончания.')
        return tr('Другая сетевая операция уже выполняется…')

    def cancel_pending_remote(self, reason: str) -> None:
        if self._remote_permit is not None:
            self._remote_permit.clear()
            self._remote_permit = None
        if self._pending_remote is None:
            return
        self._pending_remote = None
        self._remote_wait_timer.stop()
        self.remote_operation_cancelled.emit(reason)

    def _cancel_if_pending(self, request: PendingRemoteRequest, reason: str) -> None:
        if self._pending_remote is request:
            self.cancel_pending_remote(reason)

    def _expire_remote_request(self) -> None:
        self.cancel_pending_remote(tr('Не удалось дождаться локального обновления за 12 секунд. Повторите действие.'))

    def _resume_remote_request(self, request: PendingRemoteRequest) -> None:
        if self._pending_remote is not request:
            return
        scope, baseline = self.task_scope, self._workspace
        if (scope is None or baseline is None or self._session != request.session
                or self._location != request.location or monotonic() >= request.deadline
                or not self.remote_request_guard(request.context)
                or baseline.repository != request.repository
                or baseline.remote_request_fingerprint != request.fingerprint
                or self._operation_state is not None):
            self.cancel_pending_remote(tr(_REMOTE_STALE_TEXT))
            return
        # If something else acquired the guard, never keep waiting or silently
        # send after another operation. Current readers were selected at click.
        if scope.blocking_tasks(self._write_key(request.repository)):
            self.cancel_pending_remote(tr('Другая операция Git заняла репозиторий. Повторите действие.'))
            return

        def verify_before_transport(preflight_branch: str | None):
            # For first Push the service captures the branch before forming an
            # explicit refspec. Even a transient switch followed by restoration
            # of HEAD must never send a different captured branch.
            if preflight_branch is not None and preflight_branch != request.repository.current_branch:
                raise RemoteRequestCancelled(tr(_REMOTE_STALE_TEXT))
            if not request.permit.is_set() or monotonic() >= request.deadline:
                raise RemoteRequestCancelled(tr('Запрос отменён либо истекло время ожидания. Повторите действие.'))
            # Repeat physical identity and operation guards after the service's
            # local preflight, immediately before the network command.
            self._repository_service.verify_location(request.location)
            self._operation_service.ensure_writes_allowed(request.repository)
            if not self._remote_service.request_matches(request.repository, request.fingerprint):
                raise RemoteRequestCancelled(tr(_REMOTE_STALE_TEXT))
            if not request.permit.claim(request.deadline):
                raise RemoteRequestCancelled(tr('Запрос отменён либо истекло время ожидания. Повторите действие.'))

        def guarded():
            return request.work(before_transport=verify_before_transport)

        self._pending_remote = None
        self._remote_wait_timer.stop()
        if not self._start_remote_operation(request.repository, request.context, guarded,
                                            permit=request.permit):
            request.permit.clear()
            self._remote_permit = None
            self.remote_operation_cancelled.emit(tr('Другая операция Git заняла репозиторий. Повторите действие.'))

    def _start_remote_operation(self, repository: Repository, context: RemoteOperationContext,
                                work: Callable[[], object], *, permit: RemoteRequestPermit | None = None) -> bool:
        session = self._session
        task = self._runner.submit(
            partial(self._guard_write, repository, work),
            name=f"remote-{context.operation}",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        if permit is not None:
            def retire_permit():
                if self._remote_permit is permit:
                    self._remote_permit = None
                permit.clear()
            task.finished.connect(retire_permit)
        self.remote_operation_started.emit(context)
        task.succeeded.connect(
            partial(self._handle_remote_operation_succeeded, session)
        )
        task.failed.connect(
            partial(self._handle_remote_operation_failed, session, context)
        )
        return True

    def _submit_tag_operation(
        self,
        operation: str,
        name: str,
        work: Callable[[], object],
    ) -> bool:
        """Запускает локальную операцию с тегом, не параллеля её с другими."""
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._guard_write, repository, work),
            name=f"tag-{operation}",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        self.tag_operation_started.emit(operation, name)
        task.succeeded.connect(
            partial(
                self._handle_tag_operation_succeeded,
                session,
                operation,
                name,
            )
        )
        task.failed.connect(
            partial(
                self._handle_tag_operation_failed,
                session,
                operation,
                name,
            )
        )
        return True

    def _submit_branch_operation(
        self,
        operation: str,
        name: str,
        work: Callable[[], object],
    ) -> bool:
        """Запускает операцию с ветками; не параллелит её с индексом и коммитом."""
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._guard_write, repository, work),
            name=f"branch-{operation}",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        self.branch_operation_started.emit(operation, name)
        task.succeeded.connect(
            partial(
                self._handle_branch_operation_succeeded,
                session,
                operation,
                name,
            )
        )
        task.failed.connect(
            partial(
                self._handle_branch_operation_failed,
                session,
                operation,
                name,
            )
        )
        return True

    def _submit_stash_operation(
        self,
        context: StashOperationContext,
        work: Callable[[], object],
    ) -> bool:
        """Запускает операцию Stash; список и статус обновляются при любом исходе.

        Используется общий ключ ``changes-operation:<session>``: Stash меняет
        рабочую директорию, индекс или ``refs/stash`` и не должен конкурировать с
        stage/unstage, коммитом, ветками и тегами. При активной Git-операции
        запись блокируется.
        """
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._guard_write, repository, work),
            name=f"stash-{context.operation}",
            key=self._write_key(repository),
        )
        if task is None:
            return False
        self.stash_operation_started.emit(context)
        task.succeeded.connect(
            partial(
                self._handle_stash_operation_succeeded,
                session,
                context,
            )
        )
        task.failed.connect(
            partial(
                self._handle_stash_operation_failed,
                session,
                context,
            )
        )
        return True

    def _guard_write(
        self, repository: Repository, work: Callable[[], object]
    ) -> object:
        """Повторно проверяет отсутствие операции перед записью в worker-е.

        UI-состояние — дополнительная защита: непосредственно перед Git markers
        перечитываются, и любая незавершённая операция (включая внешнюю
        Rebase/Bisect/``sequencer``) отклоняет действие
        ``OperationWriteBlockedError``.
        """
        if self._rebase_read_failed or self._rebase_busy or self.recovery_read_failed:
            raise OperationWriteBlockedError(GitOperationState(kind=GitOperationKind.UNKNOWN, reason=REASON_AMBIGUOUS_MARKERS))
        self._operation_service.ensure_writes_allowed(repository)
        return work()

    def _submit_changes_operation(
        self, name: str, operation: Callable[..., object], *args
    ) -> bool:
        """Запускает операцию с индексом; статус обновляется при любом исходе.

        Операции stage/unstage не параллелятся: две одновременные правки индекса
        дали бы непредсказуемое состояние. После успеха или ошибки статус
        запрашивается заново — панель показывает фактическое состояние.
        """
        repository = self._repository
        if repository is None:
            return False

        session = self._session
        key = self._write_key(repository)
        task = self._runner.submit(
            partial(self._guard_write, repository, partial(operation, repository, *args)),
            name=name,
            key=key,
        )
        if task is None:
            return False
        self.changes_operation_started.emit()
        task.succeeded.connect(
            partial(self._handle_changes_operation_succeeded, session)
        )
        task.failed.connect(
            partial(self._handle_changes_operation_failed, session)
        )
        return True

    def _submit_partial_hunk_operation(
        self,
        name: str,
        operation: Callable[..., object],
        changed_file: ChangedFile,
        *,
        hunk_index: int,
        source_fingerprint: str,
    ) -> bool:
        """Запускает Partial Stage/Unstage; успех несёт свежие status и оба diff.

        После ``git apply`` проверяются маркеры. Если операции нет, используется
        уже полученный status из Partial Stage/Unstage. При ошибке действует
        общий путь с перечитыванием статуса.
        """
        repository = self._repository
        if repository is None:
            return False

        session = self._session

        if self.recovery_read_failed:
            return False

        def apply_hunk() -> tuple[object, GitOperationSnapshot]:
            self._operation_service.ensure_writes_allowed(repository)
            result = operation(
                repository,
                changed_file,
                hunk_index=hunk_index,
                source_fingerprint=source_fingerprint,
            )
            known_changes = result.changes if isinstance(result, PartialStageResult) else None
            if self.task_scope is not None:
                snapshot = self._operation_service.get_snapshot(
                    repository, known_changes=known_changes, include_manual_evidence=True)
            else:
                snapshot = self._operation_service.get_snapshot(
                    repository, known_changes=known_changes)
            return result, snapshot

        task = self._runner.submit(
            apply_hunk,
            name=name,
            key=self._write_key(repository),
        )
        if task is None:
            return False
        self.changes_operation_started.emit()
        task.succeeded.connect(
            partial(self._handle_partial_hunk_succeeded, session)
        )
        task.failed.connect(
            partial(self._handle_changes_operation_failed, session)
        )
        return True

    def load_worktree_diff(
        self, changed_file: ChangedFile, *, staged: bool
    ) -> bool:
        """Запускает фоновую загрузку diff файла рабочей директории или индекса.

        Для обычных изменений используется partial-вариант Application-сервиса:
        текст и структура hunks приходят из одного вывода Git, поэтому панель diff
        может дополнительно показать выбор hunk, не отменяя read-only режим
        ``DiffView``. Для переименования/копирования остаётся прежний путь с двумя
        путями: частичный режим там недоступен, а diff должен по-прежнему
        показывать rename.

        :param staged: ``True`` — diff индекса (``git diff --cached``), ``False`` —
            diff рабочей директории (``git diff``).
        :return: ``True``, если задача поставлена; ``False`` — репозиторий не
            открыт или diff этого файла в этой секции уже загружается.
        """
        repository = self._repository
        if repository is None:
            return False

        session = self._session
        # Переименование/копирование требуют обоих путей для прежнего вида diff;
        # частичный режим для них всё равно отключён. Остальные состояния
        # используют partial-вариант: текст и hunks приходят из одного вывода.
        load_diff = (
            self._changes_service.get_file_diff
            if changed_file.old_path is not None
            else self._changes_service.get_partial_file_diff
        )
        task = self._runner.submit(
            partial(
                load_diff,
                repository,
                changed_file,
                staged=staged,
            ),
            name="worktree-diff",
            key=f"worktree-diff:{session}:{staged}:{changed_file.path}",
        )
        if task is None:
            return False
        self.worktree_diff_loading.emit(changed_file.path, staged)
        task.succeeded.connect(
            partial(
                self._handle_worktree_diff_loaded,
                session,
                changed_file.path,
                staged,
            )
        )
        task.failed.connect(
            partial(
                self._handle_worktree_diff_failed,
                session,
                changed_file.path,
                staged,
            )
        )
        return True

    def _load_workspace(self) -> bool:
        repository = self._repository
        if repository is None:
            return False
        session = self._session
        task = self._runner.submit(
            partial(self._load_data, repository, local_only=True) if self.clone_summary is not None else
            partial(self._load_data, repository),
            name="load-workspace",
            key=self._load_key(),
        )
        if task is None:
            return False
        if self._branch_comparison_ticket is not None or self._branch_comparison_result is not None:
            self.cancel_comparison()
        self.cancel_search()
        self.history_loading.emit()
        task.succeeded.connect(partial(self._handle_workspace_loaded, session))
        task.failed.connect(partial(self._handle_load_failed, session))
        return True

    def _load_data(
        self, repository: Repository, *, history_limit: int | None = None, local_only: bool = False
    ) -> WorkspaceData:
        """Worker-функция: выполняется вне GUI-потока, без обращения к виджетам."""
        evidence = self._remote_service.request_fingerprint(repository) if self.task_scope is not None else None
        page = self._history_service.get_history(
            repository, limit=history_limit or self._history_limit,
            **({'local_only': True} if local_only else {})
        )
        branches = self._branch_service.get_branches(repository)
        tags = self._tag_service.get_tags(repository)
        remotes = self._repository_service.get_remotes(repository)
        layout = self._graph_service.build_layout(page.commits, has_more=page.has_more)
        ref_labels = build_ref_labels(repository, branches, tags)
        return WorkspaceData(
            repository=repository,
            commits=page.commits,
            branches=branches,
            tags=tags,
            remotes=remotes,
            ref_labels=ref_labels,
            layout=layout,
            has_more_history=page.has_more,
            tracking_statuses=self._branch_service.get_tracking_statuses(
                repository, branches
            ),
            remote_request_fingerprint=(evidence if evidence is not None and
                                        self._remote_service.request_matches(repository, evidence)
                                        else None),
        )

    def _load_older_history(
        self, repository: Repository, workspace: WorkspaceData, *, local_only: bool = False
    ) -> WorkspaceData:
        """Worker-функция: дочитывает более старую историю и продолжает граф.

        Репозиторий могли изменить снаружи между загрузками (новый коммит или
        переписанная ветка смещают окно ``skip``): коммиты, которые уже есть в
        графе, отбрасываются, чтобы раскладка не получила повторяющийся hash.
        """
        page = self._history_service.get_history(
            repository,
            limit=self._history_limit,
            skip=len(workspace.commits),
            **({"local_only": True} if local_only else {}),
        )
        known = {commit.hash for commit in workspace.commits}
        commits = (
            *workspace.commits,
            *(commit for commit in page.commits if commit.hash not in known),
        )
        return WorkspaceData(
            repository=workspace.repository,
            commits=commits,
            branches=workspace.branches,
            tags=workspace.tags,
            remotes=workspace.remotes,
            ref_labels=workspace.ref_labels,
            layout=self._graph_service.build_layout(commits, has_more=page.has_more),
            has_more_history=page.has_more,
            tracking_statuses=workspace.tracking_statuses,
            remote_request_fingerprint=workspace.remote_request_fingerprint,
        )

    def _search_commits(
        self, repository: Repository, query: str, skip: int
    ) -> HistoryPage:
        """Worker-функция поиска: без обращения к Qt-виджетам (FR-HIST-09)."""
        return self._history_service.search_commits(
            repository, query=query, skip=skip
        )

    def _handle_search_loaded(
        self,
        session: int,
        search_id: int,
        query: str,
        skip: int,
        append: bool,
        page: HistoryPage,
    ) -> None:
        # Новый поиск или другой репозиторий: результат устарел и не применяется.
        if session != self._session or search_id != self._search_id:
            return
        self.search_loaded.emit(
            CommitSearchResults(
                query=query.strip(),
                commits=page.commits,
                has_more=page.has_more,
                skip=skip,
                append=append,
            )
        )

    def _handle_search_failed(
        self, session: int, search_id: int, failure: TaskFailure
    ) -> None:
        if session != self._session or search_id != self._search_id:
            return
        self.search_failed.emit(failure)

    def _handle_repository_opened(
        self, session: int, repository: Repository | OpenedRepository
    ) -> None:
        if session != self._session:
            return
        if isinstance(repository, OpenedRepository):
            self._set_location(repository.location)
            self.clone_summary = repository.clone_summary
            repository = repository.repository
        self._repository = repository
        if self.task_scope is not None:
            self.task_scope.set_journal_repository(repository.name)
        self.repository_opened.emit(repository)
        self._submit_initial_workspace()

    def _handle_open_failed(self, session: int, failure: TaskFailure) -> None:
        if session != self._session:
            return
        self._repository = None
        self.open_failed.emit(failure)

    def _handle_repository_initialized(
        self, session: int, repository: Repository | OpenedRepository
    ) -> None:
        if session != self._session:
            return
        if isinstance(repository, OpenedRepository):
            self._set_location(repository.location)
            repository = repository.repository
        self._repository = repository
        if self.task_scope is not None:
            self.task_scope.set_journal_repository(repository.name)
        self.repository_initialized.emit(repository)
        self._submit_initial_workspace()

    def _submit_initial_workspace(self) -> None:
        if not self._load_workspace():
            # Refused submission must take the same visible failure/retry path
            # as a worker failure, not leave the initial launcher pending forever.
            error = RuntimeError(tr('Не удалось запустить загрузку истории. Повторите открытие.'))
            self.load_failed.emit(TaskFailure(message=str(error),technical_details=str(error),traceback_text="",exception=error))

    def _handle_init_failed(self, session: int, failure: TaskFailure) -> None:
        if session != self._session:
            return
        self._repository = None
        self.init_failed.emit(failure)

    def _handle_workspace_loaded(self, session: int, data: WorkspaceData) -> None:
        if session != self._session:
            return
        self._workspace = data
        self._local_refs = None
        self._rebase_workspace_unreadable = False
        self.repository_loaded.emit(data)

    def _handle_load_failed(self, session: int, failure: TaskFailure) -> None:
        if session != self._session:
            return
        if self._awaiting_rebase_read or self._operation_kind is GitOperationKind.REBASE:
            self._rebase_workspace_unreadable = True
        self._fail_closed_rebase_read()
        self.load_failed.emit(failure)

    def _handle_older_history_loaded(
        self, session: int, data: WorkspaceData
    ) -> None:
        if session != self._session:
            return
        self._workspace = data
        self.older_history_loaded.emit(data)

    def _handle_older_history_failed(
        self, session: int, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        # Уже загруженная история остаётся на месте и пригодна к работе:
        # показываем ошибку и даём повторить догрузку.
        self.older_history_failed.emit(failure)

    def _load_file_history(
        self,
        repository: Repository,
        start_commit_hash: str,
        path: str,
        skip: int,
    ) -> FileHistoryPage:
        """Worker-функция истории файла; без обращения к Qt-виджетам."""
        return self._history_service.get_file_history(
            repository,
            start_commit_hash=start_commit_hash,
            path=path,
            skip=skip,
        )

    def _load_file_history_diff(
        self, repository: Repository, commit: Commit, file_change: FileChange
    ) -> Diff:
        """Worker-функция исторического diff; коммит записи, не графа."""
        return self._diff_service.get_file_diff(repository, commit, file_change)

    def _load_commit_files(
        self, repository: Repository, commit: Commit, *, local_only: bool = False
    ) -> tuple[FileChange, ...]:
        """Worker-функция списка файлов; без обращения к Qt-виджетам."""
        return self._diff_service.get_commit_files(repository, commit, **({"local_only": True} if local_only else {}))

    def _load_file_diff(
        self, repository: Repository, commit: Commit, file_change: FileChange
    ) -> Diff:
        """Worker-функция diff одного файла; без обращения к Qt-виджетам."""
        return self._diff_service.get_file_diff(repository, commit, file_change)

    def _compare_commits(
        self, repository: Repository, base: Commit, target: Commit
    ) -> CommitComparison:
        """Worker-функция сравнения A/B; без обращения к Qt-виджетам."""
        return self._diff_service.compare_commits(repository, base, target)

    def _comparison_file_diff(
        self,
        repository: Repository,
        base: Commit | BranchTip,
        target: Commit | BranchTip,
        file_change: FileChange,
    ) -> Diff:
        """Worker-функция diff файла сравнения; без обращения к Qt-виджетам."""
        return self._diff_service.get_comparison_diff(
            repository, base, target, file_change
        )

    def _handle_commit_files_loaded(
        self, session: int, commit_hash: str, files: tuple[FileChange, ...]
    ) -> None:
        if session != self._session:
            return
        if self._snapshot_candidate_commit == commit_hash:
            self._snapshot_candidate_changes = files
        self.commit_files_loaded.emit(commit_hash, files)

    def _handle_commit_files_failed(
        self, session: int, commit_hash: str, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        self.commit_files_failed.emit(commit_hash, failure)

    def _handle_file_history_loaded(
        self,
        session: int,
        request_id: int,
        start_commit_hash: str,
        path: str,
        skip: int,
        page: FileHistoryPage,
    ) -> None:
        if session != self._session or request_id != self._file_history_id:
            return
        self.file_history_loaded.emit(start_commit_hash, path, skip, page)

    def _handle_file_history_failed(
        self,
        session: int,
        request_id: int,
        start_commit_hash: str,
        path: str,
        skip: int,
        failure: TaskFailure,
    ) -> None:
        if session != self._session or request_id != self._file_history_id:
            return
        self.file_history_failed.emit(start_commit_hash, path, skip, failure)

    def _handle_comparison_loaded(
        self,
        session: int,
        comparison_id: int,
        base_hash: str,
        target_hash: str,
        comparison: CommitComparison,
    ) -> None:
        if session != self._session or comparison_id != self._comparison_id:
            return
        self.comparison_loaded.emit(base_hash, target_hash, comparison)

    def _handle_comparison_failed(
        self,
        session: int,
        comparison_id: int,
        base_hash: str,
        target_hash: str,
        failure: TaskFailure,
    ) -> None:
        if session != self._session or comparison_id != self._comparison_id:
            return
        self.comparison_failed.emit(base_hash, target_hash, failure)

    def _load_changes_with_revert_availability(
        self, repository: Repository, *, guarded_clone=False
    ) -> tuple[GitOperationSnapshot, BaseException | None]:
        if guarded_clone:
            return self._repository_service.initial_clone_snapshot(repository)
        if self.task_scope is not None:
            snapshot = self._operation_service.get_snapshot(repository, include_manual_evidence=True)
        else:
            snapshot = self._operation_service.get_snapshot(repository)
        if snapshot.state is None and not snapshot.changes:
            try:
                self._commit_service.check_revert_destination(repository)
            except (RevertUnavailableError, GitError) as error:
                return snapshot, error
        return snapshot, None

    def _handle_changes_snapshot_loaded(
        self, session: int, snapshot: GitOperationSnapshot,
        revert_error: BaseException | None = None,
    ) -> None:
        if session != self._session:
            return
        if not isinstance(snapshot, GitOperationSnapshot):
            return
        self._rebase_read_failed = False
        if self._awaiting_rebase_read:
            self._rebase_busy = self._awaiting_rebase_read = False
        self._apply_snapshot(snapshot)
        self.revert_availability_changed.emit(revert_error)

    def _apply_snapshot(self, snapshot: GitOperationSnapshot) -> None:
        """Публикует status и состояние операции одной согласованной парой."""
        kind = snapshot.state.kind if snapshot.state is not None else None
        previous_step = (self._operation_state.rebase, self._operation_state.bisect) if self._operation_state else None
        step = (snapshot.state.rebase, snapshot.state.bisect) if snapshot.state else None
        if kind is not self._operation_kind or step != previous_step:
            # Новое поколение операции: результаты задач прежнего состояния
            # (например, поздний mark-resolved) не должны применяться.
            self._operation_id += 1
            self._operation_kind = kind
        previous = self._displayed_snapshot
        self._displayed_snapshot = snapshot
        self._changes = snapshot.changes
        self._operation_state = snapshot.state
        self.changes_loaded.emit(snapshot.changes)
        if not self.local_refresh_applying or previous is None or previous.state != snapshot.state or previous.changes != snapshot.changes:
            self.operation_state_changed.emit(snapshot.state)

    def _handle_conflict_resolved(
        self,
        session: int,
        operation_id: int,
        path: str,
        result: ConflictResolutionResult,
    ) -> None:
        if session != self._session or operation_id != self._operation_id:
            return
        if not isinstance(result, ConflictResolutionResult):
            return
        self._rebase_busy = False
        self._apply_snapshot(result.snapshot)
        self.conflict_resolution_finished.emit(path, result.resolved)

    def _handle_conflict_resolution_failed(
        self, session: int, path: str, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        if self._rebase_busy:
            self._awaiting_rebase_read = True
        self.conflict_resolution_finished.emit(path, False)
        self.changes_operation_failed.emit(failure)
        # Отказ мог оставить index изменённым: показываем фактическое состояние
        # и заново читаем markers.
        self.load_changes()

    def _handle_operation_action_succeeded(
        self,
        session: int,
        operation_id: int,
        action: str,
        result: object = None,
    ) -> None:
        if session != self._session:
            return
        outcome = action
        if self._rebase_busy:
            self._awaiting_rebase_read = True
            if (action in ("continue", "skip") and isinstance(result, GitOperationSnapshot)
                    and result.state is not None and result.state.kind is GitOperationKind.REBASE):
                outcome = "rebase-next-conflict"
            elif isinstance(result, GitOperationSnapshot) and result.state is None:
                outcome = f"rebase-{action}-finished"
        if isinstance(result, MergeResult):
            if result.already_up_to_date:
                outcome = "merge-up-to-date"
            result = result.snapshot
        # Refresh может увидеть появление или исчезновение marker раньше callback.
        # При смене поколения берём свежий снимок при reload.
        if (
            operation_id == self._operation_id
            and isinstance(result, GitOperationSnapshot)
        ):
            self._apply_snapshot(result)
        self.operation_action_succeeded.emit(outcome)
        # Continue/Abort/Skip могут менять HEAD и рабочую директорию: снимок
        # Repository устарел. Перезагрузка идёт существующим механизмом, а
        # состояние операции и Changes обновятся после неё.
        self._reload_after_head_change(
            f"reload-after-operation-{action}", preserve_history=True
        )

    def _handle_operation_action_failed(
        self,
        session: int,
        action: str,
        failure: TaskFailure,
    ) -> None:
        if session != self._session:
            return
        if self._rebase_busy:
            self._awaiting_rebase_read = True
        # Сначала запускаем обновление: модальный диалог ошибки не задерживает
        # перечитывание HEAD, markers и status после отказа или таймаута.
        self._reload_after_head_change(
            f"reload-after-operation-{action}-failure", preserve_history=True
        )
        self.operation_action_failed.emit(action, failure)

    def _handle_changes_failed(self, session: int, failure: TaskFailure) -> None:
        if session != self._session:
            return
        self._fail_closed_rebase_read()
        self.changes_failed.emit(failure)

    def _fail_closed_rebase_read(self) -> None:
        if self._awaiting_rebase_read or self._operation_kind is GitOperationKind.REBASE:
            self._rebase_busy = self._awaiting_rebase_read = False
            self._rebase_read_failed = True
            self._apply_snapshot(GitOperationSnapshot(
                changes=self._changes, state=GitOperationState(
                    kind=GitOperationKind.UNKNOWN, reason=REASON_AMBIGUOUS_MARKERS)))

    def _handle_changes_operation_succeeded(
        self, session: int, _result: object = None
    ) -> None:
        if session != self._session:
            return
        self.changes_operation_succeeded.emit()
        # Даже если Git ничего не изменил, показываем фактическое состояние:
        # файл могли изменить снаружи между status и операцией.
        self.load_changes()

    def _handle_partial_hunk_succeeded(
        self, session: int, outcome: tuple[object, GitOperationSnapshot]
    ) -> None:
        if session != self._session:
            return
        result, snapshot = outcome
        self._apply_snapshot(snapshot)
        self.changes_operation_succeeded.emit()
        if isinstance(result, PartialStageResult):
            self.partial_stage_succeeded.emit(result)

    def _handle_changes_operation_failed(
        self, session: int, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        self.changes_operation_failed.emit(failure)
        # Частичный отказ Git или устаревший список: обновляем статус, чтобы
        # пользователь видел фактическое состояние перед повтором.
        self.load_changes()

    def _handle_stashes_loaded(
        self, session: int, entries: tuple[StashEntry, ...]
    ) -> None:
        if session != self._session:
            return
        self.stash_loaded.emit(entries)

    def _handle_stashes_failed(self, session: int, failure: TaskFailure) -> None:
        if session != self._session:
            return
        self.stash_load_failed.emit(failure)

    def _handle_stash_operation_succeeded(
        self,
        session: int,
        context: StashOperationContext,
        result: object = None,
    ) -> None:
        if session != self._session:
            return
        self.stash_operation_succeeded.emit(context, result)
        self.load_changes()
        self.load_stashes()

    def _handle_stash_operation_failed(
        self,
        session: int,
        context: StashOperationContext,
        failure: TaskFailure,
    ) -> None:
        if session != self._session:
            return
        self.stash_operation_failed.emit(context, failure)
        # Для конфликта Apply/Pop перечитывание status обязательно: Changes
        # показывает unmerged-файлы существующим механизмом. Список Stash тоже
        # перечитывается — запись при конфликте должна остаться, а selector
        # мог измениться.
        self.load_changes()
        self.load_stashes()

    def _handle_stash_content_loaded(
        self, session: int, entry: StashEntry, diff: Diff
    ) -> None:
        if session != self._session:
            return
        self.stash_content_loaded.emit(entry, diff)

    def _handle_stash_content_failed(
        self, session: int, entry: StashEntry, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        self.stash_content_failed.emit(entry, failure)

    def _handle_amend_prepared(self, session: int, preview: AmendPreview) -> None:
        if session == self._session:
            self.amend_prepared.emit(preview)

    def _handle_amend_prepare_failed(self, session: int, failure: TaskFailure) -> None:
        if session != self._session:
            return
        error = failure.exception
        if isinstance(error, AmendUnavailableError) and error.reason in {
            "no_head", "head_changed"
        }:
            self._reload_after_head_change(
                "reload-after-amend-preview", preserve_history=True
            )
        else:
            self.load_changes()
        self.amend_prepare_failed.emit(failure)

    def _handle_commit_succeeded(
        self, session: int, amend: bool, _result: object = None
    ) -> None:
        if session != self._session:
            return
        self.commit_succeeded.emit()
        # Коммит сдвинул HEAD: снимок Repository устарел (он описывает HEAD на момент
        # открытия). Переоткрываем репозиторий и загружаем всё состояние заново —
        # историю, граф, ветки, refs и remote; Changes обновит MainWindow.
        self._reload_after_head_change(
            "reload-after-amend" if amend else "reload-after-commit",
            preserve_history=amend,
        )

    def _handle_commit_failed(
        self, session: int, amend: bool, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        # Например, post-rewrite hook может превысить таймаут уже после смены HEAD.
        if amend:
            self._reload_after_head_change(
                "reload-after-amend-failure", preserve_history=True
            )
            self.commit_failed.emit(failure)
        else:
            self.commit_failed.emit(failure)
            self.load_changes()

    def _handle_branch_operation_succeeded(
        self, session: int, operation: str, name: str, _result: object = None
    ) -> None:
        if session != self._session:
            return
        self.branch_operation_succeeded.emit(operation, name)
        # Создание или переключение сдвинуло HEAD (и, возможно, рабочую директорию):
        # снимок Repository устарел. Переоткрываем репозиторий и загружаем HEAD,
        # историю, граф, ветки/refs и remote; Changes обновит MainWindow.
        self._reload_after_head_change("reload-after-branch")

    def _handle_branch_operation_failed(
        self, session: int, operation: str, name: str, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        # Git отказывает до изменения refs и не трогает рабочую директорию:
        # состояние не «исправляем», только сообщаем причину. Для безопасного
        # удаления FR-BRANCH-13 требует обновить список веток и после отказа
        # (ветку могли изменить снаружи), поэтому refs перечитываются.
        self.branch_operation_failed.emit(operation, name, failure)
        if operation == "delete":
            self._reload_after_head_change("reload-after-branch-failure")
        else:
            self.load_changes()

    def _handle_tag_operation_succeeded(
        self, session: int, operation: str, name: str, _result: object = None
    ) -> None:
        if session != self._session:
            return
        self.tag_operation_succeeded.emit(operation, name)
        # Создание/удаление тега меняет refs: история, граф, ветки/refs и теги
        # перечитываются, чтобы список и метки соответствовали Git.
        self._reload_after_head_change("reload-after-tag")

    def _handle_tag_operation_failed(
        self, session: int, operation: str, name: str, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        self.tag_operation_failed.emit(operation, name, failure)
        # Отказ до запуска Git (недопустимое имя, занятый или отсутствующий тег)
        # сам refs не меняет, но список тегов мог устареть; после ошибки Git refs
        # могли измениться снаружи. Перечитываем состояние, чтобы панель и граф
        # показывали фактическое содержимое.
        self._reload_after_head_change("reload-after-tag-failure")

    def _handle_remote_operation_succeeded(
        self, session: int, result: RemoteOperationResult
    ) -> None:
        if session != self._session:
            return
        self.remote_operation_succeeded.emit(result)
        # Fetch обновил remote-tracking refs, Pull сдвинул HEAD и рабочую директорию,
        # Push мог настроить upstream: снимок Repository устарел. Перечитываем
        # историю, граф, ветки/refs, текущую ветку и remote.
        self._reload_after_head_change("reload-after-remote")

    def _handle_remote_operation_failed(
        self, session: int, context: RemoteOperationContext, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        self.remote_operation_failed.emit(context, failure)
        # Отказ до запуска Git (неизвестный remote, нет upstream, detached HEAD)
        # состояние не менял — перечитывать нечего. После ошибки самой сетевой
        # команды Git мог успеть обновить remote-tracking refs (фаза fetch в Pull)
        # или настройки upstream, поэтому состояние перечитывается.
        if isinstance(failure.exception, ValueError):
            return
        self._reload_after_head_change("reload-after-remote-failure")

    def _handle_remote_configuration_succeeded(
        self, session: int, result: RemoteConfigurationResult
    ) -> None:
        if session != self._session:
            return
        self.remote_configuration_succeeded.emit(result)
        # Изменился список remote (а при переименовании — настройки веток и
        # remote-tracking refs). Перечитываем историю, ветки/refs, remote и
        # связанные элементы интерфейса.
        self._reload_after_head_change("reload-after-remote-config")

    def _handle_remote_configuration_failed(
        self,
        session: int,
        context: RemoteConfigurationContext,
        failure: TaskFailure,
    ) -> None:
        if session != self._session:
            return
        self.remote_configuration_failed.emit(context, failure)
        # Отказ до Git (пустое имя/URL, неизвестный remote) ничего не менял.
        # Ошибка Git могла случиться после частичной правки (rename выполнен,
        # set-url — нет), поэтому список remote перечитывается.
        if isinstance(failure.exception, ValueError):
            return
        self._reload_after_head_change("reload-after-remote-config-failure")

    def _reload_after_head_change(
        self, task_name: str, *, preserve_history: bool = False, preloaded: WorkspaceData | None = None
    ) -> bool:
        """Переоткрывает репозиторий и загружает данные после смены HEAD."""
        repository = self._repository
        if repository is None:
            return False
        # Новая сессия отбрасывает результаты прежних фоновых задач: они относятся
        # к устаревшему HEAD (например, открытый diff старого коммита).
        self.cancel_comparison()
        self.cancel_search()
        self._session += 1
        if self.task_scope is not None:
            self.task_scope.generation = self._session
        session = self._session
        self._branch_review_ticket = self._recovery_ticket = self._reset_preview = None
        self._branch_review_request += 1
        self._reset_request += 1
        if preloaded is not None:
            self._handle_reloaded_workspace(session, preloaded)
            return True
        self.reset_refresh.emit()
        if self._reflog_open:
            self.request_reflog(self._reflog_view)
        history_limit = self._history_limit
        if preserve_history and self._workspace is not None:
            history_limit = max(history_limit, len(self._workspace.commits))
        task = self._runner.submit(
            partial(self._open_and_load, repository.path, history_limit=history_limit),
            name=task_name,
            key=f"load:{session}",
        )
        if task is None:
            return False
        self.history_loading.emit()
        task.succeeded.connect(partial(self._handle_reloaded_workspace, session))
        task.failed.connect(partial(self._handle_load_failed, session))
        if preserve_history:
            task.finished.connect(partial(self._load_changes_after_reload, session))
        return True

    def _load_changes_after_reload(self, session: int) -> None:
        if session == self._session and not self._rebase_workspace_unreadable:
            self.load_changes()

    def _reconcile_protected_write(self, baseline, refs, location, history_limit):
        # The worker owns the same confirmed-write reservation through this
        # independent local-only graph/status/reflog proof, even after an
        # unsuccessful Git child. No repository-configured transport or helper.
        if baseline is None or location is None or self._local_refresh_service is None:
            raise RuntimeError("Protected reconciliation context unavailable")
        self._repository_service.verify_location(location)
        sample = self._local_refresh_service.collect(
            baseline, refs, None, history_limit, None, True)
        self._repository_service.verify_location(location)
        if sample.reflog is None:
            raise RuntimeError("Protected reconciliation reflog unavailable")
        return sample

    def _open_and_load(self, path: Path, *, history_limit: int) -> WorkspaceData:
        """Worker-функция: переоткрывает репозиторий и собирает данные для окна."""
        expected = self._location
        if expected is not None:
            opened = self._repository_service.open_context(str(path))
            if opened.location != expected:
                raise RepositoryLocationChangedError("Repository location changed", path=path)
            repository = opened.repository
        else:
            repository = self._repository_service.open_repository(str(path))
        return self._load_data(repository, history_limit=history_limit)

    def _handle_reloaded_workspace(
        self, session: int, data: WorkspaceData
    ) -> None:
        if session != self._session:
            return
        self._repository = data.repository
        self._workspace = data
        self._local_refs = None
        self.repository_loaded.emit(data)

    def _handle_worktree_diff_loaded(
        self, session: int, path: str, staged: bool, diff: Diff
    ) -> None:
        if session != self._session:
            return
        self.worktree_diff_loaded.emit(path, staged, diff)

    def _handle_worktree_diff_failed(
        self, session: int, path: str, staged: bool, failure: TaskFailure
    ) -> None:
        if session != self._session:
            return
        self.worktree_diff_failed.emit(path, staged, failure)

    def _find_commit(self, commit_hash: str) -> Commit | None:
        if self._workspace is None:
            return None
        return next(
            (
                commit
                for commit in self._workspace.commits
                if commit.hash == commit_hash
            ),
            None,
        )

    def _write_key(self, repository: Repository, *, global_config: bool = False) -> str | ResourceKey:
        if self.task_scope is not None:
            location = self._location
            if location is None:
                def refuse():
                    raise RepositoryLocationChangedError("Repository identity is unavailable", path=repository.path)
                return ResourceKey(resources=("unknown-repository",), validate=refuse, exclusive=True)
            work = location.worktree
            common = location.common_dir
            return ResourceKey(
                resources=(f"worktree:{work.key}", f"git-common:{common.key}",
                           f"destination:{normcase(str(work.path))}"),
                exclusive=global_config,
                validate=partial(self._repository_service.verify_location, location),
            )
        # Keep the existing TaskRunner key for a write that outlives its session.
        self._write_keys = {
            path: key for path, key in self._write_keys.items()
            if self._runner.is_running(key)
        }
        path = normcase(repository.path)
        return self._write_keys.setdefault(path, f"changes-operation:{self._session}")

    def _load_key(self) -> str:
        return f"load:{self._session}"
