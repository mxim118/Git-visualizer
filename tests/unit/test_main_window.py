"""GUI-тесты основного пользовательского потока: стартовый экран → репозиторий."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QLabel,
    QMessageBox,
)

from git_visualizer import __version__
from git_visualizer.domain.models.discard import DiscardPlan, DiscardState
from git_visualizer.application.errors import (
    INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY,
    SEARCH_QUERY_EMPTY,
    IdentityWriteError,
    InitConfirmationRequiredError,
    InitFailedError,
    InitPermissionDeniedError,
    InvalidSearchQueryError,
    NotAGitRepositoryError,
)
from git_visualizer.application.services.identity_service import (
    IdentityUpdateResult,
)
from git_visualizer.application.services.git_environment_service import GitEnvironment
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.history_service import (
    FileHistoryPage,
    HistoryPage,
)
from git_visualizer.application.services.remote_service import RemoteOperationResult
from git_visualizer.domain.enums import FileChangeType, IdentityField, IdentityScope
from git_visualizer.domain.models import (
    Branch,
    ChangedFile,
    Commit,
    CommitComparison,
    ComparedFile,
    Diff,
    DiffSummary,
    FileChange,
    FileHistoryEntry,
    GitIdentity,
    GitIdentityValue,
    Remote,
    Repository,
    Tag,
)
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitErrorKind,
    GitNotFoundError,
)
from git_visualizer.main import main
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.dialogs.identity_dialog import IdentityDialog
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
from git_visualizer.presentation.error_texts import user_message
from git_visualizer.presentation.settings import AppSettings
from git_visualizer.presentation.widgets.commit_details_panel import _format_refs
from git_visualizer.presentation.widgets.diff_view import (
    DiffLineKind,
    DiffView,
    classify_diff_line,
)
from git_visualizer.presentation.widgets.graph_view import (
    REVEAL_MIN_ZOOM,
    GraphViewState,
)
from git_visualizer.presentation.windows.main_window import (
    MainWindow,
    describe_active_tasks,
)

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_commit(
    label: str,
    *,
    subject: str = "Subject",
    body: str = "",
    parents: tuple[str, ...] = (),
    refs: tuple[str, ...] = (),
    author_name: str = "Test Author",
    author_email: str = "author@example.com",
    committer_name: str = "Test Committer",
    committer_email: str = "committer@example.com",
) -> Commit:
    commit_hash = label.ljust(40, "0")
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=parents,
        author_name=author_name,
        author_email=author_email,
        authored_at=NOW,
        committer_name=committer_name,
        committer_email=committer_email,
        committed_at=NOW,
        subject=subject,
        body=body,
        refs=refs,
    )


def make_repository(
    path: Path,
    *,
    head_commit: str | None,
    name: str = "repo",
    branch: str | None = "main",
) -> Repository:
    return Repository(
        path=path, name=name, current_branch=branch, head_commit=head_commit
    )


class FakeEnvironmentService:
    def __init__(
        self,
        *,
        environment: GitEnvironment | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._environment = environment or GitEnvironment(
            version=(2, 54, 0), raw_version="git version 2.54.0.windows.1"
        )
        self._error = error

    def check(self) -> GitEnvironment:
        if self._error is not None:
            raise self._error
        return self._environment


class BlockingEnvironmentService(FakeEnvironmentService):
    """Проверка Git, которая может «зависнуть» в фоновой задаче.

    Нужна тестам закрытия окна: первая проверка (при создании окна) проходит
    сразу, а последующие ждут ``release`` — так задача остаётся активной,
    пока тест не отпустит её.
    """

    def __init__(self) -> None:
        super().__init__()
        self.block = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def check(self) -> GitEnvironment:
        if self.block:
            self.entered.set()
            if not self.release.wait(timeout=10):
                raise AssertionError("тест не отпустил фоновую задачу")
        return super().check()


class FakeRepositoryService:
    def __init__(
        self,
        repository: Repository,
        *,
        remotes: tuple[Remote, ...] = (),
        error: BaseException | None = None,
        init_error: BaseException | None = None,
        init_confirmation_error: BaseException | None = None,
    ) -> None:
        self.repository = repository
        self.remotes = remotes
        self.error = error
        self.init_error = init_error
        self.init_confirmation_error = init_confirmation_error
        self.init_requests: list[tuple[str, bool]] = []

    def open_repository(self, path: str) -> Repository:
        if self.error is not None:
            raise self.error
        return self.repository

    def init_repository(self, path: str, *, confirmed: bool = False) -> Repository:
        self.init_requests.append((path, confirmed))
        if self.init_confirmation_error is not None and not confirmed:
            raise self.init_confirmation_error
        if self.init_error is not None:
            raise self.init_error
        return self.repository

    def get_remotes(self, repository: Repository) -> tuple[Remote, ...]:
        return self.remotes


class FakeHistoryService:
    """История постранично: тот же срез, что ``git log --skip --max-count``."""

    def __init__(
        self,
        commits: tuple[Commit, ...],
        *,
        error: BaseException | None = None,
        gate: threading.Event | None = None,
        started: threading.Event | None = None,
        search_commits: tuple[Commit, ...] = (),
        search_error: BaseException | None = None,
        search_gate: threading.Event | None = None,
        search_started: threading.Event | None = None,
        file_history: tuple[FileHistoryEntry, ...] = (),
        file_history_error: BaseException | None = None,
        file_history_gate: threading.Event | None = None,
        file_history_started: threading.Event | None = None,
    ) -> None:
        self.commits = commits
        self.error = error
        self._gate = gate
        self._started = started
        self.search_results = search_commits
        self.search_error = search_error
        self._search_gate = search_gate
        self._search_started = search_started
        self.file_history = file_history
        self.file_history_error = file_history_error
        self._file_history_gate = file_history_gate
        self._file_history_started = file_history_started
        self.requests = 0
        self.limits: list[int] = []
        self.skips: list[int] = []
        self.search_requests: list[tuple[str, int, int]] = []
        self.file_history_requests: list[tuple[str, str, int, int]] = []

    def get_history(
        self, repository: Repository, *, limit: int, skip: int = 0
    ) -> HistoryPage:
        self.requests += 1
        self.limits.append(limit)
        self.skips.append(skip)
        if self._started is not None:
            self._started.set()
        if self._gate is not None:
            assert self._gate.wait(5.0)
        if self.error is not None:
            raise self.error
        return HistoryPage(
            commits=self.commits[skip : skip + limit],
            has_more=len(self.commits) > skip + limit,
        )

    def search_commits(
        self,
        repository: Repository,
        *,
        query: str,
        limit: int = 100,
        skip: int = 0,
        timeout: float = 120.0,
    ) -> HistoryPage:
        self.search_requests.append((query, limit, skip))
        if self._search_started is not None:
            self._search_started.set()
        if self._search_gate is not None:
            assert self._search_gate.wait(5.0)
        if self.search_error is not None:
            raise self.search_error
        return HistoryPage(
            commits=self.search_results[skip : skip + limit],
            has_more=len(self.search_results) > skip + limit,
        )

    def get_file_history(
        self,
        repository: Repository,
        *,
        start_commit_hash: str,
        path: str,
        limit: int = 100,
        skip: int = 0,
        timeout: float = 120.0,
    ) -> FileHistoryPage:
        self.file_history_requests.append((start_commit_hash, path, limit, skip))
        if self._file_history_started is not None:
            self._file_history_started.set()
        if self._file_history_gate is not None:
            assert self._file_history_gate.wait(5.0)
        if self.file_history_error is not None:
            raise self.file_history_error
        return FileHistoryPage(
            entries=self.file_history[skip : skip + limit],
            has_more=len(self.file_history) > skip + limit,
        )



class FakeTagService:
    def __init__(self, tags: tuple[Tag, ...] = ()) -> None:
        self.tags = tags
        self.lightweight_created: list[tuple[str, str]] = []
        self.annotated_created: list[tuple[str, str, str]] = []
        self.deleted: list[str] = []
        self.error: BaseException | None = None

    def get_tags(self, repository: Repository) -> tuple[Tag, ...]:
        return self.tags

    def create_lightweight_tag(
        self, repository: Repository, name: str, commit_hash: str
    ) -> None:
        self.lightweight_created.append((name, commit_hash))
        if self.error is not None:
            raise self.error

    def create_annotated_tag(
        self, repository: Repository, name: str, commit_hash: str, message: str
    ) -> None:
        self.annotated_created.append((name, commit_hash, message))
        if self.error is not None:
            raise self.error

    def delete_tag(self, repository: Repository, name: str) -> None:
        self.deleted.append(name)
        if self.error is not None:
            raise self.error


class FakeBranchService:
    def __init__(self, branches: tuple[Branch, ...]) -> None:
        self.branches = branches
        self.tracking_statuses: dict[str, object] = {}
        self.tracking_created: list[tuple[str, str]] = []
        self.upstreams_set: list[tuple[str, str]] = []
        self.upstreams_unset: list[str] = []
        self.renamed: list[tuple[str, str]] = []
        self.deleted: list[str] = []
        self.rename_error: BaseException | None = None
        self.delete_error: BaseException | None = None

    def get_branches(self, repository: Repository) -> tuple[Branch, ...]:
        return self.branches

    def get_tracking_statuses(
        self, repository: Repository, branches: tuple[Branch, ...]
    ) -> dict[str, object]:
        return self.tracking_statuses

    def set_upstream(
        self, repository: Repository, branch_name: str, upstream: str
    ) -> None:
        self.upstreams_set.append((branch_name, upstream))

    def unset_upstream(self, repository: Repository, branch_name: str) -> None:
        self.upstreams_unset.append(branch_name)

    def create_tracking_branch(
        self, repository: Repository, remote_branch: str, local_name: str
    ) -> None:
        self.tracking_created.append((remote_branch, local_name))

    def rename_branch(
        self, repository: Repository, old_name: str, new_name: str
    ) -> None:
        self.renamed.append((old_name, new_name))
        if self.rename_error is not None:
            raise self.rename_error

    def delete_branch(self, repository: Repository, branch_name: str) -> None:
        self.deleted.append(branch_name)
        if self.delete_error is not None:
            raise self.delete_error


class FakeDiffService:
    def __init__(
        self,
        files: tuple[FileChange, ...] = (),
        diff: Diff | None = None,
        *,
        files_error: BaseException | None = None,
        diff_error: BaseException | None = None,
        comparison: CommitComparison | None = None,
        comparison_error: BaseException | None = None,
        comparison_diff: Diff | None = None,
        comparison_gate: threading.Event | None = None,
        comparison_started: threading.Event | None = None,
        comparison_diff_gate: threading.Event | None = None,
        comparison_diff_started: threading.Event | None = None,
    ) -> None:
        self.files = files
        self.diff = diff
        self.files_error = files_error
        self.diff_error = diff_error
        self.comparison = comparison
        self.comparison_error = comparison_error
        self.comparison_diff = comparison_diff
        self._comparison_gate = comparison_gate
        self._comparison_started = comparison_started
        self._comparison_diff_gate = comparison_diff_gate
        self._comparison_diff_started = comparison_diff_started
        self.compare_calls: list[tuple[str, str]] = []
        self.comparison_diff_calls: list[dict[str, object]] = []

    def get_commit_files(
        self, repository: Repository, commit: Commit
    ) -> tuple[FileChange, ...]:
        if self.files_error is not None:
            raise self.files_error
        return self.files

    def get_file_diff(
        self, repository: Repository, commit: Commit, file_change: FileChange
    ) -> Diff:
        if self.diff_error is not None:
            raise self.diff_error
        assert self.diff is not None
        return self.diff

    def compare_commits(
        self,
        repository: Repository,
        base: Commit,
        target: Commit,
        *,
        timeout: float = 120.0,
    ) -> CommitComparison:
        self.compare_calls.append((base.hash, target.hash))
        if self._comparison_started is not None:
            self._comparison_started.set()
        if self._comparison_gate is not None:
            assert self._comparison_gate.wait(5.0)
        if self.comparison_error is not None:
            raise self.comparison_error
        if self.comparison is None:
            return CommitComparison(
                files=(),
                summary=DiffSummary(
                    changed_files=0,
                    additions=0,
                    deletions=0,
                    binary_files=0,
                ),
            )
        return self.comparison

    def get_comparison_diff(
        self,
        repository: Repository,
        base: Commit,
        target: Commit,
        file_change: FileChange,
        *,
        timeout: float = 120.0,
    ) -> Diff:
        self.comparison_diff_calls.append(
            {
                "base_hash": base.hash,
                "target_hash": target.hash,
                "path": file_change.path,
                "old_path": file_change.old_path,
                "timeout": timeout,
            }
        )
        if self._comparison_diff_started is not None:
            self._comparison_diff_started.set()
        if self._comparison_diff_gate is not None:
            assert self._comparison_diff_gate.wait(5.0)
        if self.diff_error is not None:
            raise self.diff_error
        assert self.comparison_diff is not None
        return self.comparison_diff


class FakeChangesService:
    def __init__(
        self,
        changes: tuple[ChangedFile, ...] = (),
        diff: Diff | None = None,
        *,
        changes_error: BaseException | None = None,
        diff_error: BaseException | None = None,
        operation_error: BaseException | None = None,
    ) -> None:
        self.changes = changes
        self.diff = diff
        self.changes_error = changes_error
        self.diff_error = diff_error
        self.operation_error = operation_error
        self.after_stage: tuple[ChangedFile, ...] | None = None
        self.after_unstage: tuple[ChangedFile, ...] | None = None
        self.after_stage_all: tuple[ChangedFile, ...] | None = None
        self.after_unstage_all: tuple[ChangedFile, ...] | None = None
        self.after_discard: tuple[ChangedFile, ...] | None = None
        self.status_requests = 0
        self.diff_requests: list[tuple[str, bool]] = []
        self.stage_requests: list[ChangedFile] = []
        self.unstage_requests: list[ChangedFile] = []
        self.stage_all_requests = 0
        self.unstage_all_requests = 0
        self.discard_requests: list[ChangedFile] = []

    def get_status(self, repository: Repository) -> tuple[ChangedFile, ...]:
        self.status_requests += 1
        if self.changes_error is not None:
            raise self.changes_error
        return self.changes

    def get_file_diff(
        self, repository: Repository, changed_file: ChangedFile, *, staged: bool
    ) -> Diff:
        self.diff_requests.append((changed_file.path, staged))
        if self.diff_error is not None:
            raise self.diff_error
        assert self.diff is not None
        return self.diff

    def get_partial_file_diff(
        self, repository: Repository, changed_file: ChangedFile, *, staged: bool
    ) -> Diff:
        """Worktree diff грузится через partial-вариант: текст и hunks рядом."""
        return self.get_file_diff(repository, changed_file, staged=staged)

    def _raise_operation_error(self) -> None:
        if self.operation_error is not None:
            raise self.operation_error

    def stage_file(
        self, repository: Repository, changed_file: ChangedFile
    ) -> None:
        self.stage_requests.append(changed_file)
        self._raise_operation_error()
        if self.after_stage is not None:
            self.changes = self.after_stage

    def stage_files(
        self, repository: Repository, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        for changed_file in changed_files:
            self.stage_requests.append(changed_file)
        self._raise_operation_error()
        if self.after_stage is not None:
            self.changes = self.after_stage

    def unstage_file(
        self, repository: Repository, changed_file: ChangedFile
    ) -> None:
        self.unstage_requests.append(changed_file)
        self._raise_operation_error()
        if self.after_unstage is not None:
            self.changes = self.after_unstage

    def unstage_files(
        self, repository: Repository, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        for changed_file in changed_files:
            self.unstage_requests.append(changed_file)
        self._raise_operation_error()
        if self.after_unstage is not None:
            self.changes = self.after_unstage

    def stage_all(self, repository: Repository) -> None:
        self.stage_all_requests += 1
        self._raise_operation_error()
        if self.after_stage_all is not None:
            self.changes = self.after_stage_all

    def unstage_all(self, repository: Repository) -> None:
        self.unstage_all_requests += 1
        self._raise_operation_error()
        if self.after_unstage_all is not None:
            self.changes = self.after_unstage_all

    def prepare_discard(self, repository, changed_files):
        state = DiscardState(head=repository.head_commit, branch=repository.current_branch,
                             index="", stamps=(), untracked=())
        return DiscardPlan(repository_path=repository.path, changes=tuple(changed_files), state=state)

    def discard_confirmed(self, repository, plan):
        self.discard_files(repository, plan.changes)

    def discard_file(
        self, repository: Repository, changed_file: ChangedFile
    ) -> None:
        self.discard_requests.append(changed_file)
        self._raise_operation_error()
        if self.after_discard is not None:
            self.changes = self.after_discard

    def discard_files(
        self, repository: Repository, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        for changed_file in changed_files:
            self.discard_requests.append(changed_file)
        self._raise_operation_error()
        if self.after_discard is not None:
            self.changes = self.after_discard


class FakeGitOperationService:
    """Состояние операции и snapshot для unit-тестов контроллера.

    ``changes`` читаются из того же ``FakeChangesService``, поэтому существующие
    проверки фоновых обновлений status продолжают работать.
    """

    def __init__(
        self,
        changes_service,
        *,
        state=None,
        snapshot_error: BaseException | None = None,
        operation_error: BaseException | None = None,
        resolved: bool = True,
    ) -> None:
        self.changes_service = changes_service
        self.state = state
        self.snapshot_error = snapshot_error
        self.operation_error = operation_error
        self.resolved = resolved
        self.continue_requests = 0
        self.skip_requests = 0
        self.abort_requests = 0
        self.mark_requests: list[str] = []

    def get_snapshot(self, repository: Repository, *, known_changes=None):
        from git_visualizer.application.services.operation_service import (
            GitOperationSnapshot,
        )

        if self.snapshot_error is not None:
            raise self.snapshot_error
        changes = known_changes
        if changes is None or self.state is not None:
            changes = self.changes_service.get_status(repository)
        return GitOperationSnapshot(
            changes=changes,
            state=self.state,
        )

    def ensure_writes_allowed(self, repository: Repository) -> None:
        from git_visualizer.application.errors import OperationWriteBlockedError

        if self.state is not None:
            raise OperationWriteBlockedError(self.state)

    def mark_resolved(self, repository: Repository, path: str):
        from git_visualizer.application.services.operation_service import (
            ConflictResolutionResult,
        )

        self.mark_requests.append(path)
        if self.operation_error is not None:
            raise self.operation_error
        snapshot = self.get_snapshot(repository)
        return ConflictResolutionResult(
            path=path, resolved=self.resolved, snapshot=snapshot
        )

    def continue_operation(self, repository: Repository, *, expected_kind=None):
        self.continue_requests += 1
        if self.operation_error is not None:
            raise self.operation_error
        return self._completed_snapshot(repository)

    def skip_operation(self, repository: Repository, *, expected_kind=None):
        self.skip_requests += 1
        if self.operation_error is not None:
            raise self.operation_error
        return self._completed_snapshot(repository)

    def abort_operation(self, repository: Repository, *, expected_kind=None):
        self.abort_requests += 1
        if self.operation_error is not None:
            raise self.operation_error
        return self._completed_snapshot(repository)

    def _completed_snapshot(self, repository: Repository):
        from git_visualizer.application.services.operation_service import (
            GitOperationSnapshot,
        )

        self.state = None
        return GitOperationSnapshot(
            changes=self.changes_service.get_status(repository),
            state=None,
        )


class FakeCommitService:
    def check_revert_destination(self, repository: Repository) -> None:
        pass

    def __init__(self, *, error: BaseException | None = None) -> None:
        self.error = error
        self.requests: list[str] = []

    def commit(self, repository: Repository, message: str) -> None:
        self.requests.append(message)
        if self.error is not None:
            raise self.error


def identity(
    *,
    local_name: str | None = None,
    local_email: str | None = None,
    global_name: str | None = None,
    global_email: str | None = None,
    effective_name: str | None = None,
    effective_email: str | None = None,
) -> GitIdentity:
    return GitIdentity(
        local=GitIdentityValue(name=local_name, email=local_email),
        global_scope=GitIdentityValue(
            name=global_name, email=global_email
        ),
        effective=GitIdentityValue(
            name=effective_name, email=effective_email
        ),
    )


class FakeIdentityService:
    def __init__(
        self,
        *,
        identity_value: GitIdentity | None = None,
        read_error: BaseException | None = None,
        update_error: BaseException | None = None,
    ) -> None:
        self.identity_value = identity_value or identity(
            global_name="Global", global_email="global@example.com"
        )
        self.read_error = read_error
        self.update_error = update_error
        self.read_requests = 0
        self.updates: list[tuple[IdentityScope, str, str]] = []

    def read(self, repository: Repository) -> GitIdentity:
        self.read_requests += 1
        if self.read_error is not None:
            raise self.read_error
        return self.identity_value

    def update_local(
        self, repository: Repository, *, name: str, email: str
    ) -> IdentityUpdateResult:
        self.updates.append((IdentityScope.LOCAL, name, email))
        if self.update_error is not None:
            raise self.update_error
        self.identity_value = identity(
            local_name=name,
            local_email=email,
            global_name=self.identity_value.global_scope.name,
            global_email=self.identity_value.global_scope.email,
            effective_name=name,
            effective_email=email,
        )
        return IdentityUpdateResult(
            scope=IdentityScope.LOCAL, identity=self.identity_value
        )

    def update_global(
        self, repository: Repository, *, name: str, email: str
    ) -> IdentityUpdateResult:
        self.updates.append((IdentityScope.GLOBAL, name, email))
        if self.update_error is not None:
            raise self.update_error
        self.identity_value = identity(
            local_name=self.identity_value.local.name,
            local_email=self.identity_value.local.email,
            global_name=name,
            global_email=email,
            effective_name=self.identity_value.local.name or name,
            effective_email=self.identity_value.local.email or email,
        )
        return IdentityUpdateResult(
            scope=IdentityScope.GLOBAL, identity=self.identity_value
        )


class FakeRemoteService:
    def __init__(
        self,
        *,
        error: BaseException | None = None,
        gate: threading.Event | None = None,
        started: threading.Event | None = None,
    ) -> None:
        self.error = error
        self._gate = gate
        self._started = started
        self.fetch_requests: list[str] = []
        self.fetch_tags_requests: list[bool] = []
        self.pull_requests = 0
        self.push_requests = 0
        self.initial_push_requests: list[str] = []
        self.delete_requests: list[tuple[str, str]] = []
        self.pushed_tags: list[tuple[str, str]] = []
        self.deleted_tags: list[tuple[str, str]] = []

    def _wait(self) -> None:
        if self._started is not None:
            self._started.set()
        if self._gate is not None:
            assert self._gate.wait(5.0)

    def fetch(
        self, repository: Repository, remote_name: str, *, tags: bool = False
    ):
        self.fetch_requests.append(remote_name)
        self.fetch_tags_requests.append(tags)
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="fetch-tags" if tags else "fetch", remote=remote_name
        )

    def pull(self, repository: Repository):
        self.pull_requests += 1
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="pull",
            branch=repository.current_branch,
            upstream="origin/main",
            output="Already up to date.",
        )

    def push(self, repository: Repository):
        self.push_requests += 1
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="push",
            branch=repository.current_branch,
            upstream="origin/main",
        )

    def push_initial(self, repository: Repository, remote_name: str):
        self.initial_push_requests.append(remote_name)
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="push",
            remote=remote_name,
            branch=repository.current_branch,
            upstream=f"{remote_name}/{repository.current_branch}",
        )

    def delete_remote_branch(
        self, repository: Repository, remote_name: str, branch_name: str
    ):
        self.delete_requests.append((remote_name, branch_name))
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="delete-branch",
            remote=remote_name,
            branch=branch_name,
        )

    def push_tag(
        self, repository: Repository, remote_name: str, tag_name: str
    ):
        self.pushed_tags.append((remote_name, tag_name))
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="push-tag", remote=remote_name, tag=tag_name
        )

    def delete_remote_tag(
        self, repository: Repository, remote_name: str, tag_name: str
    ):
        self.deleted_tags.append((remote_name, tag_name))
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="delete-tag", remote=remote_name, tag=tag_name
        )


def build_controller(
    *,
    repository: Repository,
    commits: tuple[Commit, ...] = (),
    branches: tuple[Branch, ...] = (),
    remotes: tuple[Remote, ...] = (),
    open_error: BaseException | None = None,
    init_error: BaseException | None = None,
    init_confirmation_error: BaseException | None = None,
    history_error: BaseException | None = None,
    files: tuple[FileChange, ...] = (),
    diff: Diff | None = None,
    files_error: BaseException | None = None,
    diff_error: BaseException | None = None,
    comparison: CommitComparison | None = None,
    comparison_error: BaseException | None = None,
    comparison_diff: Diff | None = None,
    comparison_gate: threading.Event | None = None,
    comparison_started: threading.Event | None = None,
    comparison_diff_gate: threading.Event | None = None,
    comparison_diff_started: threading.Event | None = None,
    environment: GitEnvironment | None = None,
    environment_error: BaseException | None = None,
    changes_service: FakeChangesService | None = None,
    commit_service: FakeCommitService | None = None,
    remote_service: FakeRemoteService | None = None,
    identity_service: FakeIdentityService | None = None,
    environment_service: FakeEnvironmentService | None = None,
    branch_service: FakeBranchService | None = None,
    tag_service: FakeTagService | None = None,
    history: FakeHistoryService | None = None,
) -> tuple[RepositoryController, FakeHistoryService]:
    history = history or FakeHistoryService(commits, error=history_error)
    fake_changes = changes_service or FakeChangesService()
    controller = RepositoryController(
        repository_service=FakeRepositoryService(
            repository,
            remotes=remotes,
            error=open_error,
            init_error=init_error,
            init_confirmation_error=init_confirmation_error,
        ),
        history_service=history,
        branch_service=branch_service or FakeBranchService(branches),
        tag_service=tag_service or FakeTagService(),
        graph_service=GraphService(),
        diff_service=FakeDiffService(
            files,
            diff,
            files_error=files_error,
            diff_error=diff_error,
            comparison=comparison,
            comparison_error=comparison_error,
            comparison_diff=comparison_diff,
            comparison_gate=comparison_gate,
            comparison_started=comparison_started,
            comparison_diff_gate=comparison_diff_gate,
            comparison_diff_started=comparison_diff_started,
        ),
        changes_service=fake_changes,
        commit_service=commit_service or FakeCommitService(),
        operation_service=FakeGitOperationService(fake_changes),
        remote_service=remote_service or FakeRemoteService(),
        identity_service=identity_service or FakeIdentityService(),
        git_environment_service=(
            environment_service
            or FakeEnvironmentService(
                environment=environment, error=environment_error
            )
        ),
    )
    return controller, history


def wait_until(
    qt_app,
    predicate: Callable[[], bool],
    *,
    timeout: float = 5.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("условие не выполнилось за отведённое время")
        qt_app.processEvents()
        time.sleep(0.005)


class MemorySettingsStorage:
    """Замена ``QSettings`` для тестов, которым не важно сохранение на диск.

    Поддерживает используемую приложением часть API: группы, ``contains`` и
    ``remove`` вместе с вложенными ключами.
    """

    def __init__(self) -> None:
        self._values: dict[str, object] = {}
        self._prefix = ""

    def _key(self, key: str) -> str:
        key = key.strip("/")
        if not self._prefix:
            return key
        return f"{self._prefix}/{key}" if key else self._prefix

    def beginGroup(self, prefix: str) -> None:  # noqa: N802 (QSettings API)
        self._prefix = self._key(prefix)

    def endGroup(self) -> None:  # noqa: N802 (QSettings API)
        self._prefix = (
            self._prefix.rsplit("/", 1)[0] if "/" in self._prefix else ""
        )

    def value(self, key: str, default: object = None, *, type=None) -> object:
        value = self._values.get(self._key(key), default)
        if type is bool and isinstance(value, str):
            return value.lower() not in ("", "0", "false")
        return type(value) if type is not None else value

    def setValue(self, key: str, value: object) -> None:  # noqa: N802 (QSettings API)
        self._values[self._key(key)] = value

    def remove(self, key: str) -> None:
        full_key = self._key(key)
        self._values.pop(full_key, None)
        nested_prefix = f"{full_key}/"
        for nested in [
            item for item in self._values if item.startswith(nested_prefix)
        ]:
            self._values.pop(nested, None)

    def contains(self, key: str) -> bool:
        return self._key(key) in self._values

    def childGroups(self) -> list[str]:  # noqa: N802 (QSettings API)
        prefix = f"{self._prefix}/" if self._prefix else ""
        return sorted(
            {
                item[len(prefix):].split("/", 1)[0]
                for item in self._values
                if item.startswith(prefix) and "/" in item[len(prefix):]
            }
        )

    def allKeys(self) -> list[str]:  # noqa: N802 (QSettings API)
        return list(self._values)

    def sync(self) -> None:
        pass

    def status(self):
        return QSettings.Status.NoError


def memory_settings() -> AppSettings:
    """Настройки без файла: тесты не трогают конфигурацию пользователя."""
    return AppSettings(MemorySettingsStorage())


@contextmanager
def opened_window(
    controller: RepositoryController,
    settings: AppSettings | None = None,
) -> Iterator[MainWindow]:
    window = MainWindow(controller, settings or memory_settings())
    try:
        yield window
    finally:
        window.close()


def make_settings(tmp_path: Path) -> AppSettings:
    """Настройки во временном INI-файле: проверяют сохранение между запусками."""
    return AppSettings(
        QSettings(
            str(tmp_path / "git-visualizer-settings.ini"),
            QSettings.Format.IniFormat,
        )
    )


def assert_view_state_close(
    actual: GraphViewState | None,
    expected: GraphViewState,
    *,
    tolerance: float = 1e-6,
) -> None:
    assert actual is not None
    assert abs(actual.zoom - expected.zoom) < 1e-9
    assert abs(actual.center_x - expected.center_x) < tolerance
    assert abs(actual.center_y - expected.center_y) < tolerance


def patch_folder_dialog(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )


# --- стартовый экран ---


def test_main_window_starts_on_start_screen(qt_app) -> None:
    commit = make_commit("head")
    controller, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=commit.hash,
            ),
        ),
    )

    with opened_window(controller) as window:
        assert window.windowTitle() == "Git Visualizer"
        assert window.stack.currentWidget() is window.start_screen
        assert window.start_screen.open_button.text() == "Открыть папку"
        assert window.start_screen.open_button.isEnabled()
        assert window.start_screen.create_button.text() == "Создать…"
        assert window.start_screen.create_button.isEnabled()


def test_start_screen_hides_application_version(qt_app) -> None:
    controller, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    with opened_window(controller) as window:
        assert window.start_screen.findChild(QLabel, "start_screen_version") is None
        assert window.statusBar().isHidden()


def test_start_screen_texts_fit_and_do_not_overlap(qt_app) -> None:
    controller, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    with opened_window(controller) as window:
        window.resize(1280, 800)
        window.show()
        wait_until(
            qt_app,
            lambda: "поддерживается" in window.start_screen.git_status_label.text(),
        )
        qt_app.processEvents()
        screen = window.start_screen
        card = screen.findChild(QFrame, "start_screen_card")
        subtitle = screen.findChild(QLabel, "start_screen_subtitle")
        assert card is not None and subtitle is not None
        assert screen.git_status_label.isHidden()
        assert subtitle.isVisible() and screen.empty_open_button.isVisible()
        assert not screen.last_project.isVisible() and not screen.lists.isVisible()
        assert screen.open_button.geometry().right() <= screen.more_button.geometry().left()
        assert subtitle.geometry().bottom() < screen.empty_open_button.geometry().top()
        assert card.height() >= card.layout().sizeHint().height()


def test_start_screen_shows_supported_git_version(qt_app) -> None:
    controller, _ = build_controller(repository=make_repository(Path("repo"), head_commit=None))

    with opened_window(controller) as window:
        wait_until(
            qt_app,
            lambda: "2.54.0" in window.start_screen.git_status_label.text(),
        )
        assert "поддерживается" in window.start_screen.git_status_label.text()


def test_start_screen_warns_about_old_git_version(qt_app) -> None:
    controller, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None),
        environment=GitEnvironment(
            version=(2, 22, 1), raw_version="git version 2.22.1.windows.1"
        ),
    )

    with opened_window(controller) as window:
        wait_until(
            qt_app,
            lambda: "2.22.1" in window.start_screen.git_status_label.text(),
        )
        text = window.start_screen.git_status_label.text()
        assert "2.23" in text
        assert "Обновите Git" in text


def test_start_screen_shows_git_not_found_instruction(qt_app) -> None:
    controller, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None),
        environment_error=GitNotFoundError("git"),
    )

    with opened_window(controller) as window:
        window.resize(1280, 800)
        window.show()
        wait_until(
            qt_app,
            lambda: "Git не найден" in window.start_screen.git_status_label.text(),
        )
        qt_app.processEvents()
        label = window.start_screen.git_status_label
        card = window.start_screen.findChild(QFrame, "start_screen_card")
        assert "git-scm.com" in label.text()
        assert label.height() >= label.heightForWidth(label.width())
        assert card is not None and label.isVisible()
        assert label.geometry().top() > card.geometry().bottom()
        assert card.height() >= card.layout().sizeHint().height()


# --- открытие репозитория и загрузка истории ---


def test_open_repository_through_folder_dialog_shows_workspace(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = make_commit("old", subject="Первый коммит")
    new = make_commit("new", subject="Второй коммит", parents=(old.hash,))
    repo_path = tmp_path / "my-repo"
    repo_path.mkdir()
    branches = (
        Branch(name="main", is_remote=False, is_current=True, commit_hash=new.hash),
        Branch(name="origin/main", is_remote=True, is_current=False, commit_hash=new.hash),
    )
    remotes = (Remote(name="origin", fetch_url="https://example.com/repo.git"),)
    controller, _ = build_controller(
        repository=make_repository(repo_path, head_commit=new.hash, name="my-repo"),
        commits=(new, old),
        branches=branches,
        remotes=remotes,
    )
    patch_folder_dialog(monkeypatch, repo_path)

    with opened_window(controller) as window:
        wait_until(
            qt_app,
            lambda: "поддерживается" in window.start_screen.git_status_label.text(),
        )
        window.start_screen.open_button.click()

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.stack.currentWidget() is window.workspace_page,
        )

        workspace = window.workspace_page
        assert window.windowTitle() == "Git Visualizer — my-repo"
        assert workspace.top_bar.repository_name_label.text() == "my-repo"
        assert workspace.top_bar.branch_label.text() == "Ветка: main"
        assert workspace.top_bar.refresh_button.isEnabled()
        assert workspace.top_bar.close_button.isEnabled()
        assert workspace.top_bar.remote_combo.count() == 1
        assert workspace.top_bar.selected_remote == "origin"
        assert workspace.top_bar.fetch_button.isEnabled()
        assert workspace.top_bar.pull_button.isEnabled()
        assert workspace.top_bar.push_button.isEnabled()
        assert workspace.graph_view.commit_count == 2
        assert workspace.mode_stack.count() == 2
        assert workspace.mode_stack.currentWidget() is workspace.graph_area
        assert workspace.history_button.isChecked() and not workspace.changes_button.isChecked()
        assert workspace.graph_view.parentWidget() is workspace.graph_area
        assert workspace.branches_panel.tree.topLevelItemCount() == 4
        assert workspace.details_panel.current_commit is None
        assert workspace.details_panel.placeholder_text == "Коммит не выбран"
        assert workspace.changes_panel.objectName() == "changes_panel"

        data = workspace.workspace_data
        assert data is not None
        assert data.commits == (new, old)
        assert data.branches == branches
        assert data.remotes == remotes
        assert data.layout.nodes
        assert workspace.top_bar.repository_name_label.toolTip() == str(repo_path)


def test_selecting_commit_saves_hash_and_updates_details(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = make_commit("old", subject="Первый коммит")
    new = make_commit(
        "new",
        subject="Второй коммит",
        body="Подробное сообщение\nвторая строка",
        parents=(old.hash,),
        refs=("HEAD", "refs/heads/main", "refs/remotes/origin/main"),
        author_name="Анна Автор",
        author_email="anna@example.com",
        committer_name="Иван Коммиттер",
        committer_email="ivan@example.com",
    )
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=new.hash),
        commits=(new, old),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=new.hash),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    selected: list[str] = []

    with opened_window(controller) as window:
        window.commit_selected.connect(selected.append)
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )
        assert window.selected_commit_hash is None

        window.workspace_page.graph_view.commit_selected.emit(old.hash)

        details = window.workspace_page.details_panel
        assert window.selected_commit_hash == old.hash
        assert details.current_commit is old
        assert selected == [old.hash]

        window.workspace_page.graph_view.commit_selected.emit(new.hash)
        metadata = details.metadata_view.toPlainText()
        assert new.short_hash in metadata
        assert new.hash in metadata
        assert "Анна Автор" in metadata
        assert "anna@example.com" in metadata
        assert "Иван Коммиттер" in metadata
        assert "ivan@example.com" in metadata
        assert "main, origin/main" in metadata
        assert "Второй коммит" in metadata
        assert "Подробное сообщение" in metadata
        assert "Изменения относительно родителя" in metadata


def test_commit_files_and_diffs_are_shown_for_merge_commit(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_parent = make_commit("first-parent", subject="Первый родитель")
    second_parent = make_commit("second-parent", subject="Второй родитель")
    merge = make_commit(
        "merge",
        subject="Merge feature",
        parents=(first_parent.hash, second_parent.hash),
    )
    files = (
        FileChange(path="added.txt", change_type=FileChangeType.ADDED),
        FileChange(path="modified.txt", change_type=FileChangeType.MODIFIED),
        FileChange(
            path="renamed.txt",
            change_type=FileChangeType.RENAMED,
            old_path="old.txt",
        ),
        FileChange(path="deleted.txt", change_type=FileChangeType.DELETED),
        FileChange(
            path="copy.txt",
            change_type=FileChangeType.COPIED,
            old_path="source.txt",
        ),
    )
    diff = Diff(
        path="renamed.txt",
        old_path="old.txt",
        text=(
            "diff --git a/old.txt b/renamed.txt\n"
            "similarity index 100%\n"
            "rename from old.txt\n"
            "rename to renamed.txt\n"
            "@@ -1 +1 @@\n"
            "-old line\n"
            "+new line\n"
        ),
        base_commit_hash=first_parent.hash,
    )
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=merge.hash),
        commits=(merge, first_parent, second_parent),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=merge.hash,
            ),
        ),
        files=files,
        diff=diff,
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller) as window:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )
        window.workspace_page.graph_view.commit_selected.emit(merge.hash)
        details = window.workspace_page.details_panel
        wait_until(qt_app, lambda: len(details.files) == len(files))

        metadata = details.metadata_view.toPlainText()
        assert "Merge-коммит" in metadata
        assert first_parent.short_hash in metadata
        assert details.files_tree.topLevelItemCount() == len(files)
        assert details.files_tree.topLevelItem(0).text(1) == "добавлен"
        assert details.files_tree.topLevelItem(2).text(0) == "old.txt → renamed.txt"
        assert details.files_tree.topLevelItem(2).text(1) == "переименован"
        assert details.files_tree.topLevelItem(3).text(1) == "удалён"
        assert details.files_tree.topLevelItem(4).text(1) == "скопирован"

        details.files_tree.setCurrentItem(details.files_tree.topLevelItem(2))
        wait_until(qt_app, lambda: bool(window.diff_overlay.diff_view.text))

        assert details.selected_file == files[2]
        assert window.workspace_page.selected_file == files[2]
        assert not window.diff_overlay.isHidden()
        assert window.diff_overlay.diff_view.text == diff.text
        assert "первым родителем" in window.diff_overlay.diff_view.base_label.text()
        assert first_parent.short_hash in window.diff_overlay.diff_view.base_label.text()
        assert "renamed.txt" in window.diff_overlay.diff_view.header_label.text()


def test_file_diff_opens_in_window_overlay_and_closes_with_cross(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("commit")
    file_change = FileChange(path="file.txt", change_type=FileChangeType.MODIFIED)
    diff = Diff(path="file.txt", text="@@ -1 +1 @@\n-old\n+new\n")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        files=(file_change,),
        diff=diff,
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller) as window:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )
        window.workspace_page.graph_view.commit_selected.emit(commit.hash)

        details = window.workspace_page.details_panel
        wait_until(qt_app, lambda: len(details.files) == 1)
        assert window.diff_overlay.isHidden()
        # Внутреннего diff и его splitter'а в деталях больше нет (исходная жалоба).
        assert not hasattr(details, "diff_view")
        assert not hasattr(details, "details_splitter")

        details.files_tree.setCurrentItem(details.files_tree.topLevelItem(0))
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )
        assert "+new" in window.diff_overlay.diff_view.text
        assert "file.txt" in window.diff_overlay.diff_view.header_label.text()

        window.diff_overlay.close_button.click()

        assert window.diff_overlay.isHidden()
        assert details.files_tree.currentItem() is None
        assert details.selected_file is None
        assert window.workspace_page.selected_file is None

        # После закрытия тот же файл можно открыть повторно.
        details.files_tree.setCurrentItem(details.files_tree.topLevelItem(0))
        wait_until(qt_app, lambda: not window.diff_overlay.isHidden())


def test_file_diff_opens_from_the_file_context_menu(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("commit")
    file_change = FileChange(path="file.txt", change_type=FileChangeType.MODIFIED)
    diff = Diff(path="file.txt", text="@@ -1 +1 @@\n-old\n+new\n")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=commit.hash,
            ),
        ),
        files=(file_change,),
        diff=diff,
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller) as window:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )
        window.workspace_page.graph_view.commit_selected.emit(commit.hash)
        details = window.workspace_page.details_panel
        wait_until(qt_app, lambda: bool(details.files))

        action = next(
            action
            for action in details.build_files_menu(details.files[0]).actions()
            if action.text() == "Diff"
        )
        assert action.isEnabled()
        action.trigger()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )

        assert "+new" in window.diff_overlay.diff_view.text
        assert "file.txt" in window.diff_overlay.diff_view.header_label.text()
        # Действие меню выбирает тот же файл, что и левый клик.
        assert details.selected_file == file_change
        assert window.workspace_page.selected_file == file_change
        assert details.files_tree.currentItem() is details.files_tree.topLevelItem(0)


def test_root_commit_uses_empty_tree_comparison(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_commit("root", subject="Первый коммит")
    file_change = FileChange(path="file.txt", change_type=FileChangeType.ADDED)
    diff = Diff(
        path="file.txt",
        text=(
            "diff --git a/file.txt b/file.txt\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/file.txt\n"
            "@@ -0,0 +1 @@\n"
            "+content\n"
        ),
        base_commit_hash=None,
    )
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=root.hash),
        commits=(root,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=root.hash),
        ),
        files=(file_change,),
        diff=diff,
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller) as window:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )
        window.workspace_page.graph_view.commit_selected.emit(root.hash)
        details = window.workspace_page.details_panel
        wait_until(qt_app, lambda: len(details.files) == 1)

        metadata = details.metadata_view.toPlainText()
        assert "Корневой коммит" in metadata
        assert "пустого дерева" in metadata

        details.files_tree.setCurrentItem(details.files_tree.topLevelItem(0))
        wait_until(qt_app, lambda: bool(window.diff_overlay.diff_view.text))

        assert "пустым деревом" in window.diff_overlay.diff_view.base_label.text()
        assert "+content" in window.diff_overlay.diff_view.text


def test_diff_view_reports_binary_and_truncated_diff(qt_app) -> None:
    view = DiffView()
    view.show_diff(
        Diff(path="image.png", text="", is_binary=True, base_commit_hash="a" * 40),
        title="image.png — изменён",
        base_text="Сравнение с родителем aaaaaaa.",
    )
    assert "Бинарный файл" in view.message_text
    assert view.is_editor_visible is False

    view.show_diff(
        Diff(
            path="big.txt",
            text="+added\n-removed\n context\n",
            is_truncated=True,
            base_commit_hash="a" * 40,
        ),
        title="big.txt — изменён",
        base_text="Сравнение с родителем aaaaaaa.",
    )
    assert view.is_editor_visible is True
    assert "+added" in view.text
    assert "Diff обрезан" in view.notice_text


def test_diff_line_kinds_distinguish_added_deleted_and_headers() -> None:
    assert classify_diff_line("+added") is DiffLineKind.ADDED
    assert classify_diff_line("-removed") is DiffLineKind.DELETED
    assert classify_diff_line("@@ -1 +1 @@") is DiffLineKind.HUNK
    assert classify_diff_line("+++ b/file.txt") is DiffLineKind.HEADER
    assert classify_diff_line("--- a/file.txt") is DiffLineKind.HEADER
    assert classify_diff_line("diff --git a/x b/x") is DiffLineKind.HEADER
    assert classify_diff_line(" context") is DiffLineKind.CONTEXT


def test_diff_view_paints_added_and_deleted_lines_differently(qt_app) -> None:
    view = DiffView()
    view.show_diff(
        Diff(
            path="file.txt",
            text="@@ -1 +1 @@\n-old\n+new\n context\n",
            base_commit_hash="a" * 40,
        ),
        title="file.txt — изменён",
        base_text="Сравнение с родителем aaaaaaa.",
    )
    qt_app.processEvents()
    document = view.editor.document()

    def background(block_number: int) -> str:
        block = document.findBlockByNumber(block_number)
        formats = block.layout().formats()
        assert formats
        return formats[0].format.background().color().name()

    from git_visualizer.presentation.theme import colors
    assert background(1) == colors()["delete"]
    assert background(2) == colors()["add"]
    assert background(1) != background(2)


def test_commit_files_error_is_shown_and_keeps_commit_details(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("commit")
    error = GitCommandError(128, command=("git", "diff-tree"), stderr="fatal")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        files_error=error,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    shown: list[tuple[str, BaseException]] = []

    with opened_window(controller) as window:
        monkeypatch.setattr(
            window, "_show_error", lambda title, exc: shown.append((title, exc))
        )
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )
        window.workspace_page.graph_view.commit_selected.emit(commit.hash)
        wait_until(qt_app, lambda: bool(shown))

        details = window.workspace_page.details_panel
        assert shown[0][0] == "Не удалось загрузить файлы коммита"
        assert shown[0][1] is error
        assert details.current_commit is commit
        assert "Не удалось загрузить список файлов" in details.files_status_label.text()


def test_refresh_reloads_history_manually(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = make_commit("old", subject="Первый коммит")
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=old.hash),
        commits=(old,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=old.hash),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller) as window:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.graph_view.commit_count == 1,
        )

        new = make_commit("new", subject="Новый коммит")
        history.commits = (new, old)
        window.workspace_page.top_bar.refresh_button.click()

        wait_until(
            qt_app,
            lambda: window.workspace_page.graph_view.commit_count == 2,
        )
        assert window.workspace_page.top_bar.refresh_button.isEnabled()
        assert window.selected_commit_hash is None


# --- панель Changes ---

WORKTREE_CHANGES = (
    ChangedFile(path="staged.txt", staged_change=FileChangeType.MODIFIED),
    ChangedFile(
        path="both.txt",
        staged_change=FileChangeType.MODIFIED,
        unstaged_change=FileChangeType.MODIFIED,
    ),
    ChangedFile(path="untracked.txt", is_untracked=True),
    ChangedFile(path="conflict.txt", is_conflicted=True),
)


def open_workspace_with_changes(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    changes_service: FakeChangesService,
    *,
    commit_service: FakeCommitService | None = None,
) -> tuple[MainWindow, FakeChangesService]:
    commit = make_commit("only")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
        commit_service=commit_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.start_screen.open_button.click()
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.changes_panel.status_label.text() != "Изменения не загружены",
    )
    return window, changes_service


def test_changes_panel_shows_staged_and_unstaged_and_routes_diff(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    diff = Diff(path="both.txt", text="@@ -1 +1 @@\n-old\n+new\n")
    changes_service = FakeChangesService(WORKTREE_CHANGES, diff)

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == WORKTREE_CHANGES)

        assert [change.path for change in panel.unstaged_files] == [
            "both.txt",
            "untracked.txt",
            "conflict.txt",
        ]
        assert [change.path for change in panel.staged_files] == [
            "staged.txt",
            "both.txt",
        ]
        assert panel.unstaged_group.title() == "Вне индекса (3)"
        assert panel.staged_group.title() == "В индексе (2)"
        assert "Вне индекса: 3" in panel.status_label.text()
        assert "В индексе: 2" in panel.status_label.text()

        # Файл с обоими изменениями есть в обеих секциях.
        assert panel.unstaged_tree.topLevelItemCount() == 3
        assert panel.staged_tree.topLevelItemCount() == 2
        assert panel.staged_tree.topLevelItem(1).text(0) == "both.txt"

        # Клик по файлу только выбирает его и не открывает diff.
        panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(1))
        assert window.diff_overlay.isHidden()
        assert changes_service.diff_requests == []
        assert panel.selected_file == WORKTREE_CHANGES[1]
        assert panel.selected_is_staged is True
        assert panel.unstaged_tree.currentItem() is None

        # Diff открывается отдельной кнопкой.
        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and window.diff_overlay.diff_view.is_editor_visible,
        )
        assert changes_service.diff_requests == [("both.txt", True)]
        assert "в индексе" in window.diff_overlay.diff_view.header_label.text()
        assert "Staged diff" in window.diff_overlay.diff_view.base_label.text()
        assert "+new" in window.diff_overlay.diff_view.text
        assert window._diff_overlay_kind == "worktree"

        # Смена выбора закрывает прежний diff; новый открывается кнопкой.
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        assert window.diff_overlay.isHidden()
        assert changes_service.diff_requests == [("both.txt", True)]
        assert panel.selected_is_staged is False
        assert panel.staged_tree.currentItem() is None

        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: len(changes_service.diff_requests) == 2
            and "Unstaged diff" in window.diff_overlay.diff_view.base_label.text()
            and window.diff_overlay.diff_view.is_editor_visible,
        )
        assert changes_service.diff_requests == [
            ("both.txt", True),
            ("both.txt", False),
        ]
        assert "вне индекса" in window.diff_overlay.diff_view.header_label.text()

        # Крестик закрывает панель, но сохраняет выбор Changes: Stage/Unstage
        # доступны сразу, а тот же diff можно открыть кнопкой повторно.
        window.diff_overlay.close_button.click()
        assert window.diff_overlay.isHidden()
        assert panel.selected_file == WORKTREE_CHANGES[1]
        assert panel.diff_button.isEnabled()
        assert window._diff_overlay_kind is None

        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: len(changes_service.diff_requests) == 3
            and window.diff_overlay.diff_view.is_editor_visible,
        )
    finally:
        window.close()


def test_untracked_file_shows_notice_without_git_diff(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes_service = FakeChangesService(WORKTREE_CHANGES)
    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == WORKTREE_CHANGES)

        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(1))

        assert window.diff_overlay.isHidden()
        assert changes_service.diff_requests == []
        assert panel.selected_file is not None
        assert panel.selected_file.path == "untracked.txt"

        panel.diff_button.click()

        assert not window.diff_overlay.isHidden()
        assert "не отслеживается" in window.diff_overlay.diff_view.message_text
        assert "untracked.txt" in window.diff_overlay.diff_view.header_label.text()
        assert window._diff_overlay_kind == "worktree"
    finally:
        window.close()


def test_changes_empty_state_is_explicit(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes_service = FakeChangesService(())
    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.is_clean)
        assert panel.status_label.text() == "Изменений нет — рабочая директория чиста."
        assert panel.unstaged_tree.topLevelItem(0).text(0) == "Нет незакоммиченных изменений"
        assert panel.staged_tree.topLevelItem(0).text(0) == "Нет файлов в индексе"
        assert panel.unstaged_group.title() == "Вне индекса (0)"
        assert panel.staged_group.title() == "В индексе (0)"
        assert "Изменений нет" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_changes_refresh_button_reloads_status(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes_service = FakeChangesService(())
    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.is_clean)
        requests_before = changes_service.status_requests

        changes_service.changes = (ChangedFile(path="new.txt", is_untracked=True),)
        panel.refresh_button.click()

        wait_until(qt_app, lambda: panel.changes == changes_service.changes)
        assert changes_service.status_requests == requests_before + 1
        assert panel.unstaged_tree.topLevelItem(0).text(0) == "new.txt"
        assert panel.unstaged_tree.topLevelItem(0).text(1) == "не отслеживается"
    finally:
        window.close()


def test_changes_failure_is_reported_and_panel_shows_error(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = GitCommandError(128, command=("git", "status"), stderr="fatal")
    changes_service = FakeChangesService(changes_error=error)
    commit = make_commit("only")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    shown: list[tuple[str, BaseException]] = []

    with opened_window(controller) as window:
        monkeypatch.setattr(
            window, "_show_error", lambda title, exc: shown.append((title, exc))
        )
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: bool(shown))

        panel = window.workspace_page.changes_panel
        assert shown[0][0] == "Не удалось загрузить изменения"
        assert shown[0][1] is error
        assert panel.status_label.text() == "Не удалось загрузить изменения."
        assert panel.changes == ()
        assert panel.refresh_button.isEnabled()


# --- Stage/Unstage через главное окно ---


def test_stage_selected_file_works_without_opening_diff(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unstaged = (
        ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),
    )
    staged = (
        ChangedFile(path="file.txt", staged_change=FileChangeType.MODIFIED),
    )
    changes_service = FakeChangesService(unstaged)
    changes_service.after_stage = staged

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == unstaged)
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))

        # Клик по файлу только выбирает его: diff не запрашивается.
        assert window.diff_overlay.isHidden()
        assert changes_service.diff_requests == []

        panel.stage_button.click()

        wait_until(qt_app, lambda: panel.changes == staged)
        assert changes_service.stage_requests == [unstaged[0]]
        assert changes_service.diff_requests == []
        assert window.diff_overlay.isHidden()
    finally:
        window.close()


def test_stage_multiple_selected_files_runs_one_batch_operation(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ChangedFile(path="first.txt", unstaged_change=FileChangeType.MODIFIED)
    second = ChangedFile(path="second.txt", is_untracked=True)
    unstaged = (first, second)
    staged = (
        ChangedFile(path="first.txt", staged_change=FileChangeType.MODIFIED),
        ChangedFile(path="second.txt", staged_change=FileChangeType.ADDED),
    )
    changes_service = FakeChangesService(unstaged)
    changes_service.after_stage = staged

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == unstaged)
        tree = panel.unstaged_tree
        tree.setCurrentItem(tree.topLevelItem(0))
        tree.topLevelItem(1).setSelected(True)
        assert not panel.diff_button.isEnabled()

        panel.stage_button.click()

        wait_until(qt_app, lambda: panel.changes == staged)
        assert changes_service.stage_requests == [first, second]
        assert window.diff_overlay.isHidden()
        assert window._changes_operation is None
    finally:
        window.close()


def test_stage_selected_file_refreshes_status_and_shows_staged_diff(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unstaged = (
        ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),
    )
    staged = (
        ChangedFile(path="file.txt", staged_change=FileChangeType.MODIFIED),
    )
    diff = Diff(path="file.txt", text="@@ -1 +1 @@\n-old\n+new\n")
    changes_service = FakeChangesService(unstaged, diff)
    changes_service.after_stage = staged

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == unstaged)
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        # Diff открываем только явно, чтобы проверить его переключение после stage.
        assert window.diff_overlay.isHidden()
        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and changes_service.diff_requests == [("file.txt", False)],
        )

        panel.stage_button.click()

        wait_until(qt_app, lambda: panel.changes == staged)
        wait_until(
            qt_app,
            lambda: changes_service.diff_requests[-1:] == [("file.txt", True)]
            and "Staged diff" in window.diff_overlay.diff_view.base_label.text(),
        )
        assert changes_service.stage_requests == [unstaged[0]]
        assert panel.staged_files == staged
        assert panel.unstaged_files == ()
        assert window._changes_operation is None
    finally:
        window.close()


def test_unstage_selected_file_keeps_worktree_changes_and_shows_unstaged_diff(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = (
        ChangedFile(path="file.txt", staged_change=FileChangeType.MODIFIED),
    )
    unstaged = (
        ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),
    )
    diff = Diff(path="file.txt", text="@@ -1 +1 @@\n-old\n+new\n")
    changes_service = FakeChangesService(staged, diff)
    changes_service.after_unstage = unstaged

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == staged)
        panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(0))
        assert window.diff_overlay.isHidden()
        panel.diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and changes_service.diff_requests == [("file.txt", True)],
        )

        panel.unstage_button.click()

        wait_until(qt_app, lambda: panel.changes == unstaged)
        wait_until(
            qt_app,
            lambda: changes_service.diff_requests[-1:] == [("file.txt", False)]
            and "Unstaged diff" in window.diff_overlay.diff_view.base_label.text(),
        )
        assert changes_service.unstage_requests == [staged[0]]
        assert panel.unstaged_files == unstaged
        assert panel.staged_files == ()
    finally:
        window.close()


def test_stage_all_confirmation_shows_scope_and_skips_conflicts(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes = (
        ChangedFile(path="modified.txt", unstaged_change=FileChangeType.MODIFIED),
        ChangedFile(path="новый файл.txt", is_untracked=True),
        ChangedFile(path="conflict.txt", is_conflicted=True),
    )
    staged = (
        ChangedFile(path="modified.txt", staged_change=FileChangeType.MODIFIED),
        ChangedFile(path="новый файл.txt", staged_change=FileChangeType.ADDED),
        ChangedFile(path="conflict.txt", is_conflicted=True),
    )
    changes_service = FakeChangesService(changes)
    changes_service.after_stage_all = staged

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == changes)
        confirmations: list[tuple[str, tuple[ChangedFile, ...], tuple[ChangedFile, ...]]] = []

        def confirm(operation, files, conflicts):
            confirmations.append((operation, files, conflicts))
            return True

        monkeypatch.setattr(window, "_confirm_bulk_operation", confirm)

        panel.stage_all_button.click()

        wait_until(qt_app, lambda: panel.changes == staged)
        assert len(confirmations) == 1
        operation, files, conflicts = confirmations[0]
        assert operation == "stage"
        assert {change.path for change in files} == {
            "modified.txt",
            "новый файл.txt",
        }
        assert [change.path for change in conflicts] == ["conflict.txt"]
        assert changes_service.stage_all_requests == 1
        # Добавлять больше нечего: остались только staged-файлы и конфликт.
        assert not panel.stage_all_button.isEnabled()
    finally:
        window.close()


def test_unstage_all_cancel_does_not_run_git(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes = (
        ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),
    )
    changes_service = FakeChangesService(changes)

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == changes)
        monkeypatch.setattr(
            window, "_confirm_bulk_operation", lambda *args: False
        )

        panel.unstage_all_button.click()

        assert changes_service.unstage_all_requests == 0
        assert panel.changes == changes
    finally:
        window.close()


def test_stage_operation_failure_is_reported_and_status_is_refreshed(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    error = GitCommandError(128, command=("git", "add"), stderr="fatal")
    changes_service = FakeChangesService((changed,), operation_error=error)

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    shown: list[tuple[str, BaseException]] = []
    try:
        panel = window.workspace_page.changes_panel
        monkeypatch.setattr(
            window, "_show_error", lambda title, exc: shown.append((title, exc))
        )
        wait_until(qt_app, lambda: panel.changes == (changed,))
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        assert window.diff_overlay.isHidden()

        panel.stage_button.click()

        wait_until(qt_app, lambda: bool(shown))
        assert shown[0][0] == "Не удалось добавить файл в индекс"
        assert shown[0][1] is error
        assert window.diff_overlay.isHidden()
        assert not panel.is_busy
    finally:
        window.close()


# --- Discard Changes через главное окно ---


def test_discard_multiple_selected_files_confirms_whole_selection(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ChangedFile(path="first.txt", unstaged_change=FileChangeType.MODIFIED)
    second = ChangedFile(path="second.txt", unstaged_change=FileChangeType.MODIFIED)
    changes_service = FakeChangesService((first, second))
    changes_service.after_discard = ()

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == (first, second))
        tree = panel.unstaged_tree
        tree.setCurrentItem(tree.topLevelItem(0))
        tree.topLevelItem(1).setSelected(True)
        confirmations: list[tuple[tuple[ChangedFile, ...], bool]] = []

        def confirm(changed_files, *, has_head):
            confirmations.append((changed_files, has_head))
            return True

        monkeypatch.setattr(window, "_confirm_discard", confirm)

        panel.discard_button.click()

        wait_until(qt_app, lambda: panel.is_clean)
        assert confirmations == [((first, second), True)]
        assert changes_service.discard_requests == [first, second]
        assert window._changes_operation is None
    finally:
        window.close()


def test_discard_tracked_file_confirms_warns_and_refreshes(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    other = ChangedFile(path="other.txt", unstaged_change=FileChangeType.MODIFIED)
    diff = Diff(path="file.txt", text="@@ -1 +1 @@\n-old\n+new\n")
    changes_service = FakeChangesService((changed, other), diff)
    changes_service.after_discard = (other,)

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == (changed, other))
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        panel.diff_button.click()
        wait_until(qt_app, lambda: not window.diff_overlay.isHidden())

        confirmations: list[tuple[tuple[ChangedFile, ...], bool]] = []

        def confirm(changed_files, *, has_head):
            confirmations.append((changed_files, has_head))
            return True

        monkeypatch.setattr(window, "_confirm_discard", confirm)

        panel.discard_button.click()

        wait_until(qt_app, lambda: panel.changes == (other,))
        # Подтверждение показано до запуска Git, для репозитория с HEAD.
        assert confirmations == [((changed,), True)]
        assert changes_service.discard_requests == [changed]
        # Открытый diff относился к старому содержимому файла.
        assert window.diff_overlay.isHidden()
        assert window._changes_operation is None
        assert panel.selected_file is None
        assert not panel.is_busy
    finally:
        window.close()


def test_discard_cancel_does_not_run_git(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    changes_service = FakeChangesService((changed,))

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == (changed,))
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        monkeypatch.setattr(window, "_confirm_discard", lambda *args, **kwargs: False)

        panel.discard_button.click()

        assert changes_service.discard_requests == []
        assert panel.changes == (changed,)
        assert panel.selected_file == changed
    finally:
        window.close()


def test_discard_untracked_file_uses_separate_confirmation(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    untracked = ChangedFile(path="untracked.txt", is_untracked=True)
    changes_service = FakeChangesService((untracked,))
    changes_service.after_discard = ()

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    try:
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == (untracked,))
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
        confirmations: list[tuple[tuple[ChangedFile, ...], bool]] = []

        def confirm(changed_files, *, has_head):
            confirmations.append((changed_files, has_head))
            return True

        monkeypatch.setattr(window, "_confirm_discard", confirm)

        panel.discard_button.click()

        wait_until(qt_app, lambda: panel.is_clean)
        # Для untracked готовится отдельное подтверждение удаления самого файла.
        assert confirmations == [((untracked,), True)]
        assert changes_service.discard_requests == [untracked]
    finally:
        window.close()


def test_discard_operation_failure_is_reported_and_status_is_refreshed(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    error = GitCommandError(128, command=("git", "restore"), stderr="fatal")
    changes_service = FakeChangesService((changed,), operation_error=error)

    window, _ = open_workspace_with_changes(
        qt_app, tmp_path, monkeypatch, changes_service
    )
    shown: list[tuple[str, BaseException]] = []
    try:
        panel = window.workspace_page.changes_panel
        monkeypatch.setattr(
            window, "_show_error", lambda title, exc: shown.append((title, exc))
        )
        monkeypatch.setattr(window, "_confirm_discard", lambda *args, **kwargs: True)
        wait_until(qt_app, lambda: panel.changes == (changed,))
        panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))

        panel.discard_button.click()

        wait_until(qt_app, lambda: bool(shown))
        assert shown[0][0] == "Не удалось отменить изменения файла"
        assert shown[0][1] is error
        assert window.diff_overlay.isHidden()
        assert not panel.is_busy
        assert window._changes_operation is None
    finally:
        window.close()


# --- создание коммита через главное окно ---


def test_commit_success_clears_message_and_reloads_history_and_changes(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = (
        ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),
    )
    changes_service = FakeChangesService(staged)
    commit_service = FakeCommitService()
    commit = make_commit("only")
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
        commit_service=commit_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    shown: list[tuple[str, BaseException]] = []
    try:
        monkeypatch.setattr(
            window, "_show_error", lambda title, exc, **kwargs: shown.append((title, exc))
        )
        window.start_screen.open_button.click()
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == staged)

        panel.commit_button.click()
        wait_until(qt_app, lambda: not window.commit_overlay.isHidden())
        assert "Введите сообщение" in window.commit_overlay.hint_label.text()
        window.commit_overlay.message_edit.setPlainText("Новый коммит")
        assert "Staged (1)" in window.commit_overlay.hint_label.text()
        # После коммита индекс чист: новый статус придёт при повторной загрузке.
        changes_service.changes = ()
        requests_before = changes_service.status_requests
        history_before = history.requests
        window.commit_overlay.commit_button.click()

        wait_until(qt_app, lambda: commit_service.requests == ["Новый коммит"])
        wait_until(qt_app, lambda: window.commit_overlay.isHidden())
        wait_until(qt_app, lambda: window.commit_overlay.message == "")
        wait_until(qt_app, lambda: panel.changes == ())
        wait_until(qt_app, lambda: history.requests == history_before + 1)
        wait_until(
            qt_app, lambda: changes_service.status_requests > requests_before
        )
        wait_until(qt_app, lambda: panel.is_clean)

        assert shown == []
        assert panel.commit_button.isEnabled() is False
        assert not panel.is_busy
        assert panel.is_clean
    finally:
        window.close()


def test_commit_failure_shows_error_details_and_keeps_message(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = (
        ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),
    )
    error = GitCommandError(
        128,
        command=("git", "commit", "-F", "-"),
        stderr="Author identity unknown\nfatal: unable to auto-detect email address\n",
    )
    changes_service = FakeChangesService(staged)
    commit_service = FakeCommitService(error=error)
    commit = make_commit("only")
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
        commit_service=commit_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    shown: list[tuple[str, BaseException, dict[str, object]]] = []
    try:
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, exc, **kwargs: shown.append((title, exc, kwargs)),
        )
        window.start_screen.open_button.click()
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == staged)
        panel.commit_button.click()
        wait_until(qt_app, lambda: not window.commit_overlay.isHidden())
        window.commit_overlay.message_edit.setPlainText("Останется в окне")
        history_before = history.requests

        window.commit_overlay.commit_button.click()

        wait_until(qt_app, lambda: bool(shown))
        wait_until(qt_app, lambda: panel.staged_files == staged)
        wait_until(qt_app, lambda: not panel.is_busy)
        title, shown_error, kwargs = shown[0]
        assert title == "Не удалось создать коммит"
        assert shown_error is error
        assert "user.name" in kwargs["message"]
        # Окно не закрывается при ошибке: сообщение можно исправить и повторить.
        assert not window.commit_overlay.isHidden()
        assert window.commit_overlay.message == "Останется в окне"
        assert window.commit_overlay.commit_button.isEnabled()
        assert panel.staged_files == staged
        assert history.requests == history_before
    finally:
        window.close()


def test_cancel_commit_overlay_does_not_start_commit(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staged = (
        ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),
    )
    changes_service = FakeChangesService(staged)
    commit_service = FakeCommitService()
    commit = make_commit("only")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
        commit_service=commit_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    try:
        window.start_screen.open_button.click()
        panel = window.workspace_page.changes_panel
        wait_until(qt_app, lambda: panel.changes == staged)
        panel.commit_button.click()
        wait_until(qt_app, lambda: not window.commit_overlay.isHidden())
        window.commit_overlay.message_edit.setPlainText("Не отправлять")

        window.commit_overlay.cancel_button.click()

        assert window.commit_overlay.isHidden()
        assert window.commit_overlay.message == ""
        assert commit_service.requests == []
        assert panel.changes == staged
    finally:
        window.close()


# --- ошибки и пустой репозиторий ---


def test_open_failure_shows_russian_error_and_stays_on_start_screen(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = NotAGitRepositoryError(
        "Path is not inside a Git repository", path=tmp_path
    )
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None),
        open_error=error,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    shown: list[tuple[str, BaseException]] = []

    with opened_window(controller) as window:
        suggestion_paths: list[Path] = []

        def capture(title, exc, **kwargs):
            shown.append((title, exc))
            suggestion_paths.append(kwargs.get("init_suggestion_path"))

        monkeypatch.setattr(window, "_show_error", capture)
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: bool(shown))

        title, shown_error = shown[0]
        assert title == "Не удалось открыть репозиторий"
        assert shown_error is error
        assert "нет Git-репозитория" in user_message(shown_error)
        assert suggestion_paths == [tmp_path]
        assert window.stack.currentWidget() is window.start_screen
        assert window.start_screen.open_button.isEnabled()


def test_create_repository_button_opens_created_repository(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "новый проект"
    created = Repository(
        path=target, name=target.name, current_branch="master", head_commit=None
    )
    controller, _ = build_controller(repository=created)
    patch_folder_dialog(monkeypatch, target)

    with opened_window(controller) as window:
        window.start_screen.create_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        service = controller._repository_service  # type: ignore[attr-defined]
        assert service.init_requests == [(str(target), False)]
        assert controller.repository is created
        assert window.stack.currentWidget() is window.workspace_page
        assert window.workspace_page.graph_view.is_empty
        assert str(target) in window.start_screen.recent_repositories
        assert window.start_screen.create_button.isEnabled()
        assert "Репозиторий создан" in window.statusBar().currentMessage()


def test_create_repository_cancel_confirmation_keeps_start_screen(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "existing"
    confirmation = InitConfirmationRequiredError(
        path=target, reason=INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY
    )
    controller, _ = build_controller(
        repository=make_repository(target, head_commit=None),
        init_confirmation_error=confirmation,
    )
    patch_folder_dialog(monkeypatch, target)
    monkeypatch.setattr(
        QMessageBox, "exec", lambda box: QMessageBox.StandardButton.No
    )

    with opened_window(controller) as window:
        window.start_screen.create_button.click()
        wait_until(
            qt_app,
            lambda: "отменено" in window.statusBar().currentMessage(),
        )

        service = controller._repository_service  # type: ignore[attr-defined]
        assert service.init_requests == [(str(target), False)]
        assert controller.repository is None
        assert window.stack.currentWidget() is window.start_screen
        assert window.workspace_page.workspace_data is None
        assert window.start_screen.create_button.isEnabled()


def test_create_repository_confirmation_retries_and_opens(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "existing"
    created = Repository(
        path=target, name=target.name, current_branch="master", head_commit=None
    )
    confirmation = InitConfirmationRequiredError(
        path=target, reason=INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY
    )
    controller, _ = build_controller(
        repository=created, init_confirmation_error=confirmation
    )
    patch_folder_dialog(monkeypatch, target)
    shown_paths: list[str] = []

    def confirm(box: QMessageBox) -> int:
        shown_paths.append(box.text())
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", confirm)

    with opened_window(controller) as window:
        window.start_screen.create_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        service = controller._repository_service  # type: ignore[attr-defined]
        assert service.init_requests == [(str(target), False), (str(target), True)]
        assert controller.repository is created
        assert window.stack.currentWidget() is window.workspace_page
        # В подтверждении показан полный путь (FR-REPO-08, ТЗ 24.1 п. 6).
        assert shown_paths and str(target) in shown_paths[0]


def test_create_repository_failure_shows_russian_error(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "partial"
    error = InitFailedError("init failed", path=target, partial=True)
    controller, _ = build_controller(
        repository=make_repository(target, head_commit=None),
        init_error=error,
    )
    patch_folder_dialog(monkeypatch, target)
    shown: list[tuple[str, BaseException]] = []

    with opened_window(controller) as window:
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, exc, **kwargs: shown.append((title, exc)),
        )
        window.start_screen.create_button.click()
        wait_until(qt_app, lambda: bool(shown))

        title, shown_error = shown[0]
        assert title == "Не удалось создать Git-репозиторий"
        assert shown_error is error
        assert "Git не смог создать репозиторий" in user_message(shown_error)
        assert str(target) in user_message(shown_error)
        assert window.stack.currentWidget() is window.start_screen
        assert window.start_screen.create_button.isEnabled()


def test_create_repository_permission_error_shows_russian_message(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "locked"
    error = InitPermissionDeniedError("permission denied", path=target)
    controller, _ = build_controller(
        repository=make_repository(target, head_commit=None),
        init_error=error,
    )
    patch_folder_dialog(monkeypatch, target)
    shown: list[tuple[str, BaseException]] = []

    with opened_window(controller) as window:
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, exc, **kwargs: shown.append((title, exc)),
        )
        window.start_screen.create_button.click()
        wait_until(qt_app, lambda: bool(shown))

        assert shown[0][1] is error
        assert "нет прав на запись" in user_message(shown[0][1])
        assert window.stack.currentWidget() is window.start_screen


def test_open_plain_folder_offers_create_repository_here(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = tmp_path / "plain"
    created = Repository(
        path=plain, name=plain.name, current_branch="master", head_commit=None
    )
    controller, _ = build_controller(
        repository=created,
        open_error=NotAGitRepositoryError(
            "Path is not inside a Git repository", path=plain
        ),
    )
    patch_folder_dialog(monkeypatch, plain)

    def click_create(box: QMessageBox) -> int:
        for button in box.buttons():
            if button.objectName() == "create_repository_here_button":
                button.click()
                break
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "exec", click_create)

    with opened_window(controller) as window:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        service = controller._repository_service  # type: ignore[attr-defined]
        assert service.init_requests == [(str(plain), False)]
        assert controller.repository is created
        assert window.stack.currentWidget() is window.workspace_page


def test_empty_repository_shows_empty_graph_and_explanation(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None),
        commits=(),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=None,
            ),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller) as window:
        wait_until(
            qt_app,
            lambda: "поддерживается" in window.start_screen.git_status_label.text(),
        )
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )

        assert window.workspace_page.graph_view.is_empty
        assert window.workspace_page.details_panel.current_commit is None
        assert "нет коммитов" in window.workspace_page.details_panel.placeholder_text
        assert "Ветка: main (коммитов нет)" == (
            window.workspace_page.top_bar.branch_label.text()
        )
        assert "нет коммитов" in window.statusBar().currentMessage()


def test_history_failure_is_reported_without_closing_workspace(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = GitCommandError(128, command=("git", "log"), stderr="fatal: bad object")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit="a" * 40),
        history_error=error,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    shown: list[tuple[str, BaseException]] = []

    with opened_window(controller) as window:
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, exc: shown.append((title, exc)),
        )
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: bool(shown))

        assert shown[0][0] == "Не удалось загрузить историю"
        assert shown[0][1] is error
        assert window.stack.currentWidget() is window.workspace_page
        assert window.workspace_page.graph_view.is_empty
        assert window.workspace_page.top_bar.refresh_button.isEnabled()


def test_close_repository_returns_to_start_screen(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("only")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller) as window:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None,
        )
        window.workspace_page.graph_view.commit_selected.emit(commit.hash)
        assert window.selected_commit_hash == commit.hash

        window.workspace_page.top_bar.close_button.click()

        assert window.stack.currentWidget() is window.start_screen
        assert window.selected_commit_hash is None
        assert window.workspace_page.graph_view.is_empty
        assert window.workspace_page.details_panel.current_commit is None
        assert window.workspace_page.branches_panel.tree.topLevelItemCount() == 0
        assert window.windowTitle() == "Git Visualizer"
        assert controller.repository is None
        assert "Репозиторий закрыт" in window.statusBar().currentMessage()


def test_entry_point_is_callable() -> None:
    assert callable(main)


# --- сетевые операции через главное окно ---


def open_workspace_with_remote(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    remote_service: FakeRemoteService,
    *,
    upstream: str | None = "origin/main",
) -> MainWindow:
    commit = make_commit("only")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=commit.hash,
                upstream=upstream,
            ),
            Branch(
                name="origin/main",
                is_remote=True,
                is_current=False,
                commit_hash=commit.hash,
            ),
        ),
        remotes=(Remote(name="origin", fetch_url="https://example.com/r.git"),),
        remote_service=remote_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window


def test_fetch_shows_progress_and_result(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    gate = threading.Event()
    remote_service = FakeRemoteService(gate=gate, started=started)
    window = open_workspace_with_remote(
        qt_app, tmp_path, monkeypatch, remote_service
    )
    shown: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(window, "_show_error", lambda title, exc: shown.append((title, exc)))
    try:
        bar = window.workspace_page.top_bar
        bar.fetch_button.click()
        wait_until(qt_app, started.is_set)

        assert remote_service.fetch_requests == ["origin"]
        assert not bar.fetch_button.isEnabled()
        assert not bar.pull_button.isEnabled()
        assert "получение изменений" in bar.remote_status_label.toolTip()
        assert bar.remote_status_label.text() == "Fetch…"
        assert "Fetch" in window.statusBar().currentMessage()

        gate.set()
        wait_until(
            qt_app,
            lambda: "выполнен" in bar.remote_status_label.text(),
        )
        assert bar.remote_status_label.text() == "Fetch выполнен"
        assert "Fetch «origin»: выполнено." in bar.remote_status_label.toolTip()
        assert bar.fetch_button.isEnabled()
        assert shown == []
    finally:
        gate.set()
        window.close()


def test_pull_uses_upstream_and_reports_result(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote_service = FakeRemoteService()
    window = open_workspace_with_remote(
        qt_app, tmp_path, monkeypatch, remote_service
    )
    try:
        window.workspace_page.top_bar.pull_button.click()
        wait_until(qt_app, lambda: remote_service.pull_requests == 1)
        wait_until(
            qt_app,
            lambda: "уже актуально" in window.workspace_page.top_bar.remote_status_label.text(),
        )
        assert (
            "Pull «main»"
            in window.workspace_page.top_bar.remote_status_label.toolTip()
        )
    finally:
        window.close()


def test_push_uses_upstream_and_reports_result(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote_service = FakeRemoteService()
    window = open_workspace_with_remote(
        qt_app, tmp_path, monkeypatch, remote_service
    )
    try:
        window.workspace_page.top_bar.push_button.click()
        wait_until(qt_app, lambda: remote_service.push_requests == 1)
        wait_until(
            qt_app,
            lambda: "Push выполнен"
            in window.workspace_page.top_bar.remote_status_label.text(),
        )
        assert (
            "Push «main»"
            in window.workspace_page.top_bar.remote_status_label.toolTip()
        )
        assert remote_service.initial_push_requests == []
    finally:
        window.close()


def test_push_without_upstream_offers_explicit_initial_push(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote_service = FakeRemoteService()
    window = open_workspace_with_remote(
        qt_app, tmp_path, monkeypatch, remote_service, upstream=None
    )
    confirmations: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window,
        "_confirm_initial_push",
        lambda branch, remote: confirmations.append((branch, remote)) or True,
    )
    try:
        window.workspace_page.top_bar.push_button.click()
        wait_until(qt_app, lambda: remote_service.initial_push_requests == ["origin"])
        wait_until(
            qt_app,
            lambda: "Push выполнен"
            in window.workspace_page.top_bar.remote_status_label.text(),
        )
        assert (
            "Upstream: origin/main"
            in window.workspace_page.top_bar.remote_status_label.toolTip()
        )
        assert confirmations == [("main", "origin")]
        assert remote_service.push_requests == 0
    finally:
        window.close()


def test_push_without_upstream_cancel_does_not_run_git(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote_service = FakeRemoteService()
    window = open_workspace_with_remote(
        qt_app, tmp_path, monkeypatch, remote_service, upstream=None
    )
    monkeypatch.setattr(window, "_confirm_initial_push", lambda *args: False)
    try:
        window.workspace_page.top_bar.push_button.click()
        qt_app.processEvents()
        assert remote_service.initial_push_requests == []
        assert remote_service.push_requests == 0
    finally:
        window.close()


def test_pull_without_upstream_shows_notice_and_runs_nothing(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote_service = FakeRemoteService()
    window = open_workspace_with_remote(
        qt_app, tmp_path, monkeypatch, remote_service, upstream=None
    )
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window, "_show_notice", lambda title, message: notices.append((title, message))
    )
    try:
        window.workspace_page.top_bar.pull_button.click()
        qt_app.processEvents()
        assert notices
        assert notices[0][0] == "Pull невозможен"
        assert "upstream" in notices[0][1]
        assert remote_service.pull_requests == 0
        assert (
            "upstream"
            in window.workspace_page.top_bar.remote_status_label.toolTip()
        )
        assert (
            window.workspace_page.top_bar.remote_status_label.text()
            == "Pull невозможен"
        )
    finally:
        window.close()


def test_network_failure_is_reported_and_ui_is_not_busy(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = GitCommandError(
        128,
        command=("git", "fetch", "origin"),
        stderr="fatal: unable to access 'https://example.com/r.git/': "
        "Could not resolve host: example.com\n",
    )
    remote_service = FakeRemoteService(error=error)
    window = open_workspace_with_remote(
        qt_app, tmp_path, monkeypatch, remote_service
    )
    shown: list[tuple[str, BaseException]] = []
    reloaded: list[object] = []
    window.controller.repository_loaded.connect(reloaded.append)
    monkeypatch.setattr(
        window,
        "_show_error",
        lambda title, exc, **kwargs: shown.append((title, exc)),
    )
    try:
        window.workspace_page.top_bar.fetch_button.click()
        wait_until(qt_app, lambda: bool(shown))
        assert shown[0][0] == "Не удалось выполнить Fetch"
        assert shown[0][1] is error
        assert "Сетевая ошибка" in window.workspace_page.top_bar.remote_status_label.toolTip()
        # После ошибки контроллер перечитывает состояние Git и снимает блокировку.
        wait_until(qt_app, lambda: bool(reloaded))
        wait_until(qt_app, lambda: not window.workspace_page.top_bar.is_busy)
    finally:
        window.close()


# --- Git Identity через главное окно ---


def open_workspace_with_identity(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    identity_service: FakeIdentityService,
) -> MainWindow:
    commit = make_commit("only")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        identity_service=identity_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window


def test_identity_dialog_shows_scopes_and_missing_values(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_service = FakeIdentityService(
        identity_value=identity(
            global_name="Global",
            global_email="global@example.com",
            effective_name="Global",
            effective_email="global@example.com",
        )
    )
    window = open_workspace_with_identity(
        qt_app, tmp_path, monkeypatch, identity_service
    )
    try:
        window.workspace_page.top_bar.identity_settings_button.click()
        dialog = window._identity_dialog
        assert dialog is not None
        wait_until(
            qt_app,
            lambda: dialog.identity is not None and not dialog.is_busy,
        )

        assert identity_service.read_requests == 1
        assert dialog.local_name_edit.placeholderText() == "Не задано"
        assert dialog.local_email_edit.placeholderText() == "Не задано"
        assert dialog.global_name_edit.text() == "Global"
        assert dialog.global_email_edit.text() == "global@example.com"
        assert dialog.effective_name_edit.text() == "Global"
        assert dialog.effective_name_edit.isReadOnly()
        assert dialog.effective_email_edit.isReadOnly()
    finally:
        window.close()


def test_identity_local_save_updates_dialog(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_service = FakeIdentityService()
    window = open_workspace_with_identity(
        qt_app, tmp_path, monkeypatch, identity_service
    )
    try:
        window.workspace_page.top_bar.identity_settings_button.click()
        dialog = window._identity_dialog
        assert dialog is not None
        wait_until(qt_app, lambda: dialog.identity is not None and not dialog.is_busy)
        dialog.local_name_edit.setText("Local Name")
        dialog.local_email_edit.setText("local@example.com")

        dialog.local_save_button.click()
        wait_until(
            qt_app,
            lambda: identity_service.updates
            and not dialog.is_busy,
        )

        assert identity_service.updates == [
            (IdentityScope.LOCAL, "Local Name", "local@example.com")
        ]
        assert dialog.local_name_edit.text() == "Local Name"
        assert dialog.effective_name_edit.text() == "Local Name"
        assert "Local Git Identity сохранён" in dialog.status_label.text()
        assert "Local Git Identity сохранён" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_identity_global_save_requires_confirmation(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_service = FakeIdentityService()
    window = open_workspace_with_identity(
        qt_app, tmp_path, monkeypatch, identity_service
    )
    try:
        window.workspace_page.top_bar.identity_settings_button.click()
        dialog = window._identity_dialog
        assert dialog is not None
        wait_until(qt_app, lambda: dialog.identity is not None and not dialog.is_busy)
        dialog.global_name_edit.setText("New Global")
        dialog.global_email_edit.setText("new-global@example.com")

        monkeypatch.setattr(
            IdentityDialog, "_confirm_global_save", lambda self: False
        )
        dialog.global_save_button.click()
        qt_app.processEvents()
        assert identity_service.updates == []

        monkeypatch.setattr(
            IdentityDialog, "_confirm_global_save", lambda self: True
        )
        dialog.global_save_button.click()
        wait_until(
            qt_app,
            lambda: bool(identity_service.updates) and not dialog.is_busy,
        )

        assert identity_service.updates == [
            (IdentityScope.GLOBAL, "New Global", "new-global@example.com")
        ]
        assert "Global Git Identity сохранён" in dialog.status_label.text()
    finally:
        window.close()


def test_identity_partial_write_shows_partial_success_and_fresh_values(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fresh = identity(
        local_name="New Name",
        local_email="old@example.com",
        global_name="Global",
        global_email="global@example.com",
        effective_name="New Name",
        effective_email="old@example.com",
    )
    error = IdentityWriteError(
        "write failed",
        scope=IdentityScope.LOCAL,
        saved_fields=(IdentityField.NAME,),
        failed_field=IdentityField.EMAIL,
        identity=fresh,
    )
    identity_service = FakeIdentityService(update_error=error)
    window = open_workspace_with_identity(
        qt_app, tmp_path, monkeypatch, identity_service
    )
    shown: list[tuple[str, BaseException, str | None]] = []
    monkeypatch.setattr(
        window,
        "_show_error",
        lambda title, exc, message=None: shown.append((title, exc, message)),
    )
    try:
        window.workspace_page.top_bar.identity_settings_button.click()
        dialog = window._identity_dialog
        assert dialog is not None
        wait_until(qt_app, lambda: dialog.identity is not None and not dialog.is_busy)
        dialog.local_name_edit.setText("New Name")
        dialog.local_email_edit.setText("new@example.com")

        dialog.local_save_button.click()
        wait_until(qt_app, lambda: bool(shown))

        assert shown[0][0] == "Не удалось сохранить Git Identity"
        assert shown[0][1] is error
        assert "Частичный успех" in dialog.status_label.text()
        # Значения перечитаны сервисом: имя новое, email прежний.
        assert dialog.local_name_edit.text() == "New Name"
        assert dialog.local_email_edit.text() == "old@example.com"
        assert dialog.effective_name_edit.text() == "New Name"
    finally:
        window.close()


def test_identity_dialog_closes_with_repository(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity_service = FakeIdentityService()
    window = open_workspace_with_identity(
        qt_app, tmp_path, monkeypatch, identity_service
    )
    try:
        window.workspace_page.top_bar.identity_settings_button.click()
        dialog = window._identity_dialog
        assert dialog is not None
        wait_until(qt_app, lambda: dialog.identity is not None and not dialog.is_busy)

        window.workspace_page.top_bar.close_button.click()

        assert window._identity_dialog is None
        assert not dialog.isVisible()
    finally:
        window.close()


# --- локальные настройки: недавние репозитории, окно, панели, лимит ---


def test_recent_repository_is_shown_and_reopened(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_path = tmp_path / "recent-repo"
    repo_path.mkdir()
    commit = make_commit("head")
    controller, _ = build_controller(
        repository=make_repository(repo_path, head_commit=commit.hash),
        commits=(commit,),
    )
    app_settings.add_recent_repository(str(repo_path))
    app_settings.sync()

    with opened_window(controller, app_settings) as window:
        screen = window.start_screen
        assert screen.recent_repositories == (str(repo_path),)
        assert not screen.recent_section.isHidden()

        screen.recent_list.itemActivated.emit(screen.recent_list.item(0))

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.stack.currentWidget() is window.workspace_page,
        )
        assert controller.repository is not None
        assert controller.repository.path == repo_path
        assert app_settings.recent_repositories() == (str(repo_path),)


def test_missing_recent_repository_is_removed_without_crash(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "moved-repo"
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None)
    )
    app_settings.add_recent_repository(str(missing))
    app_settings.sync()

    with opened_window(controller, app_settings) as window:
        notices: list[tuple[str, str]] = []
        monkeypatch.setattr(
            window,
            "_show_notice",
            lambda title, message: notices.append((title, message)),
        )

        window.start_screen.recent_list.itemActivated.emit(
            window.start_screen.recent_list.item(0)
        )

        assert notices and notices[0][0] == "Репозиторий недоступен"
        assert str(missing) in notices[0][1]
        assert controller.repository is None
        assert window.stack.currentWidget() is window.start_screen
        # Перемещённый путь убран из настроек и из списка на стартовом экране.
        assert app_settings.recent_repositories() == ()
        assert window.start_screen.recent_repositories == ()
        assert window.start_screen.recent_section.isHidden()


def test_opened_repository_becomes_the_first_recent(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("head")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    app_settings.set_recent_repositories(["C:/old-place"])
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)

        assert app_settings.recent_repositories() == (str(tmp_path), "C:/old-place")
        assert window.start_screen.recent_repositories == (
            str(tmp_path),
            "C:/old-place",
        )


def test_window_panel_graph_position_and_history_settings_survive_restart(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("head")
    patch_folder_dialog(monkeypatch, tmp_path)
    first_controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    first_settings = make_settings(tmp_path)
    first_settings.set_history_limit(700)
    first_settings.sync()
    window = MainWindow(first_controller, first_settings)
    try:
        window.resize(750, 540)  # fits the offscreen platform's 800x800 virtual screen on restore
        window.show()
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
        qt_app.processEvents()
        window.workspace_page.set_mode('changes')
        window.workspace_page.changes_panel.columns.setSizes([300, 620])
        window.workspace_page.set_mode('history')
        window.workspace_page.graph_view.restore_view_state(
            GraphViewState(zoom=0.7, center_x=48.0, center_y=24.0)
        )
        qt_app.processEvents()

        expected_size = window.size()
        workspace = window.workspace_page
        expected_columns = workspace.changes_panel.columns.sizes()
        expected_view = workspace.graph_view.view_state()
        assert expected_view is not None
    finally:
        window.close()

    # Второй запуск: новые объекты читают тот же файл настроек.
    second_controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    second_settings = make_settings(tmp_path)
    window = MainWindow(second_controller, second_settings)
    try:
        window.show()
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
        qt_app.processEvents()

        assert window.size() == QSize(expected_size)
        window.workspace_page.set_mode('changes')
        assert window.workspace_page.changes_panel.columns.sizes() == expected_columns
        window.workspace_page.set_mode('history')
        restored_view = window.workspace_page.graph_view.view_state()
        assert restored_view is not None
        assert abs(restored_view.zoom - expected_view.zoom) < 1e-9
        assert abs(restored_view.center_x - expected_view.center_x) < 1e-6
        assert abs(restored_view.center_y - expected_view.center_y) < 1e-6
        # Восстановленное положение сохраняется и в самом файле настроек.
        assert second_settings.graph_view_state(str(tmp_path)) == expected_view
        # Лимит истории применился к открытию репозитория во втором запуске.
        assert history.limits == [700]
    finally:
        window.close()


def test_history_limit_from_settings_is_applied_to_open(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("head")
    app_settings.set_history_limit(800)
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)

        assert history.limits == [800]


def test_applying_history_limit_saves_it_and_updates_controller(
    qt_app, tmp_path: Path, app_settings
) -> None:
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None)
    )

    with opened_window(controller, app_settings) as window:
        window._apply_history_limit(1200)

        assert controller.history_limit == 1200
        assert app_settings.history_limit() == 1200
        assert make_settings(tmp_path).history_limit() == 1200


def test_optional_status_bar_keeps_important_messages(qt_app) -> None:
    from git_visualizer.presentation.widgets.workspace_status_bar import WorkspaceStatusBar

    bar = WorkspaceStatusBar(None)
    try:
        bar.set_workspace_visible(True)
        bar.showMessage("Routine")
        assert bar.isHidden() and bar.currentMessage() == "Routine"
        bar.show_important_message("Important")
        assert not bar.isHidden()
        bar.showMessage("Updated")
        assert bar.isHidden()
        bar.set_routine_visible(True)
        assert not bar.isHidden() and bar.currentMessage() == "Updated"
        bar.set_workspace_visible(False)
        assert bar.isHidden()
        bar.set_workspace_visible(True)
        assert not bar.isHidden()
        bar.clearMessage()
        assert bar.isHidden()
    finally:
        bar.close()


def test_settings_dialog_returns_selected_history_limit(qt_app) -> None:
    dialog = SettingsDialog(history_limit=3000)
    try:
        assert dialog.history_limit() == 3000

        dialog.history_limit_spin.setValue(500)
        dialog.accept()

        assert dialog.history_limit() == 500
    finally:
        dialog.close()


def test_graph_position_survives_history_refresh(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("head")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)

        graph = window.workspace_page.graph_view
        graph.restore_view_state(
            GraphViewState(zoom=0.7, center_x=48.0, center_y=24.0)
        )
        expected = graph.view_state()
        assert expected is not None
        reloaded: list[object] = []
        controller.repository_loaded.connect(reloaded.append)

        window.workspace_page.refresh_requested.emit()
        wait_until(qt_app, lambda: bool(reloaded))
        qt_app.processEvents()

        current = graph.view_state()
        assert current is not None
        assert abs(current.zoom - expected.zoom) < 1e-9
        assert abs(current.center_x - expected.center_x) < 1e-6
        assert abs(current.center_y - expected.center_y) < 1e-6


def test_closing_on_start_screen_keeps_saved_graph_position(
    qt_app, tmp_path: Path, app_settings
) -> None:
    saved = GraphViewState(zoom=0.8, center_x=20.0, center_y=-10.0)
    app_settings.add_recent_repository(str(tmp_path))
    app_settings.set_graph_view_state(str(tmp_path), saved)
    app_settings.sync()
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None)
    )

    with opened_window(controller, app_settings) as window:
        assert window.workspace_page.graph_view.view_state() is None

    # Графа не было: сохранённое положение не затёрто пустым значением.
    assert make_settings(tmp_path).graph_view_state(str(tmp_path)) == saved


def test_legacy_zoom_only_settings_restore_zoom_on_open(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Настройки прежней версии хранили только масштаб — он не должен теряться."""
    commit = make_commit("head")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    storage = QSettings(
        str(tmp_path / "git-visualizer-settings.ini"),
        QSettings.Format.IniFormat,
    )
    storage.setValue("recent/repositories", [str(tmp_path)])
    storage.setValue("graph/zoom", 0.75)
    storage.sync()
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, AppSettings(storage)) as window:
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
        qt_app.processEvents()

        assert abs(window.workspace_page.graph_view.zoom_factor - 0.75) < 1e-6

    # После закрытия сохраняется уже полное положение — с центром.
    saved = make_settings(tmp_path).graph_view_state(str(tmp_path))
    assert saved is not None
    assert saved.center_x is not None
    assert saved.center_y is not None


