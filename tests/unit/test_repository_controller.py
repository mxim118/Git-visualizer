"""Unit-С‚РµСЃС‚С‹ РєРѕРЅС‚СЂРѕР»Р»РµСЂР°: С„РѕРЅРѕРІС‹Рµ Р·Р°РґР°С‡Рё, СЃРѕСЃС‚РѕСЏРЅРёРµ Рё СЃРёРіРЅР°Р»С‹."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY,
    InitConfirmationRequiredError,
    NotAGitRepositoryError,
    UpstreamNotConfiguredError,
)
from git_visualizer.application.services.git_environment_service import GitEnvironment
from git_visualizer.application.services.changes_service import PartialStageResult
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.history_service import (
    DEFAULT_HISTORY_LIMIT,
    FileHistoryPage,
    HistoryPage,
)
from git_visualizer.application.services.remote_service import (
    RemoteConfigurationResult,
    RemoteOperationResult,
)
from git_visualizer.application.services.identity_service import (
    IdentityUpdateResult,
)
from git_visualizer.domain.enums import (
    ConflictType,
    FileChangeType,
    IdentityScope,
    PatchDirection,
    RefKind,
)
from git_visualizer.domain.models.operation import (
    GitOperationKind,
    GitOperationState,
)
from git_visualizer.domain.models import (
    Branch,
    BranchTrackingStatus,
    ChangedFile,
    Commit,
    Diff,
    FileChange,
    FileHistoryEntry,
    GitIdentity,
    GitIdentityValue,
    Remote,
    Repository,
    StashEntry,
    Tag,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitNotFoundError
from git_visualizer.presentation.controllers.repository_controller import (
    CommitSearchResults,
    RepositoryController,
    WorkspaceData,
)
from git_visualizer.presentation.workers.task_runner import TaskFailure

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_commit(
    label: str,
    *,
    subject: str = "Subject",
    parents: tuple[str, ...] = (),
) -> Commit:
    commit_hash = label.ljust(40, "0")
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=parents,
        author_name="Test Author",
        author_email="author@example.com",
        authored_at=NOW,
        committer_name="Test Author",
        committer_email="author@example.com",
        committed_at=NOW,
        subject=subject,
        body="",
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


def _first_parent(commit: Commit) -> str | None:
    return commit.parent_hashes[0] if commit.parent_hashes else None


class FakeEnvironmentService:
    def __init__(
        self,
        *,
        environment: GitEnvironment | None = None,
        error: BaseException | None = None,
    ) -> None:
        self._environment = environment or GitEnvironment(
            version=(2, 54, 0), raw_version="git version 2.54.0"
        )
        self._error = error

    def check(self) -> GitEnvironment:
        if self._error is not None:
            raise self._error
        return self._environment


class FakeRepositoryService:
    def __init__(
        self,
        repository: Repository,
        *,
        remotes: tuple[Remote, ...] = (),
        error: BaseException | None = None,
        init_confirmation_error: BaseException | None = None,
        init_error: BaseException | None = None,
    ) -> None:
        self.repository = repository
        self.remotes = remotes
        self.error = error
        self.init_confirmation_error = init_confirmation_error
        self.init_error = init_error
        self.open_paths: list[str] = []
        self.init_requests: list[tuple[str, bool]] = []

    def open_repository(self, path: str) -> Repository:
        self.open_paths.append(path)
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
        commits: tuple[Commit, ...] = (),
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
        self.limits: list[int] = []
        self.skips: list[int] = []
        self.search_requests: list[tuple[str, int, int]] = []
        self.file_history_requests: list[tuple[str, str, int, int]] = []

    def get_history(
        self, repository: Repository, *, limit: int, skip: int = 0
    ) -> HistoryPage:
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



class FakeBranchService:
    def __init__(
        self,
        branches: tuple[Branch, ...],
        tracking_statuses: dict[str, object] | None = None,
    ) -> None:
        self.branches = branches
        self.tracking_statuses = tracking_statuses or {}
        self.created: list[tuple[str, str | None]] = []
        self.switched: list[str] = []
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

    def create_branch(
        self, repository: Repository, name: str, *, start_point: str | None = None
    ) -> None:
        self.created.append((name, start_point))

    def switch_branch(self, repository: Repository, name: str) -> None:
        self.switched.append(name)

    def create_tracking_branch(
        self, repository: Repository, remote_branch: str, local_name: str
    ) -> None:
        self.tracking_created.append((remote_branch, local_name))

    def set_upstream(
        self, repository: Repository, branch_name: str, upstream: str
    ) -> None:
        self.upstreams_set.append((branch_name, upstream))

    def unset_upstream(self, repository: Repository, branch_name: str) -> None:
        self.upstreams_unset.append(branch_name)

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


class FakeDiffService:
    def __init__(
        self,
        files: tuple[FileChange, ...] = (),
        diff: Diff | None = None,
        *,
        files_error: BaseException | None = None,
        diff_error: BaseException | None = None,
    ) -> None:
        self.files = files
        self.diff = diff
        self.files_error = files_error
        self.diff_error = diff_error
        self.file_requests: list[tuple[str, str | None]] = []
        self.diff_requests: list[tuple[str, str]] = []

    def get_commit_files(
        self, repository: Repository, commit: Commit
    ) -> tuple[FileChange, ...]:
        self.file_requests.append((commit.hash, _first_parent(commit)))
        if self.files_error is not None:
            raise self.files_error
        return self.files

    def get_file_diff(
        self, repository: Repository, commit: Commit, file_change: FileChange
    ) -> Diff:
        self.diff_requests.append((commit.hash, file_change.path))
        if self.diff_error is not None:
            raise self.diff_error
        assert self.diff is not None
        return self.diff


class FakeChangesService:
    def __init__(
        self,
        changes: tuple[ChangedFile, ...] = (),
        diff: Diff | None = None,
        *,
        changes_error: BaseException | None = None,
        diff_error: BaseException | None = None,
        operation_error: BaseException | None = None,
        gate: threading.Event | None = None,
        started: threading.Event | None = None,
    ) -> None:
        self.changes = changes
        self.diff = diff
        self.changes_error = changes_error
        self.diff_error = diff_error
        self.operation_error = operation_error
        self._gate = gate
        self._started = started
        self.after_discard: tuple[ChangedFile, ...] | None = None
        self.status_requests = 0
        self.diff_requests: list[tuple[str, bool]] = []
        self.partial_diff_requests: list[tuple[str, bool]] = []
        self.stage_requests: list[ChangedFile] = []
        self.unstage_requests: list[ChangedFile] = []
        self.stage_all_requests = 0
        self.unstage_all_requests = 0
        self.discard_requests: list[ChangedFile] = []
        self.hunk_requests: list[tuple[str, int, str]] = []
        self.hunk_result: PartialStageResult | None = None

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
        """Контроллер грузит worktree diff через partial-вариант сервиса."""
        self.partial_diff_requests.append((changed_file.path, staged))
        return self.get_file_diff(repository, changed_file, staged=staged)

    def _raise_operation_error(self) -> None:
        if self._started is not None:
            self._started.set()
        if self._gate is not None:
            assert self._gate.wait(5.0)
        if self.operation_error is not None:
            raise self.operation_error

    def stage_hunk(
        self,
        repository: Repository,
        changed_file: ChangedFile,
        *,
        hunk_index: int,
        source_fingerprint: str,
    ) -> PartialStageResult:
        self.hunk_requests.append(
            ("stage", hunk_index, source_fingerprint)
        )
        self._raise_operation_error()
        assert self.hunk_result is not None
        return self.hunk_result

    def unstage_hunk(
        self,
        repository: Repository,
        changed_file: ChangedFile,
        *,
        hunk_index: int,
        source_fingerprint: str,
    ) -> PartialStageResult:
        self.hunk_requests.append(
            ("unstage", hunk_index, source_fingerprint)
        )
        self._raise_operation_error()
        assert self.hunk_result is not None
        return self.hunk_result

    def stage_file(
        self, repository: Repository, changed_file: ChangedFile
    ) -> None:
        self.stage_requests.append(changed_file)
        self._raise_operation_error()

    def stage_files(
        self, repository: Repository, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        for changed_file in changed_files:
            self.stage_requests.append(changed_file)
        self._raise_operation_error()

    def unstage_file(
        self, repository: Repository, changed_file: ChangedFile
    ) -> None:
        self.unstage_requests.append(changed_file)
        self._raise_operation_error()

    def unstage_files(
        self, repository: Repository, changed_files: tuple[ChangedFile, ...]
    ) -> None:
        for changed_file in changed_files:
            self.unstage_requests.append(changed_file)
        self._raise_operation_error()

    def stage_all(self, repository: Repository) -> None:
        self.stage_all_requests += 1
        self._raise_operation_error()

    def unstage_all(self, repository: Repository) -> None:
        self.unstage_all_requests += 1
        self._raise_operation_error()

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

    # Stash-операции нужны общему тесту блокировки всех записей; guard
    # отклоняет их до вызова, поэтому тела остаются пустыми.
    def create_stash(self, repository: Repository, message: str) -> None:
        self._raise_operation_error()

    def apply_stash(self, repository: Repository, entry) -> None:
        self._raise_operation_error()

    def pop_stash(self, repository: Repository, entry):
        self._raise_operation_error()
        return None

    def get_stashes(self, repository: Repository) -> tuple[StashEntry, ...]:
        return ()

    def drop_stash(self, repository: Repository, entry) -> None:
        self._raise_operation_error()


class FakeCommitService:
    def check_revert_destination(self, repository: Repository) -> None:
        pass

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
        self.requests: list[str] = []

    def commit(self, repository: Repository, message: str) -> None:
        self.requests.append(message)
        if self._started is not None:
            self._started.set()
        if self._gate is not None:
            assert self._gate.wait(5.0)
        if self.error is not None:
            raise self.error


class FakeRemoteService:
    def __init__(
        self,
        *,
        error: BaseException | None = None,
        configuration_error: BaseException | None = None,
        remotes: tuple[Remote, ...] = (Remote(name="origin"),),
        gate: threading.Event | None = None,
        started: threading.Event | None = None,
    ) -> None:
        self.error = error
        self.configuration_error = configuration_error
        self.remotes = remotes
        self._gate = gate
        self._started = started
        self.fetch_requests: list[str] = []
        self.fetch_tags_requests: list[bool] = []
        self.pull_requests = 0
        self.push_requests = 0
        self.initial_push_requests: list[str] = []
        self.pushed_tags: list[tuple[str, str]] = []
        self.deleted_tags: list[tuple[str, str]] = []
        self.add_requests: list[tuple[str, str]] = []
        self.edit_requests: list[tuple[str, str, str]] = []
        self.remove_requests: list[str] = []

    def _wait(self) -> None:
        if self._started is not None:
            self._started.set()
        if self._gate is not None:
            assert self._gate.wait(5.0)

    def _configuration_result(
        self,
        operation: str,
        *,
        remote_name: str,
        new_name: str | None = None,
    ) -> RemoteConfigurationResult:
        if self._started is not None:
            self._started.set()
        if self._gate is not None:
            assert self._gate.wait(5.0)
        if self.configuration_error is not None:
            raise self.configuration_error
        return RemoteConfigurationResult(
            operation=operation,
            remote_name=remote_name,
            new_name=new_name,
            remotes=self.remotes,
        )

    def add_remote(
        self, repository: Repository, name: str, url: str
    ) -> RemoteConfigurationResult:
        self.add_requests.append((name, url))
        return self._configuration_result("add", remote_name=name)

    def edit_remote(
        self,
        repository: Repository,
        name: str,
        *,
        new_name: str,
        url: str,
    ) -> RemoteConfigurationResult:
        self.edit_requests.append((name, new_name, url))
        return self._configuration_result(
            "edit", remote_name=name, new_name=new_name
        )

    def remove_remote(
        self, repository: Repository, name: str
    ) -> RemoteConfigurationResult:
        self.remove_requests.append(name)
        return self._configuration_result("remove", remote_name=name)

    def fetch(
        self, repository: Repository, remote_name: str, *, tags: bool = False
    ) -> RemoteOperationResult:
        self.fetch_requests.append(remote_name)
        self.fetch_tags_requests.append(tags)
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="fetch-tags" if tags else "fetch", remote=remote_name
        )

    def pull(self, repository: Repository) -> RemoteOperationResult:
        self.pull_requests += 1
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="pull",
            branch=repository.current_branch,
            upstream="origin/main",
        )

    def push(self, repository: Repository) -> RemoteOperationResult:
        self.push_requests += 1
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="push",
            branch=repository.current_branch,
            upstream="origin/main",
        )

    def push_initial(
        self, repository: Repository, remote_name: str
    ) -> RemoteOperationResult:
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

    def push_tag(
        self, repository: Repository, remote_name: str, tag_name: str
    ) -> RemoteOperationResult:
        self.pushed_tags.append((remote_name, tag_name))
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="push-tag", remote=remote_name, tag=tag_name
        )

    def delete_remote_tag(
        self, repository: Repository, remote_name: str, tag_name: str
    ) -> RemoteOperationResult:
        self.deleted_tags.append((remote_name, tag_name))
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="delete-tag", remote=remote_name, tag=tag_name
        )

    def delete_remote_branch(
        self, repository: Repository, remote_name: str, branch_name: str
    ) -> RemoteOperationResult:
        self._wait()
        if self.error is not None:
            raise self.error
        return RemoteOperationResult(
            operation="delete-branch",
            remote=remote_name,
            branch=branch_name,
        )


class FakeIdentityService:
    def __init__(
        self,
        *,
        identity: GitIdentity | None = None,
        read_error: BaseException | None = None,
        update_error: BaseException | None = None,
    ) -> None:
        self.identity = identity or GitIdentity(
            local=GitIdentityValue(),
            global_scope=GitIdentityValue(
                name="Global", email="global@example.com"
            ),
            effective=GitIdentityValue(
                name="Global", email="global@example.com"
            ),
        )
        self.read_error = read_error
        self.update_error = update_error
        self.read_requests = 0
        self.updates: list[tuple[IdentityScope, str, str]] = []

    def read(self, repository: Repository) -> GitIdentity:
        self.read_requests += 1
        if self.read_error is not None:
            raise self.read_error
        return self.identity

    def update_local(
        self, repository: Repository, *, name: str, email: str
    ) -> IdentityUpdateResult:
        self.updates.append((IdentityScope.LOCAL, name, email))
        if self.update_error is not None:
            raise self.update_error
        return IdentityUpdateResult(
            scope=IdentityScope.LOCAL, identity=self.identity
        )

    def update_global(
        self, repository: Repository, *, name: str, email: str
    ) -> IdentityUpdateResult:
        self.updates.append((IdentityScope.GLOBAL, name, email))
        if self.update_error is not None:
            raise self.update_error
        return IdentityUpdateResult(
            scope=IdentityScope.GLOBAL, identity=self.identity
        )


class FakeGitOperationService:
    """Состояние операции и snapshot для unit-тестов контроллера."""

    def __init__(
        self,
        changes_service,
        *,
        state=None,
        snapshot_error: BaseException | None = None,
        operation_error: BaseException | None = None,
        resolved: bool = True,
        operation_snapshot=None,
    ) -> None:
        self.changes_service = changes_service
        self.state = state
        self.snapshot_error = snapshot_error
        self.operation_error = operation_error
        self.resolved = resolved
        self.operation_snapshot = operation_snapshot
        self.snapshot_requests = 0
        self.continue_requests = 0
        self.skip_requests = 0
        self.abort_requests = 0
        self.mark_requests: list[str] = []

    def get_snapshot(self, repository: Repository, *, known_changes=None):
        from git_visualizer.application.services.operation_service import (
            GitOperationSnapshot,
        )

        self.snapshot_requests += 1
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
        snapshot = self.operation_snapshot or self.get_snapshot(repository)
        return ConflictResolutionResult(
            path=path, resolved=self.resolved, snapshot=snapshot
        )

    def continue_operation(self, repository: Repository, *, expected_kind=None):
        return self._run_operation(repository, "continue")

    def skip_operation(self, repository: Repository, *, expected_kind=None):
        return self._run_operation(repository, "skip")

    def abort_operation(self, repository: Repository, *, expected_kind=None):
        return self._run_operation(repository, "abort")

    def _run_operation(self, repository: Repository, action: str):
        from git_visualizer.application.services.operation_service import (
            GitOperationSnapshot,
        )

        if action == "continue":
            self.continue_requests += 1
        elif action == "skip":
            self.skip_requests += 1
        else:
            self.abort_requests += 1
        if self.operation_error is not None:
            raise self.operation_error
        if self.operation_snapshot is not None:
            return self.operation_snapshot
        self.state = None
        return GitOperationSnapshot(
            changes=(
                self.changes_service.get_status(repository)
                if hasattr(self.changes_service, "get_status")
                else ()
            ),
            state=None,
        )


def build_controller(
    *,
    repository: Repository,
    commits: tuple[Commit, ...] = (),
    branches: tuple[Branch, ...] = (),
    remotes: tuple[Remote, ...] = (),
    open_error: BaseException | None = None,
    init_confirmation_error: BaseException | None = None,
    init_error: BaseException | None = None,
    history: FakeHistoryService | None = None,
    files: tuple[FileChange, ...] = (),
    diff: Diff | None = None,
    files_error: BaseException | None = None,
    diff_error: BaseException | None = None,
    environment: GitEnvironment | None = None,
    environment_error: BaseException | None = None,
    changes_service: FakeChangesService | None = None,
    commit_service: FakeCommitService | None = None,
    remote_service: FakeRemoteService | None = None,
    identity_service: FakeIdentityService | None = None,
    history_limit: int = DEFAULT_HISTORY_LIMIT,
    branch_service: FakeBranchService | None = None,
    tag_service: FakeTagService | None = None,
    operation_service: FakeGitOperationService | None = None,
    tags: tuple[Tag, ...] = (),
) -> tuple[
    RepositoryController,
    FakeRepositoryService,
    FakeHistoryService,
    FakeDiffService,
]:
    history_service = history or FakeHistoryService(commits)
    repository_service = FakeRepositoryService(
        repository,
        remotes=remotes,
        error=open_error,
        init_confirmation_error=init_confirmation_error,
        init_error=init_error,
    )
    diff_service = FakeDiffService(
        files, diff, files_error=files_error, diff_error=diff_error
    )
    fake_changes = changes_service or FakeChangesService()
    operation_service = operation_service or FakeGitOperationService(fake_changes)
    controller = RepositoryController(
        repository_service=repository_service,
        history_service=history_service,
        branch_service=branch_service or FakeBranchService(branches),
        tag_service=tag_service or FakeTagService(tags),
        graph_service=GraphService(),
        diff_service=diff_service,
        changes_service=fake_changes,
        commit_service=commit_service or FakeCommitService(),
        operation_service=operation_service,
        remote_service=remote_service or FakeRemoteService(),
        identity_service=identity_service or FakeIdentityService(),
        git_environment_service=FakeEnvironmentService(
            environment=environment, error=environment_error
        ),
        history_limit=history_limit,
    )
    return controller, repository_service, history_service, diff_service


def wait_until(
    qt_app,
    predicate: Callable[[], bool],
    *,
    timeout: float = 5.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("СѓСЃР»РѕРІРёРµ РЅРµ РІС‹РїРѕР»РЅРёР»РѕСЃСЊ Р·Р° РѕС‚РІРµРґС‘РЅРЅРѕРµ РІСЂРµРјСЏ")
        qt_app.processEvents()
        time.sleep(0.005)
    qt_app.processEvents()


def test_git_environment_is_checked_in_background(qt_app) -> None:
    environment = GitEnvironment(version=(2, 54, 0), raw_version="git version 2.54.0")
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None),
        environment=environment,
    )
    ready: list[GitEnvironment] = []
    failed: list[TaskFailure] = []
    controller.git_environment_ready.connect(ready.append)
    controller.git_environment_failed.connect(failed.append)

    controller.check_git_environment()

    wait_until(qt_app, lambda: bool(ready or failed))
    assert ready == [environment]
    assert failed == []
    controller.wait_for_done()


def test_git_environment_failure_is_reported(qt_app) -> None:
    error = GitNotFoundError("git")
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None),
        environment_error=error,
    )
    failed: list[TaskFailure] = []
    controller.git_environment_failed.connect(failed.append)

    controller.check_git_environment()

    wait_until(qt_app, lambda: bool(failed))
    assert failed[0].exception is error
    controller.wait_for_done()


def test_init_repository_reports_signals_and_loads_workspace(
    qt_app, tmp_path: Path
) -> None:
    repository = make_repository(tmp_path, head_commit=None, name="new")
    controller, repository_service, _, _ = build_controller(
        repository=repository
    )
    started: list[str] = []
    initialized: list[Repository] = []
    loaded: list[WorkspaceData] = []
    controller.repository_init_started.connect(started.append)
    controller.repository_initialized.connect(initialized.append)
    controller.repository_loaded.connect(loaded.append)

    controller.init_repository(str(tmp_path))

    wait_until(qt_app, lambda: bool(loaded))
    assert repository_service.init_requests == [(str(tmp_path), False)]
    assert started == [str(tmp_path)]
    assert initialized == [repository]
    assert loaded[0].repository is repository
    assert controller.repository is repository
    controller.wait_for_done()


def test_init_repository_confirmation_is_reported_without_opening(
    qt_app, tmp_path: Path
) -> None:
    error = InitConfirmationRequiredError(
        path=tmp_path, reason=INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY
    )
    controller, repository_service, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None),
        init_confirmation_error=error,
    )
    failures: list[TaskFailure] = []
    controller.init_failed.connect(failures.append)

    controller.init_repository(str(tmp_path))

    wait_until(qt_app, lambda: bool(failures))
    assert failures[0].exception is error
    assert repository_service.init_requests == [(str(tmp_path), False)]
    assert controller.repository is None
    controller.wait_for_done()


def test_open_repository_loads_workspace_data(qt_app, tmp_path: Path) -> None:
    old = make_commit("old")
    new = make_commit("new", parents=(old.hash,))
    repository = make_repository(tmp_path, head_commit=new.hash, name="demo")
    branches = (
        Branch(name="main", is_remote=False, is_current=True, commit_hash=new.hash),
        Branch(name="origin/main", is_remote=True, is_current=False, commit_hash=new.hash),
    )
    remotes = (Remote(name="origin", fetch_url="https://example.com/demo.git"),)
    controller, repository_service, _, _ = build_controller(
        repository=repository,
        commits=(new, old),
        branches=branches,
        remotes=remotes,
    )
    opened: list[Repository] = []
    loaded: list[WorkspaceData] = []
    controller.repository_opened.connect(opened.append)
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))

    wait_until(qt_app, lambda: bool(loaded))
    assert opened == [repository]
    assert repository_service.open_paths == [str(tmp_path)]
    assert controller.repository is repository

    data = loaded[0]
    assert data.repository is repository
    assert data.commits == (new, old)
    assert data.branches == branches
    assert data.remotes == remotes
    assert [node.commit_hash for node in data.layout.nodes] == [new.hash, old.hash]
    assert data.ref_labels[new.hash][0].name == "main"
    assert data.ref_labels[new.hash][0].is_current
    assert any(
        label.name == "origin/main" for label in data.ref_labels[new.hash]
    )
    assert controller.workspace is data
    controller.wait_for_done()


def test_open_repository_failure_is_reported_as_task_failure(
    qt_app, tmp_path: Path
) -> None:
    error = NotAGitRepositoryError("Path is not inside a Git repository", path=tmp_path)
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None),
        open_error=error,
    )
    failed: list[TaskFailure] = []
    opened: list[Repository] = []
    controller.open_failed.connect(failed.append)
    controller.repository_opened.connect(opened.append)

    controller.open_repository(str(tmp_path))

    wait_until(qt_app, lambda: bool(failed))
    assert failed[0].exception is error
    assert opened == []
    assert controller.repository is None
    controller.wait_for_done()


def test_history_failure_is_reported_without_repository_state(
    qt_app, tmp_path: Path
) -> None:
    error = GitCommandError(128, command=("git", "log"), stderr="fatal: bad object")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit="a" * 40),
        history=FakeHistoryService(error=error),
    )
    failed: list[TaskFailure] = []
    loaded: list[WorkspaceData] = []
    controller.load_failed.connect(failed.append)
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))

    wait_until(qt_app, lambda: bool(failed))
    assert failed[0].exception is error
    assert loaded == []
    assert controller.repository is not None
    assert controller.workspace is None
    controller.wait_for_done()


def test_refresh_reloads_workspace_and_blocks_parallel_load(qt_app, tmp_path: Path) -> None:
    old = make_commit("old")
    controller, _, history, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=old.hash),
        commits=(old,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=old.hash),
        ),
    )
    loaded: list[WorkspaceData] = []
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: len(loaded) == 1)

    new = make_commit("new")
    history.commits = (new, old)
    assert controller.refresh() is True
    assert controller.refresh() is False  # Р·Р°РіСЂСѓР·РєР° СѓР¶Рµ РёРґС‘С‚

    wait_until(qt_app, lambda: len(loaded) == 2)
    assert [commit.hash for commit in loaded[1].commits] == [new.hash, old.hash]
    controller.wait_for_done()


def test_commit_files_and_diff_are_loaded_for_first_parent(
    qt_app, tmp_path: Path
) -> None:
    first_parent = make_commit("first")
    second_parent = make_commit("second")
    merge = make_commit("merge", parents=(first_parent.hash, second_parent.hash))
    file_change = FileChange(
        path="src/файл с пробелом.py",
        change_type=FileChangeType.MODIFIED,
    )
    diff = Diff(
        path=file_change.path,
        text="--- a/file\n+++ b/file\n@@ -1 +1 @@\n-old\n+new\n",
        base_commit_hash=first_parent.hash,
    )
    controller, _, _, diff_service = build_controller(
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
        files=(file_change,),
        diff=diff,
    )
    opening = []
    files_loaded = []
    diff_loaded = []
    controller.commit_files_loading.connect(opening.append)
    controller.commit_files_loaded.connect(
        lambda commit_hash, files: files_loaded.append((commit_hash, files))
    )
    controller.file_diff_loaded.connect(
        lambda commit_hash, path, diff: diff_loaded.append((commit_hash, path, diff))
    )

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.load_commit_files(merge.hash) is True
    wait_until(qt_app, lambda: bool(files_loaded))
    assert opening == [merge.hash]
    assert files_loaded[0] == (merge.hash, (file_change,))
    assert diff_service.file_requests == [(merge.hash, first_parent.hash)]

    assert controller.load_file_diff(merge.hash, file_change) is True
    wait_until(qt_app, lambda: bool(diff_loaded))
    assert diff_loaded[0] == (merge.hash, file_change.path, diff)
    assert diff_service.diff_requests == [(merge.hash, file_change.path)]
    controller.wait_for_done()


def test_commit_files_error_and_diff_error_are_reported(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("commit")
    file_change = FileChange(path="file.txt", change_type=FileChangeType.ADDED)
    files_error = GitCommandError(128, command=("git", "diff-tree"))
    diff_error = GitCommandError(128, command=("git", "diff"))
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        files_error=files_error,
        diff_error=diff_error,
    )
    files_failed = []
    diff_failed = []
    controller.commit_files_failed.connect(
        lambda commit_hash, failure: files_failed.append((commit_hash, failure))
    )
    controller.file_diff_failed.connect(
        lambda commit_hash, path, failure: diff_failed.append(
            (commit_hash, path, failure)
        )
    )

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.load_commit_files(commit.hash) is True
    wait_until(qt_app, lambda: bool(files_failed))
    assert files_failed[0][0] == commit.hash
    assert files_failed[0][1].exception is files_error

    assert controller.load_file_diff(commit.hash, file_change) is True
    wait_until(qt_app, lambda: bool(diff_failed))
    failed_hash, failed_path, failure = diff_failed[0]
    assert failed_hash == commit.hash
    assert failed_path == file_change.path
    assert failure.exception is diff_error
    controller.wait_for_done()


def test_root_commit_requests_empty_tree_comparison(qt_app, tmp_path: Path) -> None:
    root = make_commit("root")
    file_change = FileChange(path="new file.txt", change_type=FileChangeType.ADDED)
    diff = Diff(path=file_change.path, text="new file\n", base_commit_hash=None)
    controller, _, _, diff_service = build_controller(
        repository=make_repository(tmp_path, head_commit=root.hash),
        commits=(root,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=root.hash),
        ),
        files=(file_change,),
        diff=diff,
    )
    loaded = []
    diff_loaded = []
    controller.commit_files_loaded.connect(
        lambda commit_hash, files: loaded.append((commit_hash, files))
    )
    controller.file_diff_loaded.connect(
        lambda commit_hash, path, diff: diff_loaded.append((commit_hash, path, diff))
    )

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    controller.load_commit_files(root.hash)
    wait_until(qt_app, lambda: bool(loaded))
    controller.load_file_diff(root.hash, file_change)
    wait_until(qt_app, lambda: bool(diff_loaded))

    assert diff_service.file_requests == [(root.hash, None)]
    assert diff_service.diff_requests == [(root.hash, file_change.path)]
    controller.wait_for_done()


def test_close_repository_ignores_late_background_result(qt_app, tmp_path: Path) -> None:
    gate = threading.Event()
    started = threading.Event()
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        history=FakeHistoryService((commit,), gate=gate, started=started),
    )
    opened: list[Repository] = []
    loaded: list[WorkspaceData] = []
    closed: list[bool] = []
    controller.repository_opened.connect(opened.append)
    controller.repository_loaded.connect(loaded.append)
    controller.repository_closed.connect(lambda: closed.append(True))

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: started.is_set())
    assert opened == [controller.repository]
    controller.close_repository()
    assert closed == [True]
    assert controller.repository is None

    gate.set()
    controller.wait_for_done()
    qt_app.processEvents()

    assert loaded == []
    assert controller.workspace is None


def test_changes_and_worktree_diff_are_loaded_in_background(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("only")
    changed = (
        ChangedFile(
            path="both.txt",
            staged_change=FileChangeType.MODIFIED,
            unstaged_change=FileChangeType.MODIFIED,
        ),
        ChangedFile(path="new.txt", is_untracked=True),
    )
    diff = Diff(path="both.txt", text="@@ -1 +1 @@\n-old\n+new\n")
    changes_service = FakeChangesService(changed, diff)
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
    )
    changes_loaded: list[tuple[ChangedFile, ...]] = []
    diffs_loaded: list[tuple[str, bool, Diff]] = []
    controller.changes_loaded.connect(changes_loaded.append)
    controller.worktree_diff_loaded.connect(
        lambda path, staged, diff: diffs_loaded.append((path, staged, diff))
    )

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.load_changes() is True
    assert controller.load_changes() is False  # статус уже загружается
    wait_until(qt_app, lambda: bool(changes_loaded))
    assert changes_loaded[0] == changed
    assert controller.changes == changed
    assert changes_service.status_requests == 1

    assert controller.load_worktree_diff(changed[0], staged=True) is True
    wait_until(qt_app, lambda: bool(diffs_loaded))
    assert diffs_loaded[0] == ("both.txt", True, diff)
    assert changes_service.diff_requests == [("both.txt", True)]

    assert controller.load_worktree_diff(changed[0], staged=False) is True
    wait_until(qt_app, lambda: len(diffs_loaded) == 2)
    assert changes_service.diff_requests[-1] == ("both.txt", False)
    controller.wait_for_done()


def test_worktree_diff_for_rename_keeps_two_path_diff(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("only")
    renamed = ChangedFile(
        path="new.txt",
        old_path="old.txt",
        staged_change=FileChangeType.RENAMED,
    )
    diff = Diff(path="new.txt", old_path="old.txt", text="rename")
    changes_service = FakeChangesService((renamed,), diff)
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
    )
    diffs_loaded: list[Diff] = []
    controller.worktree_diff_loaded.connect(
        lambda path, staged, loaded: diffs_loaded.append(loaded)
    )

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.load_worktree_diff(renamed, staged=True) is True
    wait_until(qt_app, lambda: bool(diffs_loaded))

    # Для rename нужны оба пути, а структура hunks недоступна: используется
    # прежний diff-путь, partial-вариант не вызывается.
    assert changes_service.diff_requests == [("new.txt", True)]
    assert changes_service.partial_diff_requests == []
    controller.wait_for_done()


def test_changes_failure_is_reported_as_task_failure(qt_app, tmp_path: Path) -> None:
    error = GitCommandError(128, command=("git", "status"), stderr="fatal")
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=FakeChangesService(changes_error=error),
    )
    failed: list[TaskFailure] = []
    loaded: list[tuple[ChangedFile, ...]] = []
    controller.changes_failed.connect(failed.append)
    controller.changes_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    controller.load_changes()

    wait_until(qt_app, lambda: bool(failed))
    assert failed[0].exception is error
    assert loaded == []
    assert controller.changes == ()
    controller.wait_for_done()


def test_changes_require_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.load_changes() is False
    assert (
        controller.load_worktree_diff(
            ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),
            staged=False,
        )
        is False
    )


# --- stage/unstage через контроллер ---


def test_stage_file_runs_in_background_and_refreshes_status(
    qt_app, tmp_path: Path
) -> None:
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    changes_service = FakeChangesService((changed,))
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        changes_service=changes_service,
    )
    started: list[bool] = []
    succeeded: list[bool] = []
    failed: list[TaskFailure] = []
    controller.changes_operation_started.connect(lambda: started.append(True))
    controller.changes_operation_succeeded.connect(lambda: succeeded.append(True))
    controller.changes_operation_failed.connect(failed.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.stage_file(changed) is True

    wait_until(qt_app, lambda: bool(succeeded))
    wait_until(qt_app, lambda: controller.changes == (changed,))
    assert started == [True]
    assert failed == []
    assert changes_service.stage_requests == [changed]
    assert changes_service.status_requests == 1
    controller.wait_for_done()


def test_stage_files_runs_one_background_operation_for_selection(
    qt_app, tmp_path: Path
) -> None:
    first = ChangedFile(path="first.txt", unstaged_change=FileChangeType.MODIFIED)
    second = ChangedFile(path="second.txt", is_untracked=True)
    changes_service = FakeChangesService((first, second))
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        changes_service=changes_service,
    )
    started: list[bool] = []
    succeeded: list[bool] = []
    controller.changes_operation_started.connect(lambda: started.append(True))
    controller.changes_operation_succeeded.connect(lambda: succeeded.append(True))

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.stage_files((first, second)) is True

    wait_until(qt_app, lambda: bool(succeeded))
    assert started == [True]
    assert changes_service.stage_requests == [first, second]
    controller.wait_for_done()


def test_unstage_and_bulk_operations_are_submitted(
    qt_app, tmp_path: Path
) -> None:
    changed = ChangedFile(path="file.txt", staged_change=FileChangeType.MODIFIED)
    changes_service = FakeChangesService((changed,))
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        changes_service=changes_service,
    )
    succeeded: list[bool] = []
    controller.changes_operation_succeeded.connect(lambda: succeeded.append(True))

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.unstage_file(changed) is True
    wait_until(qt_app, lambda: len(succeeded) == 1)
    assert changes_service.unstage_requests == [changed]

    assert controller.stage_all() is True
    wait_until(qt_app, lambda: len(succeeded) == 2)
    assert changes_service.stage_all_requests == 1

    assert controller.unstage_all() is True
    wait_until(qt_app, lambda: len(succeeded) == 3)
    wait_until(qt_app, lambda: changes_service.status_requests == 3)
    assert changes_service.unstage_all_requests == 1
    controller.wait_for_done()


@pytest.mark.parametrize("external_operation", [False, True])
def test_partial_hunk_operation_publishes_fresh_status_and_diffs(
    qt_app, tmp_path: Path, external_operation: bool
) -> None:
    changed = ChangedFile(
        path="file.txt", unstaged_change=FileChangeType.MODIFIED
    )
    after = ChangedFile(
        path="file.txt",
        staged_change=FileChangeType.MODIFIED,
        unstaged_change=FileChangeType.MODIFIED,
    )
    result = PartialStageResult(
        path="file.txt",
        direction=PatchDirection.STAGE,
        hunk_index=1,
        changes=(after,),
        staged_diff=Diff(path="file.txt", text="staged"),
        unstaged_diff=Diff(path="file.txt", text="unstaged"),
    )
    started = threading.Event()
    gate = threading.Event()
    changes_service = FakeChangesService(
        (changed,), gate=gate, started=started
    )
    changes_service.hunk_result = result
    operations = FakeGitOperationService(changes_service)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        changes_service=changes_service,
        operation_service=operations,
    )
    loaded: list[tuple[ChangedFile, ...]] = []
    results: list[PartialStageResult] = []
    succeeded: list[bool] = []
    controller.changes_loaded.connect(loaded.append)
    controller.partial_stage_succeeded.connect(results.append)
    controller.changes_operation_succeeded.connect(lambda: succeeded.append(True))

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert (
        controller.stage_hunk(
            changed, hunk_index=1, source_fingerprint="fingerprint"
        )
        is True
    )
    wait_until(qt_app, started.is_set)
    # Пока операция выполняется, вторая правка индекса не ставится в очередь.
    assert (
        controller.unstage_hunk(
            changed, hunk_index=0, source_fingerprint="fingerprint"
        )
        is False
    )
    if external_operation:
        changes_service.changes = (after,)
        operations.state = _operation_state()
    gate.set()

    wait_until(qt_app, lambda: bool(succeeded))
    assert results == [result]
    assert loaded == [(after,)]
    assert controller.changes == (after,)
    # Application уже перечитал status; отдельный load_changes не запускается.
    if external_operation:
        assert controller.operation_state is operations.state
        assert changes_service.status_requests == 1
    else:
        assert controller.operation_state is None
        assert changes_service.status_requests == 0
    assert changes_service.hunk_requests == [
        ("stage", 1, "fingerprint")
    ]
    controller.wait_for_done()


def test_changes_operation_failure_is_reported_and_status_is_reloaded(
    qt_app, tmp_path: Path
) -> None:
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    error = GitCommandError(128, command=("git", "add"), stderr="fatal")
    changes_service = FakeChangesService((changed,), operation_error=error)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        changes_service=changes_service,
    )
    failed: list[TaskFailure] = []
    succeeded: list[bool] = []
    controller.changes_operation_failed.connect(failed.append)
    controller.changes_operation_succeeded.connect(lambda: succeeded.append(True))

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.stage_file(changed) is True

    wait_until(qt_app, lambda: bool(failed))
    wait_until(qt_app, lambda: changes_service.status_requests == 1)
    assert succeeded == []
    assert failed[0].exception is error
    controller.wait_for_done()


def test_discard_file_runs_in_background_and_refreshes_status(
    qt_app, tmp_path: Path
) -> None:
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    changes_service = FakeChangesService((changed,))
    changes_service.after_discard = ()
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        changes_service=changes_service,
    )
    started: list[bool] = []
    succeeded: list[bool] = []
    failed: list[TaskFailure] = []
    controller.changes_operation_started.connect(lambda: started.append(True))
    controller.changes_operation_succeeded.connect(lambda: succeeded.append(True))
    controller.changes_operation_failed.connect(failed.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.discard_file(changed) is True

    wait_until(qt_app, lambda: bool(succeeded))
    wait_until(qt_app, lambda: changes_service.status_requests == 1)
    assert controller.changes == ()
    assert started == [True]
    assert failed == []
    assert changes_service.discard_requests == [changed]
    # После отмены статус запрашивается заново: панель показывает фактическое
    # состояние (файл исчез из списка изменений).
    controller.wait_for_done()


def test_changes_operations_require_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)

    assert controller.stage_file(changed) is False
    assert controller.stage_files((changed,)) is False
    assert controller.unstage_file(changed) is False
    assert controller.unstage_files((changed,)) is False
    assert controller.stage_all() is False
    assert controller.unstage_all() is False
    assert controller.discard_file(changed) is False
    assert controller.discard_files((changed,)) is False


# --- создание коммита через контроллер ---


def test_commit_runs_in_background_and_reloads_workspace(
    qt_app, tmp_path: Path
) -> None:
    started = threading.Event()
    gate = threading.Event()
    commit_service = FakeCommitService(gate=gate, started=started)
    commit = make_commit("only")
    controller, _, history, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        commit_service=commit_service,
    )
    loaded: list[WorkspaceData] = []
    succeeded: list[bool] = []
    failed: list[TaskFailure] = []
    controller.repository_loaded.connect(loaded.append)
    controller.commit_succeeded.connect(lambda: succeeded.append(True))
    controller.commit_failed.connect(failed.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    # Возврат из commit не ждёт Git: задача выполняется в фоне.
    assert controller.commit("Коммит из теста") is True
    wait_until(qt_app, started.is_set)
    assert commit_service.requests == ["Коммит из теста"]
    assert succeeded == []
    assert loaded == [controller.workspace]

    gate.set()
    wait_until(qt_app, lambda: bool(succeeded))
    wait_until(qt_app, lambda: len(loaded) == 2)
    assert failed == []
    # После успеха репозиторий переоткрыт, история запрошена заново.
    assert controller.repository is not None
    assert history.commits == (commit,)
    controller.wait_for_done()


def test_commit_failure_is_reported_and_status_is_reloaded(
    qt_app, tmp_path: Path
) -> None:
    error = GitCommandError(
        128,
        command=("git", "commit", "-F", "-"),
        stderr="Author identity unknown",
    )
    commit_service = FakeCommitService(error=error)
    changes_service = FakeChangesService()
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        changes_service=changes_service,
        commit_service=commit_service,
    )
    failed: list[TaskFailure] = []
    succeeded: list[bool] = []
    controller.commit_failed.connect(failed.append)
    controller.commit_succeeded.connect(lambda: succeeded.append(True))

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.commit("message") is True

    wait_until(qt_app, lambda: bool(failed))
    wait_until(qt_app, lambda: changes_service.status_requests == 1)
    assert failed[0].exception is error
    assert succeeded == []
    assert commit_service.requests == ["message"]
    controller.wait_for_done()


def test_commit_requires_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.commit("message") is False


def test_commit_is_blocked_while_another_index_operation_runs(
    qt_app, tmp_path: Path
) -> None:
    started = threading.Event()
    gate = threading.Event()
    commit_service = FakeCommitService(gate=gate, started=started)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        commit_service=commit_service,
    )
    succeeded: list[bool] = []
    controller.commit_succeeded.connect(lambda: succeeded.append(True))

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.commit("message") is True
    wait_until(qt_app, started.is_set)

    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    # Коммит и stage/unstage/discard делят ключ: индекс нельзя менять параллельно.
    assert controller.stage_file(changed) is False
    assert controller.discard_file(changed) is False
    assert controller.commit("second") is False

    gate.set()
    wait_until(qt_app, lambda: bool(succeeded))
    controller.wait_for_done()


# --- сетевые операции через контроллер ---


def test_fetch_runs_in_background_and_reloads_workspace(
    qt_app, tmp_path: Path
) -> None:
    started = threading.Event()
    gate = threading.Event()
    remote_service = FakeRemoteService(gate=gate, started=started)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    contexts = []
    results = []
    loaded: list[WorkspaceData] = []
    controller.remote_operation_started.connect(contexts.append)
    controller.remote_operation_succeeded.connect(results.append)
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    assert controller.fetch("origin") is True
    wait_until(qt_app, started.is_set)
    assert contexts[0].operation == "fetch"
    assert contexts[0].remote == "origin"
    assert remote_service.fetch_requests == ["origin"]
    assert results == []
    assert len(loaded) == 1

    gate.set()
    wait_until(qt_app, lambda: bool(results))
    wait_until(qt_app, lambda: len(loaded) == 2)
    assert results[0].operation == "fetch"
    assert results[0].remote == "origin"
    controller.wait_for_done()


def test_remote_operations_do_not_run_in_parallel(qt_app, tmp_path: Path) -> None:
    started = threading.Event()
    gate = threading.Event()
    remote_service = FakeRemoteService(gate=gate, started=started)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    succeeded: list[object] = []
    controller.remote_operation_succeeded.connect(succeeded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.fetch("origin") is True
    wait_until(qt_app, started.is_set)

    assert controller.pull() is False
    assert controller.push() is False
    assert controller.push_initial("origin") is False
    # Сетевые операции делят ключ с индексом, коммитом и ветками: параллельно
    # они не запускаются, иначе возможны гонки за refs/HEAD/рабочую директорию.
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    assert controller.stage_file(changed) is False
    assert controller.commit("message") is False
    assert controller.create_branch("feature") is False
    assert controller.switch_branch("dev") is False
    assert remote_service.pull_requests == 0

    gate.set()
    wait_until(qt_app, lambda: bool(succeeded))
    controller.wait_for_done()


def test_remote_failure_is_reported_and_workspace_is_reread(
    qt_app, tmp_path: Path
) -> None:
    error = GitCommandError(
        128,
        command=("git", "fetch", "origin"),
        stderr="fatal: unable to access 'https://example.com/r.git': "
        "Could not resolve host: example.com\n",
    )
    remote_service = FakeRemoteService(error=error)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    failures = []
    loaded: list[WorkspaceData] = []
    succeeded: list[object] = []
    controller.remote_operation_failed.connect(
        lambda context, failure: failures.append((context, failure))
    )
    controller.remote_operation_succeeded.connect(succeeded.append)
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    assert controller.fetch("origin") is True
    wait_until(qt_app, lambda: bool(failures))
    assert failures[0][1].exception is error
    assert succeeded == []
    # После ошибки сетевой команды состояние перечитывается: Git мог обновить refs.
    wait_until(qt_app, lambda: len(loaded) == 2)
    controller.wait_for_done()


def test_remote_validation_failure_does_not_reload_workspace(
    qt_app, tmp_path: Path
) -> None:
    error = UpstreamNotConfiguredError("main")
    remote_service = FakeRemoteService(error=error)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    failures: list[TaskFailure] = []
    loaded: list[WorkspaceData] = []
    controller.remote_operation_failed.connect(
        lambda context, failure: failures.append(failure)
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.pull() is True
    wait_until(qt_app, lambda: bool(failures))

    assert failures[0].exception is error
    assert len(loaded) == 1
    controller.wait_for_done()


def test_push_initial_uses_explicit_remote(qt_app, tmp_path: Path) -> None:
    remote_service = FakeRemoteService()
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    results: list[object] = []
    controller.remote_operation_succeeded.connect(results.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.push_initial("fork") is True
    wait_until(qt_app, lambda: bool(results))

    assert remote_service.initial_push_requests == ["fork"]
    controller.wait_for_done()


def test_remote_operations_require_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.fetch("origin") is False
    assert controller.pull() is False
    assert controller.push() is False
    assert controller.push_initial("origin") is False


# --- конфигурация remote через контроллер ---


def test_remote_configuration_add_runs_in_background_and_reloads_workspace(
    qt_app, tmp_path: Path
) -> None:
    started = threading.Event()
    gate = threading.Event()
    remote_service = FakeRemoteService(gate=gate, started=started)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    contexts = []
    results: list[RemoteConfigurationResult] = []
    loaded: list[WorkspaceData] = []
    controller.remote_configuration_started.connect(contexts.append)
    controller.remote_configuration_succeeded.connect(results.append)
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    assert (
        controller.add_remote("upstream", "https://example.com/r.git") is True
    )
    wait_until(qt_app, started.is_set)
    assert contexts[0].operation == "add"
    assert contexts[0].remote_name == "upstream"
    assert remote_service.add_requests == [
        ("upstream", "https://example.com/r.git")
    ]
    assert results == []
    assert len(loaded) == 1

    gate.set()
    wait_until(qt_app, lambda: bool(results))
    wait_until(qt_app, lambda: len(loaded) == 2)

    assert results[0].operation == "add"
    assert results[0].remote_name == "upstream"
    assert results[0].remotes == remote_service.remotes
    controller.wait_for_done()


def test_remote_configuration_edit_and_remove_use_service(
    qt_app, tmp_path: Path
) -> None:
    remote_service = FakeRemoteService()
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    results: list[RemoteConfigurationResult] = []
    controller.remote_configuration_succeeded.connect(results.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert (
        controller.edit_remote(
            "origin", new_name="upstream", url="git@example.com:me/r.git"
        )
        is True
    )
    wait_until(qt_app, lambda: len(results) == 1)
    assert remote_service.edit_requests == [
        ("origin", "upstream", "git@example.com:me/r.git")
    ]
    assert results[0].new_name == "upstream"

    assert controller.remove_remote("upstream") is True
    wait_until(qt_app, lambda: len(results) == 2)
    assert remote_service.remove_requests == ["upstream"]
    assert results[1].operation == "remove"
    controller.wait_for_done()


def test_remote_configuration_git_failure_reloads_workspace(
    qt_app, tmp_path: Path
) -> None:
    error = GitCommandError(
        3, stderr="error: remote upstream already exists.\n"
    )
    remote_service = FakeRemoteService(configuration_error=error)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    failures = []
    loaded: list[WorkspaceData] = []
    controller.remote_configuration_failed.connect(
        lambda context, failure: failures.append((context, failure))
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    assert (
        controller.edit_remote(
            "origin", new_name="upstream", url="https://example.com/r.git"
        )
        is True
    )
    wait_until(qt_app, lambda: bool(failures))
    assert failures[0][1].exception is error
    # Git-ошибка могла произойти после частичной правки: состояние перечитывается.
    wait_until(qt_app, lambda: len(loaded) == 2)
    controller.wait_for_done()


def test_remote_configuration_validation_failure_does_not_reload_workspace(
    qt_app, tmp_path: Path
) -> None:
    error = ValueError("Remote URL must not be empty")
    remote_service = FakeRemoteService(configuration_error=error)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    failures: list[TaskFailure] = []
    loaded: list[WorkspaceData] = []
    controller.remote_configuration_failed.connect(
        lambda context, failure: failures.append(failure)
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.add_remote("origin", "  ") is True
    wait_until(qt_app, lambda: bool(failures))

    assert failures[0].exception is error
    assert len(loaded) == 1
    controller.wait_for_done()


def test_remote_configuration_is_blocked_while_another_operation_runs(
    qt_app, tmp_path: Path
) -> None:
    started = threading.Event()
    gate = threading.Event()
    remote_service = FakeRemoteService(gate=gate, started=started)
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=(
            Branch(name="main", is_remote=False, is_current=True, commit_hash=commit.hash),
        ),
        remote_service=remote_service,
    )
    succeeded: list[object] = []
    controller.remote_operation_succeeded.connect(succeeded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.fetch("origin") is True
    wait_until(qt_app, started.is_set)

    assert controller.add_remote("fork", "https://example.com/fork.git") is False
    assert (
        controller.edit_remote(
            "origin", new_name="upstream", url="https://example.com/r.git"
        )
        is False
    )
    assert controller.remove_remote("origin") is False
    assert remote_service.add_requests == []
    assert remote_service.edit_requests == []
    assert remote_service.remove_requests == []

    gate.set()
    wait_until(qt_app, lambda: bool(succeeded))
    controller.wait_for_done()


def test_remote_configuration_requires_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.add_remote("origin", "https://example.com/r.git") is False
    assert (
        controller.edit_remote(
            "origin", new_name="upstream", url="https://example.com/r.git"
        )
        is False
    )
    assert controller.remove_remote("origin") is False


# --- лимит загрузки коммитов (пользовательская настройка) ---


def test_history_limit_is_passed_to_the_history_service(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("only")
    controller, _, history, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        history_limit=500,
    )
    loaded: list[WorkspaceData] = []
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: bool(loaded))

    assert history.limits == [500]
    controller.wait_for_done()


def test_set_history_limit_applies_to_next_load(qt_app, tmp_path: Path) -> None:
    commit = make_commit("only")
    controller, _, history, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    loaded: list[WorkspaceData] = []
    controller.repository_loaded.connect(loaded.append)

    assert controller.history_limit == DEFAULT_HISTORY_LIMIT
    controller.set_history_limit(1000)
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: bool(loaded))

    assert history.limits == [1000]
    controller.wait_for_done()


def test_set_history_limit_rejects_non_positive_value(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    with pytest.raises(ValueError):
        controller.set_history_limit(0)

    assert controller.history_limit == DEFAULT_HISTORY_LIMIT


# --- догрузка более старой истории (ТЗ FR-HIST-07) ---


def make_history(*labels: str) -> tuple[Commit, ...]:
    """Линейная история от нового к старому: ``labels[0]`` — самый новый коммит."""
    ordered: list[Commit] = []
    for label in reversed(labels):
        parents = (ordered[-1].hash,) if ordered else ()
        ordered.append(make_commit(label, parents=parents))
    return tuple(reversed(ordered))


def open_truncated_controller(
    qt_app,
    tmp_path: Path,
    commits: tuple[Commit, ...],
    *,
    limit: int,
) -> tuple[RepositoryController, FakeHistoryService, list[WorkspaceData]]:
    """Открывает репозиторий с лимитом ``limit`` и дожидается первой страницы."""
    controller, _, history, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commits[0].hash),
        commits=commits,
        branches=(
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=commits[0].hash,
            ),
        ),
        history_limit=limit,
    )
    loaded: list[WorkspaceData] = []
    controller.repository_loaded.connect(loaded.append)
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: bool(loaded))
    return controller, history, loaded


def test_older_history_is_appended_and_completes_the_graph(
    qt_app, tmp_path: Path
) -> None:
    commits = make_history("d", "c", "b", "a")
    controller, history, loaded = open_truncated_controller(
        qt_app, tmp_path, commits, limit=2
    )
    older: list[WorkspaceData] = []
    loading: list[bool] = []
    controller.older_history_loading.connect(lambda: loading.append(True))
    controller.older_history_loaded.connect(older.append)

    assert [c.hash for c in loaded[0].commits] == [commits[0].hash, commits[1].hash]
    assert loaded[0].has_more_history is True

    assert controller.load_more_history() is True
    wait_until(qt_app, lambda: bool(older))

    assert loading == [True]
    assert [c.hash for c in older[0].commits] == [c.hash for c in commits]
    assert older[0].has_more_history is False
    assert history.skips == [0, 2]
    # Граф продолжен: ребро к ранее отсутствовавшему родителю появилось.
    edges = {(edge.child_hash, edge.parent_hash) for edge in older[0].layout.edges}
    assert (commits[1].hash, commits[2].hash) in edges
    assert controller.workspace is older[0]
    controller.wait_for_done()


def test_load_more_history_requires_truncated_history(qt_app, tmp_path: Path) -> None:
    commits = make_history("b", "a")
    controller, _, loaded = open_truncated_controller(
        qt_app, tmp_path, commits, limit=DEFAULT_HISTORY_LIMIT
    )

    assert loaded[0].has_more_history is False
    assert controller.load_more_history() is False
    controller.wait_for_done()


def test_load_more_history_requires_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.load_more_history() is False


def test_load_more_history_is_not_started_twice(qt_app, tmp_path: Path) -> None:
    commits = make_history("c", "b", "a")
    controller, _, _ = open_truncated_controller(
        qt_app, tmp_path, commits, limit=2
    )

    assert controller.load_more_history() is True
    assert controller.load_more_history() is False  # задача уже идёт
    controller.wait_for_done()


def test_load_more_history_drops_commits_already_in_the_graph(
    qt_app, tmp_path: Path
) -> None:
    commits = make_history("c", "b", "a")
    controller, history, _ = open_truncated_controller(
        qt_app, tmp_path, commits, limit=2
    )
    older: list[WorkspaceData] = []
    controller.older_history_loaded.connect(older.append)

    # Снаружи появился новый коммит: окно skip сдвинулось, и страница начинается
    # с уже загруженного коммита. Повторный hash сломал бы раскладку графа.
    history.commits = make_history("d", "c", "b", "a")
    assert controller.load_more_history() is True
    wait_until(qt_app, lambda: bool(older))

    assert [c.hash for c in older[0].commits] == [
        commits[0].hash,
        commits[1].hash,
        commits[2].hash,
    ]
    controller.wait_for_done()


def test_older_history_failure_keeps_loaded_history(
    qt_app, tmp_path: Path
) -> None:
    commits = make_history("b", "a")
    controller, history, loaded = open_truncated_controller(
        qt_app, tmp_path, commits, limit=1
    )
    failed: list[TaskFailure] = []
    controller.older_history_failed.connect(failed.append)

    error = GitCommandError(128, command=("git", "log"), stderr="fatal: bad object")
    history.error = error
    assert controller.load_more_history() is True
    wait_until(qt_app, lambda: bool(failed))

    assert failed[0].exception is error
    # Уже загруженная история остаётся: догрузку можно повторить.
    assert controller.workspace is loaded[0]
    controller.wait_for_done()


# --- Git Identity через контроллер ---


def test_identity_is_loaded_in_background(qt_app, tmp_path: Path) -> None:
    commit = make_commit("only")
    identity_service = FakeIdentityService()
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        identity_service=identity_service,
    )
    loaded: list[GitIdentity] = []
    loading: list[bool] = []
    controller.identity_loaded.connect(loaded.append)
    controller.identity_loading.connect(lambda: loading.append(True))
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.load_identity() is True
    assert controller.load_identity() is False  # чтение уже выполняется
    wait_until(qt_app, lambda: bool(loaded))

    assert loading == [True]
    assert loaded == [identity_service.identity]
    assert identity_service.read_requests == 1
    controller.wait_for_done()


def test_identity_local_and_global_updates_delegate_to_service(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("only")
    identity_service = FakeIdentityService()
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        identity_service=identity_service,
    )
    started: list[IdentityScope] = []
    results: list[IdentityUpdateResult] = []
    controller.identity_update_started.connect(started.append)
    controller.identity_update_succeeded.connect(results.append)
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.update_local_identity("Local", "local@example.com") is True
    wait_until(qt_app, lambda: len(results) == 1)
    assert controller.update_global_identity("Global", "global@example.com") is True
    wait_until(qt_app, lambda: len(results) == 2)

    assert started == [IdentityScope.LOCAL, IdentityScope.GLOBAL]
    assert identity_service.updates == [
        (IdentityScope.LOCAL, "Local", "local@example.com"),
        (IdentityScope.GLOBAL, "Global", "global@example.com"),
    ]
    controller.wait_for_done()


def test_identity_update_is_blocked_while_another_operation_runs(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("only")
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    changed = ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED)
    assert controller.stage_file(changed) is True

    assert controller.update_local_identity("Local", "local@example.com") is False
    assert controller.update_global_identity("Global", "global@example.com") is False
    controller.wait_for_done()


def test_identity_operations_require_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.load_identity() is False
    assert controller.update_local_identity("Local", "local@example.com") is False
    assert controller.update_global_identity("Global", "global@example.com") is False


# --- upstream и Ahead/Behind через контроллер ---


def test_workspace_contains_tracking_statuses(qt_app, tmp_path: Path) -> None:
    commit = make_commit("only")
    status = BranchTrackingStatus(
        local_branch="main",
        upstream="origin/main",
        ahead_count=2,
        behind_count=3,
    )
    branches = (
        Branch(
            name="main",
            is_remote=False,
            is_current=True,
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
    branch_service = FakeBranchService(
        branches, tracking_statuses={"main": status}
    )
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        branch_service=branch_service,
    )

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.workspace is not None
    assert controller.workspace.tracking_statuses == {"main": status}
    controller.wait_for_done()


def test_set_and_unset_upstream_run_in_background_and_reload_workspace(
    qt_app, tmp_path: Path
) -> None:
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
        ),
        Branch(
            name="origin/main",
            is_remote=True,
            is_current=False,
            commit_hash=commit.hash,
        ),
    )
    branch_service = FakeBranchService(branches)
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        branch_service=branch_service,
    )
    started: list[tuple[str, str]] = []
    succeeded: list[tuple[str, str]] = []
    loaded: list[WorkspaceData] = []
    controller.branch_operation_started.connect(
        lambda operation, name: started.append((operation, name))
    )
    controller.branch_operation_succeeded.connect(
        lambda operation, name: succeeded.append((operation, name))
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    assert controller.set_upstream("dev", "origin/main") is True
    wait_until(qt_app, lambda: len(loaded) == 2)

    assert branch_service.upstreams_set == [("dev", "origin/main")]
    assert started == [("set-upstream", "dev")]
    assert succeeded == [("set-upstream", "dev")]

    assert controller.unset_upstream("dev") is True
    wait_until(qt_app, lambda: len(loaded) == 3)

    assert branch_service.upstreams_unset == ["dev"]
    assert started[-1] == ("unset-upstream", "dev")
    assert succeeded[-1] == ("unset-upstream", "dev")
    controller.wait_for_done()


def test_upstream_operations_require_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.set_upstream("main", "origin/main") is False
    assert controller.unset_upstream("main") is False


# --- tracking branch через контроллер (FR-BRANCH-08) ---


def test_create_tracking_branch_runs_in_background_and_reloads_workspace(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("only")
    branches = (
        Branch(
            name="main",
            is_remote=False,
            is_current=True,
            commit_hash=commit.hash,
        ),
        Branch(
            name="origin/feature",
            is_remote=True,
            is_current=False,
            commit_hash=commit.hash,
        ),
    )
    branch_service = FakeBranchService(branches)
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        branch_service=branch_service,
    )
    started: list[tuple[str, str]] = []
    succeeded: list[tuple[str, str]] = []
    loaded: list[WorkspaceData] = []
    controller.branch_operation_started.connect(
        lambda operation, name: started.append((operation, name))
    )
    controller.branch_operation_succeeded.connect(
        lambda operation, name: succeeded.append((operation, name))
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    assert controller.create_tracking_branch("origin/feature", "local/feature")

    wait_until(qt_app, lambda: len(loaded) == 2)
    assert branch_service.tracking_created == [
        ("origin/feature", "local/feature")
    ]
    assert started == [("track", "local/feature")]
    assert succeeded == [("track", "local/feature")]
    controller.wait_for_done()


def test_create_tracking_branch_requires_open_repository(qt_app) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(Path("repo"), head_commit=None)
    )

    assert controller.create_tracking_branch("origin/main", "local") is False


# --- переименование и удаление локальной ветки (FR-BRANCH-12–13) ---


def make_branch_action_controller(tmp_path: Path):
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
        ),
    )
    branch_service = FakeBranchService(branches)
    controller, _, history, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        branch_service=branch_service,
    )
    return controller, branch_service, history


def test_rename_branch_runs_in_background_and_reloads_workspace(qt_app, tmp_path: Path) -> None:
    controller, branch_service, history = make_branch_action_controller(tmp_path)
    started: list[tuple[str, str]] = []
    succeeded: list[tuple[str, str]] = []
    loaded: list[WorkspaceData] = []
    controller.branch_operation_started.connect(
        lambda operation, name: started.append((operation, name))
    )
    controller.branch_operation_succeeded.connect(
        lambda operation, name: succeeded.append((operation, name))
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1

    assert controller.rename_branch("dev", "feature/renamed")

    wait_until(qt_app, lambda: len(loaded) == 2)
    assert branch_service.renamed == [("dev", "feature/renamed")]
    assert started == [("rename", "dev")]
    assert succeeded == [("rename", "dev")]
    assert history.limits  # перечитывание истории после успеха
    controller.wait_for_done()


def test_delete_branch_failure_is_reported_and_refreshes_workspace(
    qt_app, tmp_path: Path
) -> None:
    controller, branch_service, history = make_branch_action_controller(tmp_path)
    error = GitCommandError(
        1,
        command=("git", "branch", "--delete", "dev"),
        stderr="error: the branch 'dev' is not fully merged\n",
    )
    branch_service.delete_error = error
    failures: list[tuple[str, str, object]] = []
    loaded: list[WorkspaceData] = []
    controller.branch_operation_failed.connect(
        lambda operation, name, failure: failures.append(
            (operation, name, failure)
        )
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert len(loaded) == 1
    history_before = len(history.limits)

    assert controller.delete_branch("dev")

    wait_until(qt_app, lambda: bool(failures) and len(loaded) == 2)
    operation, name, failure = failures[0]
    assert (operation, name) == ("delete", "dev")
    assert failure.exception is error
    assert branch_service.deleted == ["dev"]
    # FR-BRANCH-13: после отказа список веток перечитывается.
    assert len(history.limits) == history_before + 1
    controller.wait_for_done()


# --- теги ---


def make_tag_action_controller(tmp_path: Path):
    commit = make_commit("only")
    branches = (
        Branch(
            name="main",
            is_remote=False,
            is_current=True,
            commit_hash=commit.hash,
        ),
    )
    tags = (
        Tag(
            name="v1",
            object_hash="b" * 40,
            target_commit_hash=commit.hash,
            is_annotated=True,
            subject="Release one",
        ),
    )
    tag_service = FakeTagService(tags)
    controller, _, history, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        branch_service=FakeBranchService(branches),
        tag_service=tag_service,
    )
    return controller, tag_service, history, commit


def test_workspace_data_includes_tags_and_graph_labels(qt_app, tmp_path: Path) -> None:
    controller, _, _, commit = make_tag_action_controller(tmp_path)
    loaded: list[WorkspaceData] = []
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))

    wait_until(qt_app, lambda: bool(loaded))
    data = loaded[0]
    assert [tag.name for tag in data.tags] == ["v1"]
    assert [label.full_name for label in data.ref_labels[commit.hash]] == [
        "refs/heads/main",
        "refs/tags/v1",
    ]
    assert [label.kind for label in data.ref_labels[commit.hash]] == [
        RefKind.LOCAL_BRANCH,
        RefKind.TAG,
    ]
    controller.wait_for_done()


def test_create_tag_runs_in_background_and_reloads_workspace(
    qt_app, tmp_path: Path
) -> None:
    controller, tag_service, history, commit = make_tag_action_controller(tmp_path)
    started: list[tuple[str, str]] = []
    succeeded: list[tuple[str, str]] = []
    loaded: list[WorkspaceData] = []
    controller.tag_operation_started.connect(
        lambda operation, name: started.append((operation, name))
    )
    controller.tag_operation_succeeded.connect(
        lambda operation, name: succeeded.append((operation, name))
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    history_before = len(history.limits)

    assert controller.create_annotated_tag("v2", commit.hash, "Line one\n\nLine two")

    wait_until(qt_app, lambda: bool(succeeded) and len(loaded) == 2)
    assert started == [("create-annotated", "v2")]
    assert tag_service.annotated_created == [
        ("v2", commit.hash, "Line one\n\nLine two")
    ]
    assert len(history.limits) == history_before + 1
    controller.wait_for_done()


def test_delete_tag_failure_reloads_workspace(qt_app, tmp_path: Path) -> None:
    controller, tag_service, history, _ = make_tag_action_controller(tmp_path)
    error = GitCommandError(
        1,
        command=("git", "tag", "--delete", "v1"),
        stderr="error: tag 'v1' not found.\n",
    )
    tag_service.error = error
    failures: list[tuple[str, str, object]] = []
    loaded: list[WorkspaceData] = []
    controller.tag_operation_failed.connect(
        lambda operation, name, failure: failures.append(
            (operation, name, failure)
        )
    )
    controller.repository_loaded.connect(loaded.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    history_before = len(history.limits)

    assert controller.delete_tag("v1")

    wait_until(qt_app, lambda: bool(failures) and len(loaded) == 2)
    operation, name, failure = failures[0]
    assert (operation, name) == ("delete-local", "v1")
    assert failure.exception is error
    assert tag_service.deleted == ["v1"]
    assert len(history.limits) == history_before + 1
    controller.wait_for_done()


def test_remote_tag_operations_use_shared_remote_key(
    qt_app, tmp_path: Path
) -> None:
    commit = make_commit("only")
    branches = (
        Branch(
            name="main",
            is_remote=False,
            is_current=True,
            commit_hash=commit.hash,
        ),
    )
    gate = threading.Event()
    remote_service = FakeRemoteService(gate=gate)
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        branches=branches,
        branch_service=FakeBranchService(branches),
        remote_service=remote_service,
    )
    contexts: list[object] = []
    controller.remote_operation_started.connect(contexts.append)

    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    try:
        assert controller.push_tag("origin", "v1")
        # Задача дошла до FakeRemoteService и ждёт gate. Пока ключ занят,
        # вторая сетевая операция не запускается.
        wait_until(
            qt_app,
            lambda: remote_service.pushed_tags == [("origin", "v1")],
        )
        assert not controller.delete_remote_tag("origin", "v1")
    finally:
        gate.set()

    wait_until(qt_app, lambda: remote_service.pushed_tags == [("origin", "v1")])
    wait_until(qt_app, lambda: not controller.is_loading)

    operations = [getattr(context, "operation", None) for context in contexts]
    assert operations == ["push-tag"]
    controller.wait_for_done()


# --- поиск коммитов (FR-HIST-09) ---


def open_search_workspace(
    qt_app, tmp_path: Path, history: FakeHistoryService, *, commits=()
) -> RepositoryController:
    head = commits[0].hash if commits else None
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=head),
        commits=commits,
        history=history,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    return controller


def test_search_runs_in_background_and_reports_normalized_results(
    qt_app, tmp_path: Path
) -> None:
    loaded = make_commit("loaded")
    found = make_commit("found", subject="payment bug")
    history = FakeHistoryService((loaded,), search_commits=(found,))
    controller = open_search_workspace(
        qt_app, tmp_path, history, commits=(loaded,)
    )
    results: list[CommitSearchResults] = []
    controller.search_loaded.connect(results.append)

    assert controller.search_commits("  payment  ")

    wait_until(qt_app, lambda: bool(results))
    (result,) = results
    assert result.query == "payment", "внешние пробелы не попадают в фрагмент"
    assert result.commits == (found,)
    assert result.has_more is False
    assert result.skip == 0
    assert result.append is False
    assert history.search_requests == [("  payment  ", 100, 0)]
    controller.wait_for_done()


def test_search_page_size_ignores_history_limit(qt_app, tmp_path: Path) -> None:
    loaded = make_commit("loaded")
    history = FakeHistoryService((loaded,), search_commits=(loaded,))
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=loaded.hash),
        commits=(loaded,),
        history=history,
        history_limit=7,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    results: list[CommitSearchResults] = []
    controller.search_loaded.connect(results.append)

    controller.search_commits("payment")

    wait_until(qt_app, lambda: bool(results))
    assert history.search_requests == [("payment", 100, 0)]
    controller.wait_for_done()


def test_next_search_page_passes_skip_and_append(qt_app, tmp_path: Path) -> None:
    loaded = make_commit("loaded")
    found = make_commit("found")
    history = FakeHistoryService((loaded,), search_commits=(found,))
    controller = open_search_workspace(
        qt_app, tmp_path, history, commits=(loaded,)
    )
    results: list[CommitSearchResults] = []
    controller.search_loaded.connect(results.append)

    assert controller.search_commits("payment", skip=100, append=True)

    wait_until(qt_app, lambda: bool(results))
    assert history.search_requests == [("payment", 100, 100)]
    assert results[0].skip == 100
    assert results[0].append is True
    controller.wait_for_done()


def test_newer_search_discards_older_result(qt_app, tmp_path: Path) -> None:
    loaded = make_commit("loaded")
    found = make_commit("found")
    gate = threading.Event()
    started = threading.Event()
    history = FakeHistoryService(
        (loaded,),
        search_commits=(found,),
        search_gate=gate,
        search_started=started,
    )
    controller = open_search_workspace(
        qt_app, tmp_path, history, commits=(loaded,)
    )
    results: list[CommitSearchResults] = []
    controller.search_loaded.connect(results.append)

    try:
        assert controller.search_commits("first")
        wait_until(qt_app, started.is_set)
        started.clear()
        assert controller.search_commits("second")
        wait_until(qt_app, started.is_set)
    finally:
        gate.set()

    wait_until(qt_app, lambda: bool(results))
    controller.wait_for_done()
    qt_app.processEvents()

    assert [result.query for result in results] == ["second"]
    assert history.search_requests[0][0] == "first"
    assert history.search_requests[1][0] == "second"


def test_repository_close_discards_search_result(
    qt_app, tmp_path: Path
) -> None:
    loaded = make_commit("loaded")
    gate = threading.Event()
    started = threading.Event()
    history = FakeHistoryService(
        (loaded,),
        search_commits=(make_commit("found"),),
        search_gate=gate,
        search_started=started,
    )
    controller = open_search_workspace(
        qt_app, tmp_path, history, commits=(loaded,)
    )
    results: list[CommitSearchResults] = []
    controller.search_loaded.connect(results.append)

    try:
        assert controller.search_commits("payment")
        wait_until(qt_app, started.is_set)
        controller.close_repository()
    finally:
        gate.set()

    controller.wait_for_done()
    qt_app.processEvents()

    assert results == []
    assert controller.repository is None


def test_search_failure_is_reported(qt_app, tmp_path: Path) -> None:
    loaded = make_commit("loaded")
    error = GitCommandError(
        128, command=("git", "log"), stdout="", stderr="fatal: bad object"
    )
    history = FakeHistoryService((loaded,), search_error=error)
    controller = open_search_workspace(
        qt_app, tmp_path, history, commits=(loaded,)
    )
    failures: list[TaskFailure] = []
    controller.search_failed.connect(failures.append)

    assert controller.search_commits("payment")

    wait_until(qt_app, lambda: bool(failures))
    assert failures[0].exception is error
    controller.wait_for_done()


def test_search_requires_an_open_repository(qt_app, tmp_path: Path) -> None:
    controller, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None)
    )
    results: list[CommitSearchResults] = []
    controller.search_loaded.connect(results.append)

    assert controller.search_commits("payment") is False

    controller.wait_for_done()
    assert results == []


# --- история одного файла (FR-HIST-10) ---


def make_entry(commit: Commit, change_type: FileChangeType | None) -> FileHistoryEntry:
    return FileHistoryEntry(
        commit=commit, change_type=change_type, path="file.txt"
    )


def open_file_history_controller(
    qt_app,
    tmp_path: Path,
    *,
    history: FakeHistoryService | None = None,
) -> tuple[RepositoryController, FakeHistoryService, Commit]:
    commit = make_commit("start", subject="Стартовый коммит")
    controller, _, history_service, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=commit.hash),
        commits=(commit,),
        history=history,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    return controller, history_service, commit


def test_file_history_is_loaded_in_background_with_signals(
    qt_app, tmp_path: Path
) -> None:
    entry = make_entry(make_commit("entry", parents=("p" * 40,)), FileChangeType.MODIFIED)
    history = FakeHistoryService(
        (make_commit("start"),), file_history=(entry,)
    )
    controller, history_service, start = open_file_history_controller(
        qt_app, tmp_path, history=history
    )
    loading: list[tuple[str, str, int]] = []
    loaded: list[tuple[str, str, int, FileHistoryPage]] = []
    controller.file_history_loading.connect(
        lambda h, p, skip: loading.append((h, p, skip))
    )
    controller.file_history_loaded.connect(
        lambda h, p, skip, page: loaded.append((h, p, skip, page))
    )

    assert controller.load_file_history(start.hash, "file.txt") is True
    wait_until(qt_app, lambda: bool(loaded))

    assert loading == [(start.hash, "file.txt", 0)]
    assert loaded[0][:3] == (start.hash, "file.txt", 0)
    assert loaded[0][3].entries == (entry,)
    assert history_service.file_history_requests == [
        (start.hash, "file.txt", 100, 0)
    ]
    controller.wait_for_done()


def test_file_history_next_page_passes_skip_without_restarting(
    qt_app, tmp_path: Path
) -> None:
    first = make_entry(make_commit("one"), FileChangeType.MODIFIED)
    second = make_entry(make_commit("two"), FileChangeType.ADDED)
    history = FakeHistoryService(
        (make_commit("start"),), file_history=(first, second)
    )
    controller, history_service, start = open_file_history_controller(
        qt_app, tmp_path, history=history
    )
    loaded: list[tuple[int, FileHistoryPage]] = []
    controller.file_history_loaded.connect(
        lambda h, p, skip, page: loaded.append((skip, page))
    )

    assert controller.load_file_history(start.hash, "file.txt", skip=0)
    wait_until(qt_app, lambda: bool(loaded))
    assert controller.load_file_history(start.hash, "file.txt", skip=1)
    wait_until(qt_app, lambda: len(loaded) == 2)

    assert [request[-1] for request in history_service.file_history_requests] == [0, 1]
    assert loaded[1][1].entries == (second,)
    controller.wait_for_done()


def test_new_file_history_request_drops_the_previous_result(
    qt_app, tmp_path: Path
) -> None:
    gate = threading.Event()
    started = threading.Event()
    history = FakeHistoryService(
        (make_commit("start"),),
        file_history=(make_entry(make_commit("one"), FileChangeType.MODIFIED),),
        file_history_gate=gate,
        file_history_started=started,
    )
    controller, _, start = open_file_history_controller(qt_app, tmp_path, history=history)
    loaded: list[tuple[str, int]] = []
    controller.file_history_loaded.connect(
        lambda h, p, skip, page: loaded.append((p, skip))
    )

    assert controller.load_file_history(start.hash, "first.txt")
    wait_until(qt_app, started.is_set)
    # Новая история другого файла отменяет результат прежнего запроса.
    assert controller.load_file_history(start.hash, "second.txt")

    gate.set()
    wait_until(
        qt_app, lambda: "file-history" not in controller.active_task_names()
    )
    qt_app.processEvents()

    assert all(path == "second.txt" for path, _skip in loaded)
    assert loaded, "второй запрос должен завершиться"
    controller.wait_for_done()


def test_file_history_failure_is_reported_and_requires_a_repository(
    qt_app, tmp_path: Path
) -> None:
    error = GitCommandError(128, command=("git", "log"))
    history = FakeHistoryService(
        (make_commit("start"),), file_history_error=error
    )
    controller, _, start = open_file_history_controller(qt_app, tmp_path, history=history)
    failures: list[TaskFailure] = []
    controller.file_history_failed.connect(
        lambda h, p, skip, failure: failures.append(failure)
    )

    assert controller.load_file_history(start.hash, "file.txt")
    wait_until(qt_app, lambda: bool(failures))
    assert failures[0].exception is error

    closed, _, _, _ = build_controller(
        repository=make_repository(tmp_path, head_commit=None)
    )
    assert closed.load_file_history(start.hash, "file.txt") is False
    assert closed.load_file_history("", "file.txt") is False
    assert closed.load_file_history(start.hash, "") is False
    controller.wait_for_done()
    closed.wait_for_done()


def test_file_history_diff_is_loaded_for_the_entry_commit(
    qt_app, tmp_path: Path
) -> None:
    entry_commit = make_commit("entry", parents=("p" * 40,))
    diff = Diff(path="file.txt", text="+new\n", base_commit_hash="p" * 40)
    controller, _, _, diff_service = build_controller(
        repository=make_repository(tmp_path, head_commit=make_commit("start").hash),
        commits=(make_commit("start"),),
        files=(FileChange(path="file.txt", change_type=FileChangeType.MODIFIED),),
        diff=diff,
    )
    loading: list[tuple[str, str]] = []
    loaded: list[tuple[str, str, Diff]] = []
    controller.file_history_diff_loading.connect(
        lambda h, p: loading.append((h, p))
    )
    controller.file_history_diff_loaded.connect(
        lambda h, p, value: loaded.append((h, p, value))
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)

    assert controller.load_file_history_diff(
        entry_commit,
        FileChange(path="file.txt", change_type=FileChangeType.MODIFIED),
    )
    wait_until(qt_app, lambda: bool(loaded))

    assert loading == [(entry_commit.hash, "file.txt")]
    assert loaded == [(entry_commit.hash, "file.txt", diff)]
    controller.wait_for_done()



# --- незавершённая Git-операция (FR-GITOPS-01–03) ---


def _operation_state(
    kind=GitOperationKind.CHERRY_PICK,
    *,
    conflicted_paths: tuple[str, ...] = ("conflict.txt",),
    can_continue: bool = False,
    can_abort: bool = True,
    can_skip: bool = True,
):
    return GitOperationState(
        kind=kind,
        conflicted_paths=conflicted_paths,
        can_continue=can_continue,
        can_abort=can_abort,
        can_skip=can_skip,
        reason="unmerged-conflicts",
    )


def test_load_changes_publishes_operation_state(qt_app, tmp_path: Path) -> None:
    repository = make_repository(tmp_path, head_commit="a" * 40)
    conflict = ChangedFile(
        path="conflict.txt",
        is_conflicted=True,
        conflict_type=ConflictType.BOTH_MODIFIED,
    )
    changes = FakeChangesService((conflict,))
    state = _operation_state()
    operation = FakeGitOperationService(changes, state=state)
    controller, _, _, _ = build_controller(
        repository=repository,
        changes_service=changes,
        operation_service=operation,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.repository is not None)
    states: list[object] = []
    loaded: list[object] = []
    controller.operation_state_changed.connect(states.append)
    controller.changes_loaded.connect(loaded.append)

    assert controller.load_changes() is True

    wait_until(qt_app, lambda: bool(states and loaded))
    assert states == [state]
    assert loaded == [(conflict,)]
    assert controller.operation_state is state
    assert controller.changes == (conflict,)


def test_stale_session_does_not_apply_operation_snapshot(qt_app, tmp_path: Path) -> None:
    repository = make_repository(tmp_path, head_commit="a" * 40)
    controller, _, _, _ = build_controller(repository=repository)
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.repository is not None)
    published: list[object] = []
    controller.operation_state_changed.connect(published.append)
    from git_visualizer.application.services.operation_service import (
        GitOperationSnapshot,
    )

    snapshot = GitOperationSnapshot(changes=(), state=_operation_state())

    controller._handle_changes_snapshot_loaded(controller._session - 1, snapshot)

    assert published == []


def test_stale_operation_id_does_not_apply_mark_resolved(qt_app, tmp_path: Path) -> None:
    repository = make_repository(tmp_path, head_commit="a" * 40)
    controller, _, _, _ = build_controller(repository=repository)
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.repository is not None)
    published: list[str] = []
    finished: list[tuple[str, bool]] = []
    controller.operation_state_changed.connect(published.append)
    controller.conflict_resolution_finished.connect(
        lambda path, resolved: finished.append((path, resolved))
    )
    from git_visualizer.application.services.operation_service import (
        ConflictResolutionResult,
        GitOperationSnapshot,
    )

    result = ConflictResolutionResult(
        path="conflict.txt",
        resolved=True,
        snapshot=GitOperationSnapshot(changes=(), state=None),
    )

    controller._handle_conflict_resolved(
        controller._session, controller._operation_id + 1, "conflict.txt", result
    )

    assert published == []
    assert finished == []


def test_active_operation_blocks_stage_and_commit_in_worker(
    qt_app, tmp_path: Path
) -> None:
    from git_visualizer.application.errors import OperationWriteBlockedError

    repository = make_repository(tmp_path, head_commit="a" * 40)
    changes = FakeChangesService(
        (ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),)
    )
    commit_service = FakeCommitService()
    operation = FakeGitOperationService(changes, state=_operation_state())
    controller, _, _, _ = build_controller(
        repository=repository,
        changes_service=changes,
        commit_service=commit_service,
        operation_service=operation,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.repository is not None)
    failures: list[TaskFailure] = []
    controller.changes_operation_failed.connect(failures.append)

    assert controller.stage_file(changes.changes[0]) is True
    wait_until(qt_app, lambda: bool(failures))
    assert isinstance(failures[0].exception, OperationWriteBlockedError)
    assert changes.stage_requests == []

    commit_failures: list[TaskFailure] = []
    controller.commit_failed.connect(commit_failures.append)
    assert controller.commit("message") is True
    wait_until(qt_app, lambda: bool(commit_failures))
    assert isinstance(commit_failures[0].exception, OperationWriteBlockedError)
    assert commit_service.requests == []


def test_mark_resolved_publishes_snapshot(qt_app, tmp_path: Path) -> None:
    from git_visualizer.application.services.operation_service import (
        GitOperationSnapshot,
    )

    repository = make_repository(tmp_path, head_commit="a" * 40)
    conflict = ChangedFile(path="conflict.txt", is_conflicted=True)
    changes = FakeChangesService((conflict,))
    operation = FakeGitOperationService(
        changes,
        state=_operation_state(),
        operation_snapshot=GitOperationSnapshot(changes=(), state=None),
    )
    controller, _, _, _ = build_controller(
        repository=repository,
        changes_service=changes,
        operation_service=operation,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.repository is not None)
    finished: list[tuple[str, bool]] = []
    controller.conflict_resolution_finished.connect(
        lambda path, resolved: finished.append((path, resolved))
    )

    assert controller.mark_conflict_resolved("conflict.txt") is True

    wait_until(qt_app, lambda: bool(finished))
    assert operation.mark_requests == ["conflict.txt"]
    assert finished == [("conflict.txt", True)]
    assert controller.operation_state is None


def test_continue_operation_emits_result_and_reloads(qt_app, tmp_path: Path) -> None:
    repository = make_repository(tmp_path, head_commit="a" * 40)
    changes = FakeChangesService(())
    operation = FakeGitOperationService(changes, state=_operation_state())
    controller, _, _, _ = build_controller(
        repository=repository,
        changes_service=changes,
        operation_service=operation,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    succeeded: list[str] = []
    reloaded: list[object] = []
    controller.operation_action_succeeded.connect(succeeded.append)
    controller.repository_loaded.connect(reloaded.append)

    assert controller.continue_operation() is True
    wait_until(qt_app, lambda: bool(reloaded))

    assert operation.continue_requests == 1
    assert succeeded == ["continue"]
    assert controller.operation_state is None


def test_reopened_repository_cannot_start_a_second_write_during_continue(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = make_repository(tmp_path, head_commit="a" * 40)
    operation = FakeGitOperationService(FakeChangesService(()), state=_operation_state())
    controller, _, _, _ = build_controller(repository=repository, operation_service=operation)
    started = threading.Event()
    release = threading.Event()
    continue_operation = operation.continue_operation

    def blocked_continue(repository: Repository, *, expected_kind=None):
        started.set()
        assert release.wait(5)
        return continue_operation(repository)

    monkeypatch.setattr(operation, "continue_operation", blocked_continue)
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    succeeded: list[str] = []
    controller.operation_action_succeeded.connect(succeeded.append)
    try:
        assert controller.continue_operation()
        wait_until(qt_app, started.is_set)
        controller.close_repository()
        controller.open_repository(str(tmp_path))
        wait_until(qt_app, lambda: controller.workspace is not None)
        assert not controller.abort_operation()
    finally:
        release.set()
        wait_until(qt_app, lambda: not controller.active_task_names())

    assert succeeded == []
    assert controller.abort_operation()
    wait_until(qt_app, lambda: not controller.active_task_names())


@pytest.mark.parametrize("close_during_clone", [False, True])
def test_clone_failure_is_delivered_only_to_its_session(
    qt_app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, close_during_clone: bool
) -> None:
    repository = make_repository(tmp_path, head_commit=None)
    controller, repository_service, _, _ = build_controller(repository=repository)
    error = RuntimeError("clone failed")
    failures: list[TaskFailure] = []
    controller.clone_failed.connect(failures.append)

    def fail_clone(*, source: str, destination: str) -> Repository:
        raise error

    monkeypatch.setattr(repository_service, "clone_repository", fail_clone, raising=False)
    assert controller.clone_repository(source="origin", destination=str(tmp_path))
    if close_during_clone:
        controller.close_repository()
    wait_until(qt_app, lambda: not controller.active_task_names())

    assert [failure.exception for failure in failures] == ([] if close_during_clone else [error])


def test_skip_and_abort_are_submitted_with_common_key(qt_app, tmp_path: Path) -> None:
    repository = make_repository(tmp_path, head_commit="a" * 40)
    operation = FakeGitOperationService(FakeChangesService(()), state=_operation_state())
    controller, _, _, _ = build_controller(
        repository=repository,
        operation_service=operation,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.repository is not None)

    assert controller.skip_operation() is True
    wait_until(
        qt_app,
        lambda: operation.skip_requests == 1
        and not controller.active_task_names(),
    )
    assert operation.skip_requests == 1

    operation.state = _operation_state()
    assert controller.abort_operation() is True
    wait_until(
        qt_app,
        lambda: operation.abort_requests == 1
        and not controller.active_task_names(),
    )
    assert operation.abort_requests == 1


@pytest.mark.parametrize("action", ["branch", "identity", "stash-drop"])
def test_legacy_write_reloads_operation_state(qt_app, tmp_path: Path, action: str) -> None:
    repository = make_repository(tmp_path, head_commit="a" * 40)
    changes = FakeChangesService(())
    operations = FakeGitOperationService(changes)
    controller, _, _, _ = build_controller(
        repository=repository, changes_service=changes, operation_service=operations
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.workspace is not None)
    assert controller.operation_state is None
    if action == "stash-drop":
        entry = StashEntry(selector="stash@{0}", commit_hash="a" * 40, message="work")
        controller.stash_operation_succeeded.connect(
            lambda *_: setattr(operations, "state", _operation_state())
        )
        assert controller.drop_stash(entry)
    else:
        operations.state = _operation_state()
        if action == "branch":
            assert controller.switch_branch("other")
        else:
            assert controller.update_local_identity("Test", "test@example.com")
    wait_until(qt_app, lambda: not controller.active_task_names())
    assert operations.state is not None
    assert controller.operation_state is operations.state


def test_every_existing_write_action_is_blocked_by_an_active_operation(
    qt_app, tmp_path: Path
) -> None:
    """Все существующие записи идут через общий guard и отклоняются операцией."""
    from git_visualizer.application.errors import OperationWriteBlockedError
    from git_visualizer.domain.enums import FileChangeType
    from git_visualizer.domain.models import ChangedFile, StashEntry

    repository = make_repository(tmp_path, head_commit="a" * 40)
    changes = FakeChangesService(
        (ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),)
    )
    operation = FakeGitOperationService(changes, state=_operation_state())
    controller, _, _, _ = build_controller(
        repository=repository,
        changes_service=changes,
        operation_service=operation,
    )
    controller.open_repository(str(tmp_path))
    wait_until(qt_app, lambda: controller.repository is not None)
    file = changes.changes[0]
    entry = StashEntry(selector="stash@{0}", commit_hash="b" * 40, message="s")

    signals = {
        "changes": [],
        "commit": [],
        "branch": [],
        "tag": [],
        "remote": [],
        "remote_config": [],
        "stash": [],
        "identity": [],
    }
    controller.changes_operation_failed.connect(signals["changes"].append)
    controller.commit_failed.connect(signals["commit"].append)
    controller.branch_operation_failed.connect(
        lambda _op, _name, failure: signals["branch"].append(failure)
    )
    controller.tag_operation_failed.connect(
        lambda _op, _name, failure: signals["tag"].append(failure)
    )
    controller.remote_operation_failed.connect(
        lambda _context, failure: signals["remote"].append(failure)
    )
    controller.remote_configuration_failed.connect(
        lambda _context, failure: signals["remote_config"].append(failure)
    )
    controller.stash_operation_failed.connect(
        lambda _context, failure: signals["stash"].append(failure)
    )
    controller.identity_update_failed.connect(
        lambda _scope, failure: signals["identity"].append(failure)
    )

    actions = [
        ("changes", lambda: controller.stage_file(file)),
        ("changes", lambda: controller.unstage_file(file)),
        ("changes", lambda: controller.stage_files((file,))),
        ("changes", lambda: controller.unstage_files((file,))),
        ("changes", lambda: controller.stage_all()),
        ("changes", lambda: controller.unstage_all()),
        ("changes", lambda: controller.discard_file(file)),
        ("changes", lambda: controller.discard_files((file,))),
        ("changes", lambda: controller.stage_hunk(file, hunk_index=0, source_fingerprint="f")),
        ("changes", lambda: controller.unstage_hunk(file, hunk_index=0, source_fingerprint="f")),
        ("commit", lambda: controller.commit("message")),
        ("branch", lambda: controller.create_branch("feature")),
        ("branch", lambda: controller.switch_branch("main")),
        ("branch", lambda: controller.rename_branch("main", "other")),
        ("branch", lambda: controller.delete_branch("feature")),
        ("branch", lambda: controller.create_tracking_branch("origin/main", "local")),
        ("branch", lambda: controller.set_upstream("main", "origin/main")),
        ("branch", lambda: controller.unset_upstream("main")),
        ("tag", lambda: controller.create_lightweight_tag("v1", "a" * 40)),
        ("tag", lambda: controller.create_annotated_tag("v1", "a" * 40, "msg")),
        ("tag", lambda: controller.delete_tag("v1")),
        ("remote", lambda: controller.fetch("origin")),
        ("remote", lambda: controller.pull()),
        ("remote", lambda: controller.push()),
        ("remote", lambda: controller.push_initial("origin")),
        ("remote", lambda: controller.delete_remote_branch("origin", "feature")),
        ("remote", lambda: controller.push_tag("origin", "v1")),
        ("remote", lambda: controller.delete_remote_tag("origin", "v1")),
        ("remote_config", lambda: controller.add_remote("origin", "https://example.com/r.git")),
        ("remote_config", lambda: controller.edit_remote("origin", new_name="o2", url="https://example.com/r.git")),
        ("remote_config", lambda: controller.remove_remote("origin")),
        ("stash", lambda: controller.create_stash("message")),
        ("stash", lambda: controller.apply_stash(entry)),
        ("stash", lambda: controller.pop_stash(entry)),
        ("stash", lambda: controller.drop_stash(entry)),
        ("identity", lambda: controller.update_local_identity("Test", "test@example.com")),
        ("identity", lambda: controller.update_global_identity("Test", "test@example.com")),
    ]

    for channel, action in actions:
        before = len(signals[channel])
        assert action() is True
        wait_until(
            qt_app,
            lambda: len(signals[channel]) == before + 1,
            timeout=10.0,
        )
        controller.wait_for_done()
        assert isinstance(
            signals[channel][-1].exception, OperationWriteBlockedError
        )

    # Ни один подменённый сервис не получил запрос: guard выполнился до Git.
    assert changes.stage_requests == []
    assert changes.unstage_requests == []
    assert changes.stage_all_requests == 0
    assert changes.unstage_all_requests == 0
    assert changes.discard_requests == []