def test_graph_position_is_saved_when_repository_is_closed(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = make_commit("head")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        window.start_screen.open_button.click()
        wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)

        graph = window.workspace_page.graph_view
        graph.restore_view_state(
            GraphViewState(zoom=0.7, center_x=48.0, center_y=24.0)
        )
        expected = graph.view_state()
        assert expected is not None

        window.workspace_page.top_bar.close_button.click()
        wait_until(
            qt_app,
            lambda: window.stack.currentWidget() is window.start_screen,
        )

    # Выход из приложения уже на стартовом экране не должен терять положение.
    saved = make_settings(tmp_path).graph_view_state(str(tmp_path))
    assert saved is not None
    assert abs(saved.zoom - expected.zoom) < 1e-9
    assert saved.center_x == expected.center_x
    assert saved.center_y == expected.center_y


def test_graph_view_settings_are_independent_for_each_repository(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Вид большого и маленького графа хранится отдельно и не переносится."""
    big_path = tmp_path / "big-repo"
    small_path = tmp_path / "small-repo"
    big_path.mkdir()
    small_path.mkdir()
    commit = make_commit("head")
    selected_path = {"value": big_path}
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        lambda *args, **kwargs: str(selected_path["value"]),
    )

    def open_repository(window: MainWindow, path: Path) -> None:
        selected_path["value"] = path
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.workspace_data.repository.path == path,
        )
        qt_app.processEvents()

    def build_window(path: Path) -> MainWindow:
        controller, _ = build_controller(
            repository=make_repository(path, head_commit=commit.hash),
            commits=(commit,),
        )
        window = MainWindow(controller, app_settings)
        window.show()
        return window

    big_view = GraphViewState(zoom=0.2, center_x=120.0, center_y=240.0)
    window = build_window(big_path)
    try:
        open_repository(window, big_path)
        window.workspace_page.graph_view.restore_view_state(big_view)
        saved_big = window.workspace_page.graph_view.view_state()
    finally:
        window.close()

    small_view = GraphViewState(zoom=3.0, center_x=-10.0, center_y=-20.0)
    window = build_window(small_path)
    try:
        open_repository(window, small_path)
        initial = window.workspace_page.graph_view.view_state()
        # В маленьком репозитории нет вида большого графа: граф вписан заново.
        assert initial is not None
        assert abs(initial.zoom - big_view.zoom) > 1e-6
        window.workspace_page.graph_view.restore_view_state(small_view)
        saved_small = window.workspace_page.graph_view.view_state()
    finally:
        window.close()

    # Повторное открытие большого репозитория возвращает именно его вид.
    window = build_window(big_path)
    try:
        open_repository(window, big_path)
        assert_view_state_close(
            window.workspace_page.graph_view.view_state(), saved_big
        )
    finally:
        window.close()

    stored = make_settings(tmp_path)
    assert_view_state_close(stored.graph_view_state(str(big_path)), saved_big)
    assert_view_state_close(stored.graph_view_state(str(small_path)), saved_small)


# --- ограниченная история: уведомление и догрузка (ТЗ FR-HIST-07) ---


def make_linear_history(*labels: str) -> tuple[Commit, ...]:
    """Линейная история от нового к старому: ``labels[0]`` — самый новый коммит."""
    ordered: list[Commit] = []
    for label in reversed(labels):
        parents = (ordered[-1].hash,) if ordered else ()
        ordered.append(make_commit(label, parents=parents))
    return tuple(reversed(ordered))


def wait_for_changes_loaded(
    qt_app, controller: RepositoryController, loaded: list[object]
) -> None:
    """Ждёт фоновой загрузки статуса Changes, чтобы она не затёрла статус-строку.

    ``MainWindow._on_changes_loaded`` пишет в статусную строку свой итог. Подписка
    ``loaded`` создаётся тестом до открытия репозитория.
    """
    wait_until(qt_app, lambda: bool(loaded))


def test_truncated_history_notice_and_load_more(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest, middle, oldest = make_linear_history("a", "b", "c")
    commits = (newest, middle, oldest)
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=newest.hash),
        commits=commits,
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=newest.hash,
            ),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        changes_loaded: list[object] = []
        controller.changes_loaded.connect(changes_loaded.append)
        window.resize(1280, 800)
        window.show()
        # Пользовательская настройка лимита: в истории три коммита, лимит — два.
        window.controller.set_history_limit(2)
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.graph_view.commit_count == 2,
        )

        workspace = window.workspace_page
        notice = workspace.history_notice
        assert not notice.isHidden()
        assert "Показаны последние 2 коммитов" in notice.label.text()
        assert "есть более старая история" in notice.label.text()

        workspace.graph_view.commit_selected.emit(middle.hash)
        view_before = workspace.graph_view.view_state()
        assert view_before is not None

        wait_for_changes_loaded(qt_app, controller, changes_loaded)
        notice.button.click()
        wait_until(qt_app, lambda: workspace.graph_view.commit_count == 3)
        qt_app.processEvents()

        assert notice.isHidden()
        data = workspace.workspace_data
        assert data is not None
        assert data.commits == commits
        assert data.has_more_history is False
        assert history.skips == [0, 2]
        # Выбор коммита и положение графа после догрузки сохранены.
        assert window.selected_commit_hash == middle.hash
        assert workspace.details_panel.current_commit == middle
        restored = workspace.graph_view.view_state()
        assert restored is not None
        assert abs(restored.zoom - view_before.zoom) < 1e-6
        assert "История загружена полностью" in window.statusBar().currentMessage()


def test_complete_history_has_no_truncation_notice(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest, oldest = make_linear_history("a", "b")
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=newest.hash),
        commits=(newest, oldest),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=newest.hash,
            ),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        window.controller.set_history_limit(2)
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.graph_view.commit_count == 2,
        )
        qt_app.processEvents()

        workspace = window.workspace_page
        data = workspace.workspace_data
        assert data is not None
        # Ровно limit коммитов — история полная, предупреждения нет.
        assert data.has_more_history is False
        assert workspace.history_notice.isHidden()
        assert "есть более старая история" not in window.statusBar().currentMessage()


def test_load_more_failure_is_reported_and_history_stays(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest, middle, oldest = make_linear_history("a", "b", "c")
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=newest.hash),
        commits=(newest, middle, oldest),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=newest.hash,
            ),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        changes_loaded: list[object] = []
        controller.changes_loaded.connect(changes_loaded.append)
        window.controller.set_history_limit(2)
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.graph_view.commit_count == 2,
        )
        workspace = window.workspace_page
        errors: list[tuple[str, BaseException]] = []
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, error, *, message=None: errors.append((title, error)),
        )

        error = GitCommandError(128, command=("git", "log"), stderr="fatal")
        history.error = error
        wait_for_changes_loaded(qt_app, controller, changes_loaded)
        workspace.history_notice.button.click()
        wait_until(qt_app, lambda: bool(errors))
        qt_app.processEvents()

        assert errors == [("Не удалось загрузить более старую историю", error)]
        # Загруженная страница остаётся, кнопку можно нажать снова.
        assert workspace.graph_view.commit_count == 2
        assert not workspace.history_notice.isHidden()
        assert workspace.history_notice.button.isEnabled()
        assert "Не удалось загрузить более старую историю" in (
            window.statusBar().currentMessage()
        )


def test_load_more_reports_external_history_change(
    qt_app, tmp_path: Path, app_settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Внешние коммиты сдвинули окно: страница повторяет уже показанное."""
    newest, middle, oldest = make_linear_history("a", "b", "c")
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=newest.hash),
        commits=(newest, middle, oldest),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=newest.hash,
            ),
        ),
    )
    patch_folder_dialog(monkeypatch, tmp_path)

    with opened_window(controller, app_settings) as window:
        changes_loaded: list[object] = []
        controller.changes_loaded.connect(changes_loaded.append)
        window.controller.set_history_limit(2)
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.graph_view.commit_count == 2,
        )
        workspace = window.workspace_page

        # Снаружи появились два коммита: страница skip=2 — это уже показанное.
        external = make_commit("d", parents=(newest.hash,))
        newer = make_commit("e", parents=(external.hash,))
        history.commits = (newer, external, newest, middle, oldest)

        wait_for_changes_loaded(qt_app, controller, changes_loaded)
        workspace.history_notice.button.click()
        wait_until(
            qt_app,
            lambda: "Обновите историю" in window.statusBar().currentMessage(),
        )
        qt_app.processEvents()

        assert workspace.graph_view.commit_count == 2
        assert not workspace.history_notice.isHidden()
        assert workspace.history_notice.button.isEnabled()


# --- закрытие окна во время фоновых операций ---
# Вопрос «Дождаться/Закрыть без ожидания» в тестах отключён фикстурой из
# tests/conftest.py (по умолчанию — «Дождаться»); конкретные тесты ниже
# переопределяют метод на экземпляре окна.


def start_blocking_git_check(qt_app, controller, environment) -> None:
    """Оставляет активную фоновую задачу: проверка Git ждёт ``environment.release``."""
    wait_until(qt_app, lambda: not controller.active_task_names())
    environment.block = True
    controller.check_git_environment()
    wait_until(qt_app, environment.entered.is_set)


def test_describe_active_tasks_uses_russian_labels() -> None:
    assert describe_active_tasks(("remote-fetch",)) == "Fetch"
    assert describe_active_tasks(("remote-push-initial",)) == "первый Push"
    assert describe_active_tasks(("stage-file", "discard-file")) == (
        "добавление файла в индекс, отмена изменений файла"
    )
    assert describe_active_tasks(("unknown-task",)) == "операция Git"
    assert describe_active_tasks(("remote-fetch", "remote-fetch")) == "Fetch"


def test_close_without_active_tasks_does_not_ask(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit="a" * 40)
    )
    window = MainWindow(controller, memory_settings())
    wait_until(qt_app, lambda: not controller.active_task_names())
    asked: list[tuple[str, ...]] = []

    def confirm(tasks: tuple[str, ...]) -> bool:
        asked.append(tasks)
        return True

    monkeypatch.setattr(window, "_confirm_close_with_active_tasks", confirm)

    window.close()

    assert asked == []
    assert not window.isVisible()


def test_close_waits_for_active_task_and_saves_settings_first(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = BlockingEnvironmentService()
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit="a" * 40),
        environment_service=environment,
    )
    settings = memory_settings()
    window = MainWindow(controller, settings)
    start_blocking_git_check(qt_app, controller, environment)

    confirmations: list[tuple[str, ...]] = []

    def confirm(tasks: tuple[str, ...]) -> bool:
        confirmations.append(tasks)
        return True

    monkeypatch.setattr(window, "_confirm_close_with_active_tasks", confirm)

    waits: list[tuple[str, ...]] = []
    real_wait = window._wait_for_active_tasks

    def wait(tasks: tuple[str, ...]) -> bool:
        # Настройки сохраняются до ожидания, а не после него.
        assert settings.window_geometry() is not None
        waits.append(tasks)
        return real_wait(tasks)

    monkeypatch.setattr(window, "_wait_for_active_tasks", wait)

    QTimer.singleShot(900, environment.release.set)
    started = time.monotonic()
    window.close()
    elapsed = time.monotonic() - started

    assert confirmations == [("git-environment",)]
    assert waits == [("git-environment",)]
    assert elapsed >= 0.8  # окно дождалось завершения задачи
    assert controller.active_task_names() == ()
    assert not window.isVisible()


def test_close_short_task_waits_without_asking(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Короткая фоновая задача не вызывает вопрос: окно тихо дожидается её."""
    environment = BlockingEnvironmentService()
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit="a" * 40),
        environment_service=environment,
    )
    window = MainWindow(controller, memory_settings())
    start_blocking_git_check(qt_app, controller, environment)

    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        window,
        "_confirm_close_with_active_tasks",
        lambda tasks: asked.append(tasks) or True,
    )

    QTimer.singleShot(100, environment.release.set)
    started = time.monotonic()
    window.close()
    elapsed = time.monotonic() - started

    assert asked == []
    assert elapsed >= 0.05
    assert elapsed < 1.0
    assert controller.active_task_names() == ()
    assert not window.isVisible()


def test_close_without_waiting_returns_immediately(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = BlockingEnvironmentService()
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit="a" * 40),
        environment_service=environment,
    )
    settings = memory_settings()
    window = MainWindow(controller, settings)
    start_blocking_git_check(qt_app, controller, environment)

    monkeypatch.setattr(
        window, "_confirm_close_with_active_tasks", lambda tasks: False
    )
    waits: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        window,
        "_wait_for_active_tasks",
        lambda tasks: waits.append(tasks) or False,
    )

    started = time.monotonic()
    window.close()
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert waits == []  # пользователь отказался ждать
    assert controller.active_task_names() == ("git-environment",)
    assert settings.window_geometry() is not None
    assert not window.isVisible()

    # Отпускаем задачу, чтобы тест не оставлял работающий поток.
    environment.release.set()
    assert controller.wait_for_done(5000)


# --- upstream выбранной локальной ветки (FR-BRANCH-09/10) ---


def open_workspace_with_upstream_branch(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    upstream: str | None,
) -> tuple[MainWindow, FakeBranchService]:
    commit = make_commit("only")
    branches = (
        Branch(
            name="main",
            is_remote=False,
            is_current=True,
            commit_hash=commit.hash,
        ),
        Branch(
            name="dev",
            is_remote=False,
            is_current=False,
            commit_hash=commit.hash,
            upstream=upstream,
        ),
        Branch(
            name="origin/main",
            is_remote=True,
            is_current=False,
            commit_hash=commit.hash,
        ),
    )
    branch_service = FakeBranchService(branches)
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        branch_service=branch_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window, branch_service


def install_fake_upstream_dialog(
    panel, *, upstream: str | None, unset: bool
) -> list[Branch]:
    branches: list[Branch] = []

    class FakeDialog:
        unset_requested = unset
        selected_upstream = upstream

        def exec(self) -> QDialog.DialogCode:
            return QDialog.DialogCode.Accepted

    def make_dialog(branch: Branch) -> FakeDialog:
        branches.append(branch)
        return FakeDialog()

    panel._create_upstream_dialog = make_dialog  # type: ignore[method-assign]
    return branches


def test_upstream_set_action_uses_selected_non_current_branch(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service = open_workspace_with_upstream_branch(
        qt_app, tmp_path, monkeypatch, upstream=None
    )
    try:
        panel = window.workspace_page.branches_panel
        shown_branches = install_fake_upstream_dialog(
            panel, upstream="origin/main", unset=False
        )
        assert panel.select_branch("dev")

        panel.upstream_action.trigger()

        wait_until(
            qt_app,
            lambda: branch_service.upstreams_set == [("dev", "origin/main")],
        )
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Ветка «dev» отслеживает «origin/main».",
        )
        assert [branch.name for branch in shown_branches] == ["dev"]
        assert "dev" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_upstream_unset_action_uses_selected_branch(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service = open_workspace_with_upstream_branch(
        qt_app, tmp_path, monkeypatch, upstream="origin/main"
    )
    try:
        panel = window.workspace_page.branches_panel
        install_fake_upstream_dialog(panel, upstream=None, unset=True)
        assert panel.select_branch("dev")

        panel.upstream_action.trigger()

        wait_until(qt_app, lambda: branch_service.upstreams_unset == ["dev"])
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Upstream снят с ветки «dev».",
        )
        assert "dev" in window.statusBar().currentMessage()
    finally:
        window.close()


# --- tracking branch из remote-tracking ветки (FR-BRANCH-08) ---


def install_fake_tracking_dialog(
    panel, *, local_name: str = "local/feature"
) -> list[tuple[Branch, str]]:
    opened: list[tuple[Branch, str]] = []

    class FakeDialog:
        branch_name = local_name

        def exec(self) -> QDialog.DialogCode:
            return QDialog.DialogCode.Accepted

    def make_dialog(branch: Branch) -> FakeDialog:
        opened.append((branch, panel.suggested_local_name(branch)))
        return FakeDialog()

    panel._create_tracking_dialog = make_dialog  # type: ignore[method-assign]
    return opened


def test_tracking_branch_action_uses_selected_remote_branch(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service = open_workspace_with_upstream_branch(
        qt_app, tmp_path, monkeypatch, upstream=None
    )
    try:
        panel = window.workspace_page.branches_panel
        opened = install_fake_tracking_dialog(panel, local_name="local/feature")
        assert panel.select_branch("origin/main", remote=True)
        assert panel.track_branch_action.isEnabled()

        panel.track_branch_action.trigger()

        wait_until(
            qt_app,
            lambda: branch_service.tracking_created
            == [("origin/main", "local/feature")],
        )
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Локальная ветка «local/feature» создана и отслеживает "
            "«origin/main».",
        )
        assert [(branch.name, name) for branch, name in opened] == [
            ("origin/main", "main")
        ]
    finally:
        window.close()


def test_tracking_branch_dirty_refusal_is_reported_without_stash(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service = open_workspace_with_upstream_branch(
        qt_app, tmp_path, monkeypatch, upstream=None
    )
    try:
        panel = window.workspace_page.branches_panel
        install_fake_tracking_dialog(panel, local_name="local/feature")

        def fail(*_args, **_kwargs) -> None:
            raise GitCommandError(
                1,
                command=("git", "switch", "--track", "-c"),
                stderr=(
                    "error: Your local changes to the following files would be "
                    "overwritten by checkout:\n\tfile0.txt\n"
                ),
            )

        monkeypatch.setattr(branch_service, "create_tracking_branch", fail)
        assert panel.select_branch("origin/main", remote=True)

        def capture(title: str, error: BaseException, **kwargs) -> None:
            shown.append((title, error, kwargs.get("message", "")))

        shown: list[tuple[str, BaseException, str]] = []
        monkeypatch.setattr(window, "_show_error", capture)

        panel.track_branch_action.trigger()

        wait_until(qt_app, lambda: bool(shown))
        title, error, message = shown[0]
        assert title == "Не удалось создать tracking branch"
        assert isinstance(error, GitCommandError)
        assert "изменения в рабочей директории были бы перезаписаны" in message
        assert "stash" in message and "reset" in message and "discard" in message
        assert panel.create_button.isEnabled()
    finally:
        window.close()


# --- переименование и удаление веток (FR-BRANCH-12–14) ---


def open_workspace_for_branch_actions(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[MainWindow, FakeBranchService, FakeRemoteService]:
    commit = make_commit("only")
    branches = (
        Branch(
            name="main",
            is_remote=False,
            is_current=True,
            commit_hash=commit.hash,
        ),
        Branch(
            name="dev",
            is_remote=False,
            is_current=False,
            commit_hash=commit.hash,
            upstream="origin/main",
        ),
        Branch(
            name="origin/main",
            is_remote=True,
            is_current=False,
            commit_hash=commit.hash,
        ),
    )
    remotes = (Remote(name="origin", fetch_url="https://example.com/repo.git"),)
    branch_service = FakeBranchService(branches)
    remote_service = FakeRemoteService()
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        remotes=remotes,
        branch_service=branch_service,
        remote_service=remote_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window, branch_service, remote_service


def test_rename_branch_uses_dialog_and_emits_old_and_new_names(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service, _ = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        opened: list[Branch] = []

        class FakeRenameDialog:
            branch_name = "feature/renamed"

            def exec(self) -> QDialog.DialogCode:
                return QDialog.DialogCode.Accepted

        def make_dialog(branch: Branch) -> FakeRenameDialog:
            opened.append(branch)
            return FakeRenameDialog()

        panel._create_rename_dialog = make_dialog  # type: ignore[method-assign]
        assert panel.select_branch("dev")

        panel.rename_branch_action.trigger()

        wait_until(
            qt_app,
            lambda: branch_service.renamed
            == [("dev", "feature/renamed")],
        )
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Ветка «dev» переименована в «feature/renamed».",
        )
        assert [branch.name for branch in opened] == ["dev"]
    finally:
        window.close()


def test_rename_branch_failure_reports_git_reason(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service, _ = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel

        class FakeRenameDialog:
            branch_name = "taken"

            def exec(self) -> QDialog.DialogCode:
                return QDialog.DialogCode.Accepted

        panel._create_rename_dialog = (  # type: ignore[method-assign]
            lambda branch: FakeRenameDialog()
        )
        branch_service.rename_error = GitCommandError(
            128, stderr="fatal: a branch named 'taken' already exists\n"
        )
        shown: list[tuple[str, BaseException, str]] = []
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, error, **kwargs: shown.append(
                (title, error, kwargs.get("message", ""))
            ),
        )
        assert panel.select_branch("dev")

        panel.rename_branch_action.trigger()

        wait_until(qt_app, lambda: bool(shown))
        title, error, message = shown[0]
        assert title == "Не удалось переименовать ветку"
        assert isinstance(error, GitCommandError)
        assert "«taken» уже существует" in message
        assert branch_service.renamed == [("dev", "taken")]
    finally:
        window.close()


def test_delete_local_branch_requires_confirmation_with_exact_name(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service, _ = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        confirmations: list[Branch] = []
        monkeypatch.setattr(
            window,
            "_confirm_delete_local_branch",
            lambda branch: confirmations.append(branch) or False,
        )
        assert panel.select_branch("dev")

        panel.delete_branch_action.trigger()

        assert [branch.name for branch in confirmations] == ["dev"]
        assert branch_service.deleted == []
        assert window.statusBar().currentMessage() == "Удаление ветки отменено."
        assert panel.select_branch("main")
        assert not panel.delete_branch_action.isEnabled()
    finally:
        window.close()


def test_delete_local_branch_runs_after_confirmation(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, branch_service, _ = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        monkeypatch.setattr(
            window, "_confirm_delete_local_branch", lambda branch: True
        )
        assert panel.select_branch("dev")

        panel.delete_branch_action.trigger()

        wait_until(qt_app, lambda: branch_service.deleted == ["dev"])
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Ветка «dev» удалена.",
        )
    finally:
        window.close()


def test_delete_remote_branch_confirmation_names_target_and_upstreams(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, remote_service = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        confirmations: list[tuple[str, str, tuple[str, ...]]] = []
        monkeypatch.setattr(
            window,
            "_confirm_delete_remote_branch",
            lambda remote, branch, tracked_by: confirmations.append(
                (remote, branch, tuple(tracked_by))
            )
            or False,
        )
        assert panel.select_branch("origin/main", remote=True)

        panel.delete_branch_action.trigger()

        assert confirmations == [("origin", "main", ("dev",))]
        assert remote_service.delete_requests == []
        assert window.statusBar().currentMessage() == (
            "Удаление удалённой ветки отменено."
        )
    finally:
        window.close()


def test_delete_remote_branch_runs_after_confirmation_and_updates_status(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, remote_service = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        monkeypatch.setattr(
            window, "_confirm_delete_remote_branch", lambda *args: True
        )
        assert panel.select_branch("origin/main", remote=True)

        panel.delete_branch_action.trigger()

        wait_until(
            qt_app,
            lambda: remote_service.delete_requests == [("origin", "main")],
        )
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Ветка «origin/main» удалена на remote.",
        )
    finally:
        window.close()


def test_delete_remote_branch_requires_configured_remote(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Панель не разрешает удаление без настроенного remote; прямой сигнал из
    # MainWindow тоже отклоняется с понятным сообщением.
    window, _, remote_service = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        notices: list[tuple[str, str]] = []
        monkeypatch.setattr(
            window,
            "_show_notice",
            lambda title, message: notices.append((title, message)),
        )

        window._on_branch_delete_remote_requested("fork", "main")

        assert remote_service.delete_requests == []
        assert notices
        assert "fork" in notices[0][1]
    finally:
        window.close()


def test_delete_confirmation_text_names_exact_object_and_upstreams(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, _ = open_workspace_for_branch_actions(
        qt_app, tmp_path, monkeypatch
    )
    try:
        boxes: list[QMessageBox] = []
        monkeypatch.setattr(
            QMessageBox,
            "exec",
            lambda box: boxes.append(box) or QMessageBox.StandardButton.No,
        )
        branch = Branch(
            name="dev",
            is_remote=False,
            is_current=False,
            commit_hash="a" * 40,
        )

        assert window._confirm_delete_local_branch(branch) is False
        local_box = boxes[-1]
        assert "«dev»" in local_box.text()
        assert "git branch --delete dev" in local_box.informativeText()
        assert "необратимо" in local_box.informativeText()

        assert (
            window._confirm_delete_remote_branch("origin", "main", ("dev",))
            is False
        )
        remote_box = boxes[-1]
        assert "origin/main" in remote_box.text()
        assert "origin" in remote_box.text()
        info = remote_box.informativeText()
        assert "git push --delete origin main" in info
        assert "dev" in info
        assert "upstream" in info
        assert "не будет снят" in info
        # По умолчанию ни одно подтверждение не выбрано как «Да».
        assert remote_box.defaultButton().text() in ("No", "Нет", "&No", "&Нет")
    finally:
        window.close()


# --- теги ---


def open_workspace_with_tags(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    tags: tuple[Tag, ...] | None = None,
) -> tuple[MainWindow, FakeTagService, FakeRemoteService]:
    commit = make_commit("only")
    if tags is None:
        tags = (
            Tag(
                name="v1",
                object_hash=commit.hash,
                target_commit_hash=commit.hash,
                is_annotated=False,
                subject="Subject",
            ),
            Tag(
                name="v2",
                object_hash="b" * 40,
                target_commit_hash=commit.hash,
                is_annotated=True,
                subject="Release two",
            ),
        )
    branches = (
        Branch(
            name="main",
            is_remote=False,
            is_current=True,
            commit_hash=commit.hash,
        ),
        Branch(
            name="origin/main",
            is_remote=True,
            is_current=False,
            commit_hash=commit.hash,
        ),
    )
    remotes = (Remote(name="origin", fetch_url="https://example.com/repo.git"),)
    tag_service = FakeTagService(tags)
    remote_service = FakeRemoteService()
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        remotes=remotes,
        branch_service=FakeBranchService(branches),
        tag_service=tag_service,
        remote_service=remote_service,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window, tag_service, remote_service


def test_fetch_tags_is_explicit_option_of_existing_fetch(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, remote_service = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch
    )
    try:
        top_bar = window.workspace_page.top_bar
        assert remote_service.fetch_tags_requests == []

        # Обычный Fetch по умолчанию остаётся без --tags.
        top_bar.fetch_button.click()
        wait_until(qt_app, lambda: remote_service.fetch_tags_requests == [False])
        wait_until(qt_app, lambda: top_bar.fetch_button.isEnabled())

        # Явное действие в split-меню включает --tags в том же Fetch.
        top_bar.fetch_tags_action.trigger()
        wait_until(
            qt_app,
            lambda: remote_service.fetch_tags_requests == [False, True],
        )
        wait_until(
            qt_app,
            lambda: "Fetch тегов выполнен"
            in top_bar.remote_status_label.text(),
        )
        assert (
            "Fetch тегов «origin»: выполнено."
            in top_bar.remote_status_label.toolTip()
        )
        wait_until(qt_app, lambda: top_bar.fetch_button.isEnabled())
        top_bar.fetch_button.click()
        wait_until(qt_app, lambda: remote_service.fetch_tags_requests == [False, True, False])
    finally:
        window.close()


def test_create_tag_from_selected_commit_uses_dialog_values(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, tag_service, _ = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch
    )
    commit = window.workspace_page.workspace_data.commits[0]
    try:
        panel = window.workspace_page.branches_panel
        panel.set_selected_commit(commit)

        class FakeDialog:
            tag_name = "v3"
            annotated = True
            message = "Subject\n\n  body line"

            def exec(self):
                from PySide6.QtWidgets import QDialog

                return QDialog.DialogCode.Accepted

        panel._create_tag_dialog = lambda *, commit: FakeDialog()  # type: ignore[method-assign]
        panel.create_tag_button.click()

        wait_until(qt_app, lambda: bool(tag_service.annotated_created))
        assert tag_service.annotated_created == [
            ("v3", commit.hash, "Subject\n\n  body line")
        ]
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Annotated-тег «v3» создан.",
        )
    finally:
        window.close()


def test_delete_local_tag_requires_confirmation_with_exact_name(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, tag_service, _ = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        confirmations: list[Tag] = []
        monkeypatch.setattr(
            window,
            "_confirm_delete_tag",
            lambda tag: confirmations.append(tag) or False,
        )
        assert panel.select_tag("v1")

        panel.delete_tag_action.trigger()

        assert [tag.name for tag in confirmations] == ["v1"]
        assert tag_service.deleted == []
        assert window.statusBar().currentMessage() == "Удаление тега отменено."

        monkeypatch.setattr(window, "_confirm_delete_tag", lambda tag: True)
        panel.delete_tag_action.trigger()
        wait_until(qt_app, lambda: tag_service.deleted == ["v1"])
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage() == "Тег «v1» удалён.",
        )
    finally:
        window.close()


def test_push_tag_uses_selected_remote(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, remote_service = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        assert panel.select_tag("v2")

        panel.push_tag_action.trigger()

        wait_until(
            qt_app,
            lambda: remote_service.pushed_tags == [("origin", "v2")],
        )
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Тег «v2» на remote «origin»: отправлен.",
        )
    finally:
        window.close()


def test_delete_remote_tag_requires_confirmation_names_remote_and_tag(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, tag_service, remote_service = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch
    )
    try:
        panel = window.workspace_page.branches_panel
        confirmations: list[tuple[str, str]] = []
        monkeypatch.setattr(
            window,
            "_confirm_delete_remote_tag",
            lambda remote, tag: confirmations.append((remote, tag.name)) or False,
        )
        assert panel.select_tag("v1")

        panel.delete_remote_tag_action.trigger()

        assert confirmations == [("origin", "v1")]
        assert remote_service.deleted_tags == []
        assert window.statusBar().currentMessage() == (
            "Удаление тега на remote отменено."
        )

        monkeypatch.setattr(
            window, "_confirm_delete_remote_tag", lambda remote, tag: True
        )
        panel.delete_remote_tag_action.trigger()
        wait_until(
            qt_app,
            lambda: remote_service.deleted_tags == [("origin", "v1")],
        )
        wait_until(
            qt_app,
            lambda: window.statusBar().currentMessage()
            == "Тег «v1» на remote «origin»: удалён.",
        )
        # Локальный tag не удаляется: controller.delete_tag не вызывался.
        assert tag_service.deleted == []
    finally:
        window.close()


def test_tag_delete_confirmation_text_names_tag_target_and_command(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, _ = open_workspace_with_tags(qt_app, tmp_path, monkeypatch)
    try:
        boxes: list[QMessageBox] = []
        monkeypatch.setattr(
            QMessageBox,
            "exec",
            lambda box: boxes.append(box) or QMessageBox.StandardButton.No,
        )
        tag = window.workspace_page.workspace_data.tags[0]

        assert window._confirm_delete_tag(tag) is False
        local_box = boxes[-1]
        assert "«v1»" in local_box.text()
        assert "git tag --delete v1" in local_box.informativeText()
        assert "необратимо" in local_box.informativeText()

        assert window._confirm_delete_remote_tag("origin", tag) is False
        remote_box = boxes[-1]
        assert "«v1»" in remote_box.text()
        assert "origin" in remote_box.text()
        info = remote_box.informativeText()
        assert "git push origin :refs/tags/v1" in info
        assert "Локальный тег останется" in info
        assert remote_box.defaultButton().text() in ("No", "Нет", "&No", "&Нет")
    finally:
        window.close()


def test_tag_create_failure_reports_git_reason(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, tag_service, _ = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch
    )
    commit = window.workspace_page.workspace_data.commits[0]
    try:
        panel = window.workspace_page.branches_panel
        panel.set_selected_commit(commit)

        class FakeDialog:
            tag_name = "v1"
            annotated = False
            message = ""

            def exec(self):
                from PySide6.QtWidgets import QDialog

                return QDialog.DialogCode.Accepted

        panel._create_tag_dialog = lambda *, commit: FakeDialog()  # type: ignore[method-assign]
        shown: list[tuple[str, BaseException, str]] = []
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, error, **kwargs: shown.append(
                (title, error, kwargs.get("message", ""))
            ),
        )
        tag_service.error = GitCommandError(
            128,
            command=("git", "tag", "v1", commit.hash),
            stderr="fatal: tag 'v1' already exists\n",
        )

        panel.create_tag_button.click()

        wait_until(qt_app, lambda: bool(shown))
        title, error, message = shown[0]
        assert title == "Не удалось создать тег"
        assert isinstance(error, GitCommandError)
        assert error.kind is GitErrorKind.TAG_ALREADY_EXISTS
        assert "«v1» уже существует" in message
    finally:
        window.close()


def test_fetch_tags_conflict_is_reported_and_local_tag_kept(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, tag_service, remote_service = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch
    )
    try:
        remote_service.error = GitCommandError(
            1,
            command=("git", "fetch", "origin", "--tags"),
            stderr=(
                " ! [rejected]        v1 -> v1  (would clobber existing tag)\n"
                "error: failed to fetch refs/tags/v1\n"
            ),
        )
        shown: list[tuple[str, BaseException, str]] = []
        monkeypatch.setattr(
            window,
            "_show_error",
            lambda title, error, **kwargs: shown.append(
                (title, error, kwargs.get("message", ""))
            ),
        )
        top_bar = window.workspace_page.top_bar
        top_bar.fetch_tags_action.trigger()

        wait_until(qt_app, lambda: bool(shown))
        title, error, message = shown[0]
        assert title == "Не удалось получить теги"
        assert isinstance(error, GitCommandError)
        assert error.kind is GitErrorKind.TAG_FETCH_CONFLICT
        assert "Локальный тег сохранён" in message
        assert "перезаписывать" in message
        assert tag_service.tags  # локальный список тегов не опустел
    finally:
        window.close()


def test_commit_details_refs_show_tags_separately_from_branches() -> None:
    assert _format_refs(
        (
            "HEAD",
            "refs/heads/main",
            "refs/remotes/origin/main",
            "refs/tags/v1",
        )
    ) == "HEAD, main, origin/main, v1 (tag)"
    assert _format_refs(()) == "—"


# --- переход к тегу на графе (дополнительный UX) ---


def tag_tree_item(panel, name: str):
    for item in panel._tag_items():
        tag = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(tag, Tag) and tag.name == name:
            return item
    raise AssertionError(f"tag item {name!r} not found")


def graph_tag_label(window: MainWindow, full_ref: str):
    return next(
        item
        for item in window.workspace_page.graph_view._label_items
        if item.label.full_name == full_ref
    )


def click_graph_label(qt_app, window: MainWindow, full_ref: str) -> None:
    view = window.workspace_page.graph_view
    label = graph_tag_label(window, full_ref)
    point = view.mapFromScene(label.sceneBoundingRect().center())
    assert view.viewport().rect().contains(point)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    qt_app.processEvents()


def make_graph_labels_visible(qt_app, window: MainWindow) -> None:
    """Увеличивает граф до масштаба, на котором подписи ref действительно видны."""
    view = window.workspace_page.graph_view
    while not view._labels_visible:
        view.zoom_in()
    qt_app.processEvents()
    assert all(item.isVisible() for item in view._label_items)


def assert_commit_is_centered(window: MainWindow, commit_hash: str) -> None:
    view = window.workspace_page.graph_view
    node = view._node_items[commit_hash]
    center = view.viewport().rect().center()
    position = view.mapFromScene(node.scenePos())
    assert abs(position.x() - center.x()) <= 1
    assert abs(position.y() - center.y()) <= 1


def test_tag_context_menu_show_on_graph_centers_commit_and_highlights_label(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, _ = open_workspace_with_tags(qt_app, tmp_path, monkeypatch)
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window, "_show_notice", lambda title, message: notices.append((title, message))
    )
    try:
        window.show()
        qt_app.processEvents()
        panel = window.workspace_page.branches_panel
        view = window.workspace_page.graph_view
        commit = window.workspace_page.workspace_data.commits[0]
        make_graph_labels_visible(qt_app, window)
        assert panel.select_tag("v2")
        item = tag_tree_item(panel, "v2")
        panel.tree.scrollToItem(item)
        qt_app.processEvents()
        zoom_before = view.zoom_factor
        # Граф не отображается: действие обязано переключить экран обратно.
        window.stack.setCurrentWidget(window.start_screen)

        def fake_exec(menu, position):
            action = next(
                action
                for action in menu.actions()
                if action.text() == "Показать на графе"
            )
            action.trigger()

        monkeypatch.setattr(panel, "_exec_menu", fake_exec)
        panel._show_context_menu(panel.tree.visualItemRect(item).center())

        wait_until(
            qt_app,
            lambda: view.selected_commit_hash == commit.hash
            and view.highlighted_tag_ref == "refs/tags/v2",
        )
        assert notices == []
        assert window.stack.currentWidget() is window.workspace_page
        assert window.selected_commit_hash == commit.hash
        assert_commit_is_centered(window, commit.hash)
        assert abs(view.zoom_factor - zoom_before) < 1e-9
        assert graph_tag_label(window, "refs/tags/v2").is_highlighted
        assert "показан на графе" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_graph_tag_click_selects_exact_tag_and_expands_collapsed_section(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, _ = open_workspace_with_tags(qt_app, tmp_path, monkeypatch)
    try:
        window.show()
        qt_app.processEvents()
        panel = window.workspace_page.branches_panel
        view = window.workspace_page.graph_view
        make_graph_labels_visible(qt_app, window)
        tags_group = panel.tree.topLevelItem(2)
        tags_group.setExpanded(False)

        click_graph_label(qt_app, window, "refs/tags/v2")

        # На коммите два тега: выбран именно тот, по метке которого кликнули.
        assert panel.selected_tag is not None
        assert panel.selected_tag.name == "v2"
        assert panel.tree.currentItem() is tag_tree_item(panel, "v2")
        assert tags_group.isExpanded()
        # Клик по метке тега не активирует выбор коммита.
        assert window.selected_commit_hash is None
        assert view.selected_commit_hash is None
        assert view.highlighted_tag_ref == "refs/tags/v2"
    finally:
        window.close()


def test_graph_tag_click_keeps_commit_selection_behaviour(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, _ = open_workspace_with_tags(qt_app, tmp_path, monkeypatch)
    try:
        window.show()
        qt_app.processEvents()
        view = window.workspace_page.graph_view
        commit = window.workspace_page.workspace_data.commits[0]
        make_graph_labels_visible(qt_app, window)

        click_graph_label(qt_app, window, "refs/tags/v1")
        node = view._node_items[commit.hash]
        point = view.mapFromScene(node.scenePos())
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        wait_until(qt_app, lambda: window.selected_commit_hash == commit.hash)

        assert view.selected_commit_hash == commit.hash
        assert window.workspace_page.details_panel.current_commit == commit
    finally:
        window.close()


def test_show_tag_on_graph_loads_older_history_until_target_commit(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest, middle, oldest = make_linear_history("a", "b", "c")
    tag = Tag(
        name="oldest",
        object_hash=oldest.hash,
        target_commit_hash=oldest.hash,
        is_annotated=False,
        subject="Oldest commit",
    )
    controller, history = build_controller(
        repository=make_repository(tmp_path, head_commit=newest.hash),
        commits=(newest, middle, oldest),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=newest.hash,
            ),
        ),
        tag_service=FakeTagService((tag,)),
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    try:
        window.resize(1280, 800)
        window.show()
        window.controller.set_history_limit(2)
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.graph_view.commit_count == 2,
        )
        panel = window.workspace_page.branches_panel
        view = window.workspace_page.graph_view
        zoom_before = view.zoom_factor
        assert panel.select_tag("oldest")

        panel.show_tag_on_graph_action.trigger()

        # Коммит тега находится на ещё не загруженной странице: он появляется
        # только через существующую догрузку истории.
        wait_until(
            qt_app,
            lambda: view.commit_count == 3
            and view.selected_commit_hash == oldest.hash,
        )
        qt_app.processEvents()

        assert history.skips == [0, 2]
        assert window.selected_commit_hash == oldest.hash
        assert view.highlighted_tag_ref == "refs/tags/oldest"
        assert_commit_is_centered(window, oldest.hash)
        assert abs(view.zoom_factor - zoom_before) < 1e-9
    finally:
        window.close()


def test_show_tag_on_graph_reports_missing_tag_without_switching(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, _ = open_workspace_with_tags(qt_app, tmp_path, monkeypatch)
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window, "_show_notice", lambda title, message: notices.append((title, message))
    )
    try:
        window.stack.setCurrentWidget(window.start_screen)

        window._on_tag_show_on_graph_requested("refs/tags/missing")

        assert window.stack.currentWidget() is window.start_screen
        assert window._pending_reveal is None
        assert notices and notices[0][0] == "Не удалось показать тег"
        assert "отсутствует" in notices[0][1]
        assert "refs/tags/missing" in notices[0][1]
    finally:
        window.close()


def test_show_tag_on_graph_reports_tag_without_commit(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tag = Tag(
        name="tree-only",
        object_hash="c" * 40,
        target_commit_hash=None,
        is_annotated=False,
    )
    window, _, _ = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch, tags=(tag,)
    )
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window, "_show_notice", lambda title, message: notices.append((title, message))
    )
    try:
        window.stack.setCurrentWidget(window.start_screen)

        window._on_tag_show_on_graph_requested(tag.ref_name)

        assert window.stack.currentWidget() is window.start_screen
        assert window._pending_reveal is None
        assert notices and "не указывает на коммит" in notices[0][1]
    finally:
        window.close()


def test_show_tag_on_graph_reports_commit_outside_loaded_history(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing_commit = "e" * 40
    tag = Tag(
        name="lost",
        object_hash="d" * 40,
        target_commit_hash=missing_commit,
        is_annotated=False,
    )
    window, _, _ = open_workspace_with_tags(
        qt_app, tmp_path, monkeypatch, tags=(tag,)
    )
    notices: list[tuple[str, str]] = []
    monkeypatch.setattr(
        window, "_show_notice", lambda title, message: notices.append((title, message))
    )
    try:
        window._on_tag_show_on_graph_requested(tag.ref_name)

        assert window._pending_reveal is None
        assert notices and notices[0][0] == "Не удалось показать тег"
        assert "недоступен в загруженной истории" in notices[0][1]
        assert window.workspace_page.graph_view.highlighted_tag_ref is None
    finally:
        window.close()


# --- поиск коммитов и переход на граф (FR-HIST-09, FR-GRAPH-13) ---


def make_search_history(count: int) -> tuple[Commit, ...]:
    """Линейная история, где самый новый коммит совпадает только по body."""
    oldest_first: list[Commit] = []
    for index in range(count):
        label = f"m{index}"
        parents = (oldest_first[-1].hash,) if oldest_first else ()
        if index == count - 1:
            commit = make_commit(
                label,
                parents=parents,
                subject="Unrelated newest",
                body="first line\nthe NEEDLE is in the body",
            )
        else:
            commit = make_commit(label, parents=parents, subject=f"needle {index}")
        oldest_first.append(commit)
    return tuple(reversed(oldest_first))


def open_search_window(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    commits: tuple[Commit, ...],
    history_limit: int = 2,
    history: FakeHistoryService | None = None,
) -> tuple[MainWindow, FakeHistoryService]:
    newest = commits[0]
    controller, history_service = build_controller(
        repository=make_repository(tmp_path, head_commit=newest.hash),
        commits=commits,
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=newest.hash,
            ),
        ),
        history=history,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.resize(1280, 800)
    window.show()
    window.controller.set_history_limit(history_limit)
    changes_loaded: list[object] = []
    controller.changes_loaded.connect(changes_loaded.append)
    window.start_screen.open_button.click()
    expected = min(history_limit, len(commits))
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.graph_view.commit_count == expected,
    )
    # Статус Changes приходит отдельной задачей и иначе затирает сообщения поиска.
    wait_until(qt_app, lambda: bool(changes_loaded))
    return window, history_service


def test_search_button_opens_overlay_and_restores_query(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b", "c")
    window, _ = open_search_window(
        qt_app, tmp_path, monkeypatch, commits=commits, history_limit=3
    )
    try:
        panel = window.workspace_page.details_panel
        overlay = window.search_overlay
        assert panel.search_button.text() == ""
        assert panel.search_button.accessibleName() == "Поиск коммитов"
        assert not panel.search_button.icon().isNull()
        assert panel.search_button.isEnabled()
        assert panel.search_button.parentWidget().objectName() == "workspace_navigation"
        assert not hasattr(window.workspace_page.branches_panel, "search_button")

        panel.search_button.click()
        qt_app.processEvents()

        assert overlay.isVisible()
        overlay.query_edit.setText("payment")

        overlay.close_button.click()
        qt_app.processEvents()
        assert overlay.isHidden()

        panel.search_button.click()
        qt_app.processEvents()
        assert overlay.isVisible()
        assert overlay.query == "payment"
        assert "восстановлен" in overlay.status_label.text()

        QTest.keyClick(overlay.query_edit, Qt.Key.Key_Escape)
        qt_app.processEvents()
        assert overlay.isHidden()

        window.controller.close_repository()
        qt_app.processEvents()
        assert not panel.search_button.isEnabled(), "без репозитория поиск недоступен"
    finally:
        window.close()


def test_search_results_show_body_preview_and_load_next_page(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_search_history(101)
    history = FakeHistoryService(commits, search_commits=commits)
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=commits,
        history_limit=2,
        history=history,
    )
    overlay = window.search_overlay
    try:
        window._open_search_overlay()
        qt_app.processEvents()
        window._on_search_requested("needle")
        wait_until(qt_app, lambda: overlay.result_count == 100)

        assert overlay.results_tree.topLevelItemCount() == 100
        first = overlay.results_tree.topLevelItem(0)
        assert first.text(1) == "Unrelated newest"
        assert first.text(5) == "the NEEDLE is in the body"
        assert overlay.load_more_button.isVisible()

        overlay.load_more_button.click()
        wait_until(qt_app, lambda: overlay.result_count == 101)

        assert overlay.results_tree.topLevelItemCount() == 101
        assert overlay.load_more_button.isHidden()
        assert "Найдено коммитов: 101" in overlay.status_label.text()
    finally:
        window.close()


def test_show_on_graph_for_loaded_commit_does_not_reload_history(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest, middle, oldest = make_linear_history("a", "b", "c")
    commits = (newest, middle, oldest)
    history = FakeHistoryService(commits, search_commits=(middle,))
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=commits,
        history_limit=3,
        history=history,
    )
    overlay = window.search_overlay
    view = window.workspace_page.graph_view
    try:
        window._on_search_requested("needle")
        wait_until(qt_app, lambda: overlay.result_count == 1)
        skips_before = list(history.skips)
        requests_before = history.requests

        overlay.results_tree.setCurrentItem(overlay.results_tree.topLevelItem(0))
        overlay.show_on_graph_button.click()

        wait_until(qt_app, lambda: window.selected_commit_hash == middle.hash)
        qt_app.processEvents()

        assert history.skips == skips_before, "загруженный коммит не требует истории"
        assert history.requests == requests_before
        assert view.selected_commit_hash == middle.hash
        assert_commit_is_centered(window, middle.hash)
        assert overlay.isHidden()
        assert window._pending_reveal is None
        assert "показан на графе" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_show_on_graph_raises_unreadable_zoom(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest, middle = make_linear_history("a", "b")
    history = FakeHistoryService((newest, middle), search_commits=(middle,))
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=(newest, middle),
        history_limit=2,
        history=history,
    )
    overlay = window.search_overlay
    view = window.workspace_page.graph_view
    try:
        window._on_search_requested("needle")
        wait_until(qt_app, lambda: overlay.result_count == 1)
        while view.zoom_factor >= REVEAL_MIN_ZOOM:
            view.zoom_out()
        qt_app.processEvents()
        assert view.zoom_factor < REVEAL_MIN_ZOOM

        overlay.results_tree.setCurrentItem(overlay.results_tree.topLevelItem(0))
        overlay.show_on_graph_button.click()

        wait_until(qt_app, lambda: view.selected_commit_hash == middle.hash)
        qt_app.processEvents()

        assert view.zoom_factor >= REVEAL_MIN_ZOOM
        assert view._detail_visible
        assert_commit_is_centered(window, middle.hash)
        assert overlay.isHidden()
        assert window._pending_reveal is None
    finally:
        window.close()


def test_show_on_graph_loads_older_history_and_stops_when_found(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b", "c", "d", "e")
    target = commits[2]
    history = FakeHistoryService(commits, search_commits=(target,))
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=commits,
        history_limit=2,
        history=history,
    )
    overlay = window.search_overlay
    view = window.workspace_page.graph_view
    try:
        window._on_search_requested("needle")
        wait_until(qt_app, lambda: overlay.result_count == 1)

        overlay.results_tree.setCurrentItem(overlay.results_tree.topLevelItem(0))
        overlay.show_on_graph_button.click()

        wait_until(
            qt_app,
            lambda: view.commit_count == 4 and view.selected_commit_hash == target.hash,
        )
        qt_app.processEvents()

        # Коммит нашёлся на второй странице: догрузка остановилась сразу.
        assert history.skips == [0, 2]
        assert overlay.isHidden()
        assert window._pending_reveal is None
        assert_commit_is_centered(window, target.hash)
    finally:
        window.close()


def test_show_on_graph_reports_exhausted_history_without_artificial_node(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b", "c", "d")
    missing = make_commit(
        "missing", parents=(commits[0].hash,), subject="not in history"
    )
    history = FakeHistoryService(commits, search_commits=(missing,))
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=commits,
        history_limit=2,
        history=history,
    )
    overlay = window.search_overlay
    view = window.workspace_page.graph_view
    try:
        window._on_search_requested("needle")
        wait_until(qt_app, lambda: overlay.result_count == 1)

        overlay.results_tree.setCurrentItem(overlay.results_tree.topLevelItem(0))
        overlay.show_on_graph_button.click()

        wait_until(
            qt_app,
            lambda: "не найден в доступной истории" in overlay.status_label.text(),
        )
        qt_app.processEvents()

        assert history.skips == [0, 2], "после исчерпания история не запрашивается"
        assert missing.hash not in view._node_items, "искусственный узел не создаётся"
        assert view.commit_count == 4
        assert window._pending_reveal is None
        assert window.selected_commit_hash is None
    finally:
        window.close()


def test_new_search_cancels_pending_reveal(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b", "c", "d")
    target = commits[2]
    gate = threading.Event()
    gate.set()
    started = threading.Event()
    history = FakeHistoryService(
        commits,
        search_commits=commits,
        gate=gate,
        started=started,
    )
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=commits,
        history_limit=2,
        history=history,
    )
    overlay = window.search_overlay
    view = window.workspace_page.graph_view
    try:
        window._open_search_overlay()
        qt_app.processEvents()
        started.clear()
        gate.clear()

        window._on_search_show_on_graph_requested(target.hash)
        wait_until(qt_app, started.is_set)
        assert "Загрузка истории: загружено 2 коммитов" in (
            window.statusBar().currentMessage()
        )

        # Новый поиск отменяет прежний переход: страница ещё грузится, но её
        # результат уже не должен выбирать коммит.
        window._on_search_requested("needle")
        wait_until(qt_app, lambda: overlay.result_count == 4)
        gate.set()
        wait_until(qt_app, lambda: view.commit_count == 4)
        qt_app.processEvents()

        assert window._pending_reveal is None
        assert window.selected_commit_hash is None
        assert not overlay.isHidden()
    finally:
        gate.set()
        window.close()


def test_new_transition_replaces_pending_reveal(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b", "c", "d")
    target = commits[2]
    loaded_target = commits[0]
    gate = threading.Event()
    gate.set()
    started = threading.Event()
    history = FakeHistoryService(
        commits,
        search_commits=(target,),
        gate=gate,
        started=started,
    )
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=commits,
        history_limit=2,
        history=history,
    )
    view = window.workspace_page.graph_view
    try:
        started.clear()
        gate.clear()
        window._on_search_show_on_graph_requested(target.hash)
        wait_until(qt_app, started.is_set)

        # Второй переход к уже загруженному коммиту отменяет первый.
        window._on_search_show_on_graph_requested(loaded_target.hash)
        qt_app.processEvents()
        assert window.selected_commit_hash == loaded_target.hash
        assert window._pending_reveal is None

        gate.set()
        wait_until(qt_app, lambda: view.commit_count == 4)
        qt_app.processEvents()

        assert window.selected_commit_hash == loaded_target.hash
        assert view.selected_commit_hash == loaded_target.hash
        assert window._pending_reveal is None
    finally:
        gate.set()
        window.close()


def test_repository_close_cancels_pending_reveal(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b", "c", "d")
    gate = threading.Event()
    gate.set()
    started = threading.Event()
    history = FakeHistoryService(
        commits,
        search_commits=commits,
        gate=gate,
        started=started,
    )
    window, _ = open_search_window(
        qt_app,
        tmp_path,
        monkeypatch,
        commits=commits,
        history_limit=2,
        history=history,
    )
    overlay = window.search_overlay
    try:
        started.clear()
        gate.clear()
        window._on_search_show_on_graph_requested(commits[2].hash)
        wait_until(qt_app, started.is_set)

        window.controller.close_repository()
        gate.set()
        window.controller.wait_for_done()
        qt_app.processEvents()

        assert window._pending_reveal is None
        assert window._search_query is None
        assert overlay.isHidden()
        assert window.workspace_page.workspace_data is None
        assert window.selected_commit_hash is None
    finally:
        gate.set()
        window.close()


def test_invalid_search_query_is_shown_in_overlay_without_dialog(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b")
    history = FakeHistoryService(
        commits, search_error=InvalidSearchQueryError(SEARCH_QUERY_EMPTY)
    )
    window, _ = open_search_window(
        qt_app, tmp_path, monkeypatch, commits=commits, history=history
    )
    overlay = window.search_overlay
    errors: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(
        window,
        "_show_error",
        lambda title, error, **kwargs: errors.append((title, error)),
    )
    try:
        window._on_search_requested("   ")

        wait_until(qt_app, lambda: "Введите запрос" in overlay.status_label.text())

        assert errors == [], "для ошибки ввода модальный диалог не нужен"
        assert overlay.search_button.isEnabled()
    finally:
        window.close()


def test_search_git_failure_is_reported_with_details_dialog(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commits = make_linear_history("a", "b")
    error = GitCommandError(
        128, command=("git", "log"), stdout="", stderr="fatal: bad object"
    )
    history = FakeHistoryService(commits, search_error=error)
    window, _ = open_search_window(
        qt_app, tmp_path, monkeypatch, commits=commits, history=history
    )
    overlay = window.search_overlay
    errors: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(
        window,
        "_show_error",
        lambda title, error, **kwargs: errors.append((title, error)),
    )
    try:
        window._on_search_requested("needle")

        wait_until(qt_app, lambda: bool(errors))

        assert errors[0][0] == "Не удалось выполнить поиск"
        assert errors[0][1] is error
        assert "Git завершился с ошибкой" in overlay.status_label.text()
    finally:
        window.close()


# --- сравнение коммитов A/B (FR-DIFF-09, FR-DIFF-10) ---


def comparison_fixture() -> tuple[Commit, Commit, CommitComparison]:
    base = make_commit("a", subject="Base commit")
    target = make_commit("b", parents=(base.hash,), subject="Target commit")
    comparison = CommitComparison(
        files=(
            ComparedFile(
                change=FileChange(
                    path="file0.txt", change_type=FileChangeType.MODIFIED
                ),
                additions=2,
                deletions=1,
            ),
            ComparedFile(
                change=FileChange(
                    path="image.bin", change_type=FileChangeType.ADDED
                ),
                additions=None,
                deletions=None,
            ),
        ),
        summary=DiffSummary(
            changed_files=2, additions=2, deletions=1, binary_files=1
        ),
    )
    return base, target, comparison


def comparison_diff_fixture(base: Commit) -> Diff:
    return Diff(
        path="file0.txt",
        text=(
            "diff --git a/file0.txt b/file0.txt\n"
            "--- a/file0.txt\n"
            "+++ b/file0.txt\n"
            "@@ -1 +1 @@\n"
            "-old\n"
            "+new\n"
        ),
        base_commit_hash=base.hash,
    )


def open_comparison_window(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    comparison: CommitComparison | None = None,
    comparison_diff: Diff | None = None,
    comparison_gate: threading.Event | None = None,
    comparison_started: threading.Event | None = None,
    comparison_diff_gate: threading.Event | None = None,
    comparison_diff_started: threading.Event | None = None,
    comparison_error: BaseException | None = None,
) -> tuple[MainWindow, RepositoryController, Commit, Commit]:
    base, target, default_comparison = comparison_fixture()
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=target.hash),
        commits=(target, base),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=target.hash,
            ),
        ),
        comparison=comparison if comparison is not None else default_comparison,
        comparison_diff=(
            comparison_diff
            if comparison_diff is not None
            else comparison_diff_fixture(base)
        ),
        comparison_gate=comparison_gate,
        comparison_started=comparison_started,
        comparison_diff_gate=comparison_diff_gate,
        comparison_diff_started=comparison_diff_started,
        comparison_error=comparison_error,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.resize(1280, 800)
    window.show()
    window.start_screen.open_button.click()
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None
        and window.workspace_page.graph_view.commit_count == 2,
    )
    return window, controller, base, target


def test_compare_base_selection_updates_top_bar_and_graph(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, base, _ = open_comparison_window(qt_app, tmp_path, monkeypatch)
    graph = window.workspace_page.graph_view
    top_bar = window.workspace_page.top_bar
    try:
        graph.compare_base_requested.emit(base.hash)
        qt_app.processEvents()

        assert window._compare_base_hash == base.hash
        assert graph.compare_base_hash == base.hash
        assert graph._node_items[base.hash].is_compare_base
        assert not top_bar.compare_base_indicator.isHidden()
        assert top_bar.compare_base_label.text() == f"A: {base.short_hash}"

        top_bar.compare_base_reset_button.click()
        qt_app.processEvents()

        assert window._compare_base_hash is None
        assert graph.compare_base_hash is None
        assert not graph._node_items[base.hash].is_compare_base
        assert top_bar.compare_base_indicator.isHidden()
        assert window.comparison_overlay.isHidden()
    finally:
        window.close()


def test_compare_with_a_opens_comparison_and_diff_with_direction(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, controller, base, target = open_comparison_window(
        qt_app, tmp_path, monkeypatch
    )
    overlay = window.comparison_overlay
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(target.hash)
        wait_until(qt_app, lambda: overlay.comparison is not None)

        assert not overlay.isHidden()
        assert overlay.base_commit is not None
        assert overlay.target_commit is not None
        assert overlay.base_commit.hash == base.hash
        assert overlay.target_commit.hash == target.hash
        assert overlay.files_tree.topLevelItemCount() == 2
        assert "Файлов: 2" in overlay.summary_label.text()
        assert "Бинарных файлов: 1" in overlay.summary_label.text()
        assert controller._diff_service.compare_calls == [
            (base.hash, target.hash)
        ]

        overlay.files_tree.setCurrentItem(overlay.files_tree.topLevelItem(0))
        overlay.open_diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )

        base_text = window.diff_overlay.diff_view.base_label.text()
        header = window.diff_overlay.diff_view.header_label.text()
        assert window._diff_overlay_kind == "comparison"
        assert "A → B" in base_text
        assert base.short_hash in base_text
        assert target.short_hash in base_text
        assert "A (" in header and "B (" in header
        assert "родител" not in base_text.lower()
        assert "родител" not in header.lower()
        assert "+new" in window.diff_overlay.diff_view.text

        # Закрытие окна сравнения закрывает и открытый diff сравнения.
        overlay.close_button.click()
        qt_app.processEvents()
        assert overlay.isHidden()
        assert window.diff_overlay.isHidden()
    finally:
        window.close()


def test_compare_commit_with_itself_is_rejected_in_ui(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, controller, base, _ = open_comparison_window(
        qt_app, tmp_path, monkeypatch
    )
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(base.hash)
        qt_app.processEvents()

        assert controller._diff_service.compare_calls == []
        assert window.comparison_overlay.isHidden()
        assert "с самим собой" in window.statusBar().currentMessage()
    finally:
        window.close()


def test_equal_trees_show_no_changes(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = CommitComparison(
        files=(),
        summary=DiffSummary(
            changed_files=0, additions=0, deletions=0, binary_files=0
        ),
    )
    window, _, base, target = open_comparison_window(
        qt_app, tmp_path, monkeypatch, comparison=empty
    )
    overlay = window.comparison_overlay
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(target.hash)
        wait_until(qt_app, lambda: overlay.comparison is not None)

        assert overlay.files_tree.topLevelItemCount() == 0
        assert overlay.summary_label.text() == "Изменений нет"
        assert not overlay.open_diff_button.isEnabled()
    finally:
        window.close()


def test_stale_comparison_result_is_dropped_after_overlay_close(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    started = threading.Event()
    window, controller, base, target = open_comparison_window(
        qt_app,
        tmp_path,
        monkeypatch,
        comparison_gate=gate,
        comparison_started=started,
    )
    overlay = window.comparison_overlay
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(target.hash)
        wait_until(qt_app, started.is_set)

        overlay.close_button.click()
        qt_app.processEvents()
        assert overlay.isHidden()

        gate.set()
        wait_until(
            qt_app, lambda: "commit-comparison" not in controller.active_task_names()
        )
        qt_app.processEvents()

        assert overlay.isHidden()
        assert overlay.comparison is None
        assert window._comparison_base is None
    finally:
        gate.set()
        window.close()


def test_repository_close_resets_compare_point_and_overlay(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, controller, base, target = open_comparison_window(
        qt_app, tmp_path, monkeypatch
    )
    overlay = window.comparison_overlay
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(target.hash)
        wait_until(qt_app, lambda: overlay.comparison is not None)

        controller.close_repository()
        qt_app.processEvents()

        assert overlay.isHidden()
        assert graph.compare_base_hash is None
        assert window.workspace_page.top_bar.compare_base_indicator.isHidden()
        assert window._compare_base_hash is None
    finally:
        window.close()


def test_stale_comparison_diff_is_dropped_after_overlay_close(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    started = threading.Event()
    window, controller, base, target = open_comparison_window(
        qt_app,
        tmp_path,
        monkeypatch,
        comparison_diff_gate=gate,
        comparison_diff_started=started,
    )
    overlay = window.comparison_overlay
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(target.hash)
        wait_until(qt_app, lambda: overlay.comparison is not None)

        overlay.files_tree.setCurrentItem(overlay.files_tree.topLevelItem(0))
        overlay.open_diff_button.click()
        wait_until(qt_app, started.is_set)
        assert not window.diff_overlay.isHidden()

        overlay.close_button.click()
        qt_app.processEvents()
        assert overlay.isHidden()
        assert window.diff_overlay.isHidden()

        gate.set()
        wait_until(
            qt_app,
            lambda: "comparison-file-diff" not in controller.active_task_names(),
        )
        qt_app.processEvents()

        assert window.diff_overlay.isHidden(), "поздний diff не открывает overlay"
        assert window._diff_overlay_kind is None
    finally:
        gate.set()
        window.close()


def test_comparison_failure_shows_error_state(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = GitCommandError(128, command=("git", "diff"))
    window, _, base, target = open_comparison_window(
        qt_app,
        tmp_path,
        monkeypatch,
        comparison_error=error,
    )
    window._show_error = lambda *args, **kwargs: None
    overlay = window.comparison_overlay
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(target.hash)
        wait_until(
            qt_app,
            lambda: "Не удалось сравнить" in overlay.status_label.text(),
        )

        assert not overlay.isHidden()
        assert overlay.files_tree.topLevelItemCount() == 0
        from git_visualizer.presentation.theme import colors
        assert colors()["delete_text"] in overlay.status_label.styleSheet()
    finally:
        window.close()


def test_switching_file_ignores_late_diff_of_previous_file(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    started = threading.Event()
    window, controller, base, target = open_comparison_window(
        qt_app,
        tmp_path,
        monkeypatch,
        comparison_diff_gate=gate,
        comparison_diff_started=started,
    )
    overlay = window.comparison_overlay
    graph = window.workspace_page.graph_view
    try:
        graph.compare_base_requested.emit(base.hash)
        graph.compare_with_base_requested.emit(target.hash)
        wait_until(qt_app, lambda: overlay.comparison is not None)

        first = overlay.files_tree.topLevelItem(0)
        second = overlay.files_tree.topLevelItem(1)
        overlay.files_tree.setCurrentItem(first)
        overlay.open_diff_button.click()
        wait_until(qt_app, started.is_set)

        overlay.files_tree.setCurrentItem(second)
        overlay.open_diff_button.click()

        gate.set()
        wait_until(
            qt_app,
            lambda: "comparison-file-diff" not in controller.active_task_names(),
        )
        qt_app.processEvents()

        assert not window.diff_overlay.isHidden()
        assert second.text(0) in window.diff_overlay.diff_view.header_label.text()
        assert first.text(0) not in window.diff_overlay.diff_view.header_label.text()
    finally:
        gate.set()
        window.close()


# --- история файла (FR-HIST-10) ---


def file_history_entries(merge: Commit | None = None) -> tuple[FileHistoryEntry, ...]:
    """Записи истории: правка, переименование и (по желанию) merge без статуса."""
    older = make_commit("older", subject="Старая правка")
    renamed = make_commit("renamed", subject="Переименование", parents=(older.hash,))
    edited = make_commit("edited", subject="Правка файла", parents=(renamed.hash,))
    entries = [
        FileHistoryEntry(
            commit=edited,
            change_type=FileChangeType.MODIFIED,
            path="file.txt",
        ),
        FileHistoryEntry(
            commit=renamed,
            change_type=FileChangeType.RENAMED,
            path="file.txt",
            old_path="old file.txt",
        ),
        FileHistoryEntry(
            commit=older,
            change_type=FileChangeType.ADDED,
            path="old file.txt",
        ),
    ]
    if merge is not None:
        entries.insert(
            0,
            FileHistoryEntry(
                commit=merge,
                change_type=None,
                path="file.txt",
            ),
        )
    return tuple(entries)


def open_file_history_window(
    qt_app,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    file_history: tuple[FileHistoryEntry, ...] | None = None,
    file_history_error: BaseException | None = None,
    file_history_gate: threading.Event | None = None,
    file_history_started: threading.Event | None = None,
    diff: Diff | None = None,
) -> tuple[MainWindow, RepositoryController, Commit, FakeHistoryService]:
    commit = make_commit("start", subject="Стартовый коммит")
    history = FakeHistoryService(
        (commit,),
        file_history=(
            file_history if file_history is not None else file_history_entries()
        ),
        file_history_error=file_history_error,
        file_history_gate=file_history_gate,
        file_history_started=file_history_started,
    )
    controller, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=commit.hash,
            ),
        ),
        files=(FileChange(path="file.txt", change_type=FileChangeType.MODIFIED),),
        diff=diff
        or Diff(
            path="file.txt",
            text="@@ -1 +1 @@\n-old\n+new\n",
            base_commit_hash=commit.hash,
        ),
        history=history,
    )
    patch_folder_dialog(monkeypatch, tmp_path)
    window = MainWindow(controller, memory_settings())
    window.resize(1280, 800)
    window.show()
    window.start_screen.open_button.click()
    wait_until(
        qt_app,
        lambda: window.workspace_page.workspace_data is not None,
    )
    return window, controller, commit, history


def request_file_history(qt_app, window: MainWindow, commit: Commit) -> None:
    """Открывает историю через меню списка файлов выбранного коммита."""
    details = window.workspace_page.details_panel
    window.workspace_page.graph_view.commit_selected.emit(commit.hash)
    wait_until(
        qt_app,
        lambda: bool(details.files) and details.current_commit is not None,
    )
    menu = details.build_files_menu(details.files[0])
    action = next(
        item for item in menu.actions() if item.text() == "История файла"
    )
    action.trigger()


def test_file_history_menu_action_is_available_only_for_a_file(qt_app) -> None:
    from git_visualizer.presentation.widgets.commit_details_panel import (
        CommitDetailsPanel,
    )

    panel = CommitDetailsPanel()
    try:
        empty_action = next(
            item
            for item in panel.build_files_menu(None).actions()
            if item.text() == "История файла"
        )
        assert empty_action.isEnabled() is False

        change = FileChange(path="file.txt", change_type=FileChangeType.MODIFIED)
        action = next(
            item
            for item in panel.build_files_menu(change).actions()
            if item.text() == "История файла"
        )
        assert action.isEnabled() is True

        emitted: list[FileChange] = []
        panel.file_history_requested.connect(emitted.append)
        action.trigger()
        assert emitted == [change]
    finally:
        panel.close()


def test_file_history_opens_from_the_file_context_menu(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, commit, history = open_file_history_window(
        qt_app, tmp_path, monkeypatch
    )
    overlay = window.file_history_overlay
    try:
        request_file_history(qt_app, window, commit)
        wait_until(qt_app, lambda: bool(overlay.entries))

        # Стартовый коммит и путь переданы именно из выбранной строки файла.
        assert history.file_history_requests[0][:2] == (commit.hash, "file.txt")
        assert overlay.start_commit == commit
        assert overlay.path == "file.txt"
        assert not overlay.isHidden()
        assert overlay.entries_tree.topLevelItemCount() == 3
        assert overlay.entries_tree.topLevelItem(1).text(5) == (
            "old file.txt → file.txt"
        )
    finally:
        window.close()


def test_file_history_entry_opens_historical_diff_with_commit_and_base(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, commit, _ = open_file_history_window(
        qt_app, tmp_path, monkeypatch
    )
    overlay = window.file_history_overlay
    try:
        request_file_history(qt_app, window, commit)
        wait_until(qt_app, lambda: bool(overlay.entries))

        overlay.entries_tree.setCurrentItem(overlay.entries_tree.topLevelItem(0))
        overlay.open_diff_button.click()
        wait_until(
            qt_app,
            lambda: not window.diff_overlay.isHidden()
            and bool(window.diff_overlay.diff_view.text),
        )

        header = window.diff_overlay.diff_view.header_label.text()
        base_text = window.diff_overlay.diff_view.base_label.text()
        entry_commit = overlay.entries[0].commit
        assert entry_commit.short_hash in header
        assert "Исторический diff" in base_text
        assert entry_commit.short_hash in base_text
        assert "file.txt" in header

        # Закрытие diff возвращает к списку истории, не снимая выбор файла.
        window.diff_overlay.close_button.click()
        qt_app.processEvents()
        assert window.diff_overlay.isHidden()
        assert not overlay.isHidden()
    finally:
        window.close()


def test_file_history_merge_entry_has_no_diff(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    merge = make_commit(
        "merge-history", subject="Merge history", parents=("a" * 40, "b" * 40)
    )
    window, _, commit, _ = open_file_history_window(
        qt_app, tmp_path, monkeypatch, file_history=file_history_entries(merge)
    )
    overlay = window.file_history_overlay
    try:
        request_file_history(qt_app, window, commit)
        wait_until(qt_app, lambda: bool(overlay.entries))

        first = overlay.entries_tree.topLevelItem(0)
        assert first.text(4) == "изменение при слиянии"
        overlay.entries_tree.setCurrentItem(first)
        assert not overlay.open_diff_button.isEnabled()

        overlay.open_diff_button.click()
        qt_app.processEvents()
        assert window.diff_overlay.isHidden()
    finally:
        window.close()


def test_file_history_empty_result_shows_a_clear_state(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _, commit, _ = open_file_history_window(
        qt_app, tmp_path, monkeypatch, file_history=()
    )
    overlay = window.file_history_overlay
    try:
        request_file_history(qt_app, window, commit)
        wait_until(qt_app, lambda: not overlay.is_loading)

        assert not overlay.isHidden()
        assert overlay.entries == ()
        assert "нет истории" in overlay.status_label.text()
    finally:
        window.close()


def test_file_history_error_shows_error_state(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = GitCommandError(128, command=("git", "log"))
    window, _, commit, _ = open_file_history_window(
        qt_app, tmp_path, monkeypatch, file_history_error=error
    )
    window._show_error = lambda *args, **kwargs: None
    overlay = window.file_history_overlay
    try:
        request_file_history(qt_app, window, commit)
        wait_until(
            qt_app,
            lambda: "Не удалось загрузить историю файла"
            in overlay.status_label.text(),
        )

        assert not overlay.isHidden()
        assert overlay.entries_tree.topLevelItemCount() == 0
        from git_visualizer.presentation.theme import colors
        assert colors()["delete_text"] in overlay.status_label.styleSheet()
    finally:
        window.close()


def test_file_history_is_invalidated_by_commit_change_and_repository_close(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, controller, commit, _ = open_file_history_window(
        qt_app, tmp_path, monkeypatch
    )
    overlay = window.file_history_overlay
    try:
        request_file_history(qt_app, window, commit)
        wait_until(qt_app, lambda: bool(overlay.entries))
        assert not overlay.isHidden()

        other = make_commit("other", subject="Другой коммит")
        window.workspace_page.graph_view.commit_selected.emit(other.hash)
        qt_app.processEvents()
        assert overlay.isHidden(), "смена стартового коммита отменяет историю"

        request_file_history(qt_app, window, commit)
        wait_until(qt_app, lambda: bool(overlay.entries))
        controller.close_repository()
        qt_app.processEvents()
        assert overlay.isHidden(), "закрытие репозитория отменяет историю"
    finally:
        window.close()


def test_stale_file_history_page_is_dropped_after_a_new_request(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    started = threading.Event()
    window, _, commit, _ = open_file_history_window(
        qt_app,
        tmp_path,
        monkeypatch,
        file_history_gate=gate,
        file_history_started=started,
    )
    overlay = window.file_history_overlay
    try:
        request_file_history(qt_app, window, commit)
        wait_until(qt_app, started.is_set)

        # Пока запрос выполняется, пользователь выбирает другой файл: история
        # прежнего файла отменяется, поздний результат не попадает в окно.
        window.workspace_page.file_selected.emit(
            commit.hash,
            FileChange(path="other.txt", change_type=FileChangeType.MODIFIED),
        )
        qt_app.processEvents()
        assert overlay.isHidden()

        gate.set()
        wait_until(
            qt_app,
            lambda: "file-history" not in window.controller.active_task_names(),
        )
        qt_app.processEvents()

        assert overlay.isHidden()
        assert overlay.entries == ()
    finally:
        gate.set()
        window.close()
