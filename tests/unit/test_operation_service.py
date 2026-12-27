"""Unit-тесты Application-сценариев незавершённой Git-операции (FR-GITOPS-01–03)."""

from __future__ import annotations

from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    ConflictPathNotUnmergedError,
    OperationIncompleteError,
    OperationNotAvailableError,
    OperationWriteBlockedError,
)
from git_visualizer.application.services.operation_service import (
    DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS,
    ConflictResolutionResult,
    GitOperationService,
    GitOperationSnapshot,
)
from git_visualizer.domain.enums import ConflictType
from git_visualizer.domain.models import ChangedFile, Repository
from git_visualizer.domain.models.operation import (
    REASON_NO_STAGED_CHANGES,
    REASON_UNMERGED_CONFLICTS,
    GitOperationKind,
    GitOperationState,
)
from git_visualizer.infrastructure.git.git_repository import (
    build_operation_abort_arguments,
    build_operation_continue_arguments,
    build_operation_markers_arguments,
    build_operation_skip_arguments,
    build_rename_status_arguments,
    build_stage_conflict_arguments,
    _classify_operation_markers,
)

REPOSITORY = Repository(
    path=Path("repo"), name="repo", current_branch="main", head_commit="a" * 40
)


def merge_state(**overrides) -> GitOperationState:
    values = {
        "kind": GitOperationKind.MERGE,
        "conflicted_paths": ("conflict.txt",),
        "can_continue": False,
        "can_abort": False,
        "can_skip": False,
        "reason": None,
    }
    values.update(overrides)
    return GitOperationState(**values)


def cherry_state(**overrides) -> GitOperationState:
    values = {
        "kind": GitOperationKind.CHERRY_PICK,
        "conflicted_paths": ("conflict.txt",),
        "can_continue": False,
        "can_abort": False,
        "can_skip": False,
        "reason": None,
    }
    values.update(overrides)
    return GitOperationState(**values)


def conflicted(path: str, *, old_path: str | None = None) -> ChangedFile:
    return ChangedFile(
        path=path,
        is_conflicted=True,
        old_path=old_path,
        conflict_type=ConflictType.BOTH_MODIFIED,
    )


class FakePort:
    """Подменённый GitRepositoryPort: запоминает команды и возвращает сценарий."""

    def __init__(
        self,
        *,
        state: GitOperationState | None = None,
        changes: tuple[ChangedFile, ...] = (),
        after_stage_state: GitOperationState | None = None,
        after_stage_changes: tuple[ChangedFile, ...] | None = None,
        after_action_state: GitOperationState | None = None,
        after_action_changes: tuple[ChangedFile, ...] = (),
    ) -> None:
        self.state = state
        self.changes = changes
        self.after_stage_state = after_stage_state
        self.after_stage_changes = after_stage_changes
        self.after_action_state = after_action_state
        self.after_action_changes = after_action_changes
        self.timeouts: list[float] = []
        self.staged: list[tuple[str, ...]] = []
        self.continued: list[GitOperationKind] = []
        self.aborted: list[GitOperationKind] = []
        self.skipped: list[GitOperationKind] = []

    def get_operation_state(self, *, timeout: float):
        self.timeouts.append(timeout)
        return self.state

    def get_status(self):
        return self.changes

    def get_operation_state_and_changes(self, *, timeout, known_changes=None):
        state = self.get_operation_state(timeout=timeout)
        return state, known_changes if state is None and known_changes is not None else self.get_status()

    def stage_conflict_paths(self, *, paths, timeout: float):
        self.timeouts.append(timeout)
        self.staged.append(tuple(paths))
        if self.after_stage_state is not None:
            self.state = self.after_stage_state
        if self.after_stage_changes is not None:
            self.changes = self.after_stage_changes

    def continue_operation(self, *, kind: GitOperationKind, timeout: float):
        self.timeouts.append(timeout)
        self.continued.append(kind)
        self.state = self.after_action_state
        self.changes = self.after_action_changes

    def abort_operation(self, *, kind: GitOperationKind, timeout: float):
        self.timeouts.append(timeout)
        self.aborted.append(kind)
        self.state = self.after_action_state
        self.changes = self.after_action_changes

    def skip_operation(self, *, kind: GitOperationKind, timeout: float):
        self.timeouts.append(timeout)
        self.skipped.append(kind)
        self.state = self.after_action_state
        self.changes = self.after_action_changes


def make_service(port: FakePort, *, timeout: float = DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS):
    return GitOperationService(lambda _path: port, timeout=timeout)


# --- возможности ---


def test_no_operation_returns_snapshot_without_state() -> None:
    port = FakePort(changes=())

    snapshot = make_service(port).get_snapshot(REPOSITORY)

    assert snapshot == GitOperationSnapshot(changes=(), state=None)
    assert port.timeouts == [DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS]


def test_merge_capabilities_require_no_conflicts() -> None:
    port = FakePort(
        state=merge_state(),
        changes=(conflicted("conflict.txt"),),
    )

    state = make_service(port).get_snapshot(REPOSITORY).state

    assert state is not None
    assert state.kind is GitOperationKind.MERGE
    assert state.conflicted_paths == ("conflict.txt",)
    assert state.can_continue is False
    assert state.can_abort is True
    assert state.can_skip is False
    assert state.reason == REASON_UNMERGED_CONFLICTS


def test_merge_can_continue_without_conflicts() -> None:
    port = FakePort(
        state=merge_state(conflicted_paths=()),
        changes=(),
    )

    state = make_service(port).get_snapshot(REPOSITORY).state

    assert state is not None
    assert state.can_continue is True
    assert state.can_abort is True
    assert state.can_skip is False
    assert state.reason is None


def test_cherry_pick_with_conflicts_cannot_continue_but_can_skip_and_abort() -> None:
    port = FakePort(
        state=cherry_state(),
        changes=(conflicted("conflict.txt"),),
    )

    state = make_service(port).get_snapshot(REPOSITORY).state

    assert state is not None
    assert state.can_continue is False
    assert state.can_skip is True
    assert state.can_abort is True
    assert state.reason == REASON_UNMERGED_CONFLICTS


def test_empty_cherry_pick_can_skip_but_not_continue() -> None:
    port = FakePort(
        state=cherry_state(conflicted_paths=(), can_abort=False),
        changes=(),
    )

    state = make_service(port).get_snapshot(REPOSITORY).state

    assert state is not None
    assert state.can_continue is False
    assert state.can_skip is True
    assert state.can_abort is True
    assert state.reason == REASON_NO_STAGED_CHANGES


def test_cherry_pick_can_continue_only_with_staged_changes() -> None:
    from git_visualizer.domain.enums import FileChangeType

    staged = ChangedFile(path="resolved.txt", staged_change=FileChangeType.ADDED)
    port = FakePort(
        state=cherry_state(conflicted_paths=(), can_abort=False),
        changes=(staged,),
    )

    state = make_service(port).get_snapshot(REPOSITORY).state

    assert state is not None
    assert state.can_continue is True
    assert state.can_skip is True
    assert state.reason is None


def test_revert_uses_the_same_empty_and_conflict_rules() -> None:
    port = FakePort(
        state=cherry_state(kind=GitOperationKind.REVERT, conflicted_paths=()),
        changes=(),
    )

    state = make_service(port).get_snapshot(REPOSITORY).state

    assert state is not None
    assert state.kind is GitOperationKind.REVERT
    assert state.can_continue is False
    assert state.can_skip is True
    assert state.can_abort is True


@pytest.mark.parametrize(
    "state",
    [
        GitOperationState(kind=GitOperationKind.UNSUPPORTED, reason="rebase-in-progress"),
        GitOperationState(kind=GitOperationKind.UNKNOWN, reason="ambiguous-markers"),
    ],
)
def test_unsupported_and_unknown_never_offer_actions(state: GitOperationState) -> None:
    port = FakePort(state=state, changes=(conflicted("conflict.txt"),))

    snapshot = make_service(port).get_snapshot(REPOSITORY)

    assert snapshot.state is not None
    assert snapshot.state.conflicted_paths == ("conflict.txt",)
    assert snapshot.state.can_continue is False
    assert snapshot.state.can_abort is False
    assert snapshot.state.can_skip is False


# --- блокировка записи ---


@pytest.mark.parametrize(
    "state",
    [
        merge_state(),
        GitOperationState(kind=GitOperationKind.UNSUPPORTED, reason="rebase-in-progress"),
        GitOperationState(kind=GitOperationKind.UNKNOWN, reason="ambiguous-markers"),
    ],
)
def test_ensure_writes_allowed_blocks_any_operation(state: GitOperationState) -> None:
    port = FakePort(state=state)

    with pytest.raises(OperationWriteBlockedError) as raised:
        make_service(port).ensure_writes_allowed(REPOSITORY)

    assert raised.value.state is state


def test_ensure_writes_allowed_passes_without_operation() -> None:
    port = FakePort(state=None)

    make_service(port).ensure_writes_allowed(REPOSITORY)

    assert port.timeouts == [DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS]


# --- отметка разрешённого файла ---


def test_mark_resolved_stages_exactly_the_conflict_path() -> None:
    port = FakePort(
        state=merge_state(),
        changes=(conflicted("conflict.txt"),),
        after_stage_state=merge_state(conflicted_paths=(), can_continue=True),
        after_stage_changes=(),
    )

    result = make_service(port).mark_resolved(REPOSITORY, "conflict.txt")

    assert port.staged == [("conflict.txt",)]
    assert result.path == "conflict.txt"
    assert result.resolved is True
    assert result.snapshot.state is not None
    assert result.snapshot.state.can_continue is True


def test_mark_resolved_stages_only_the_unmerged_entry_path() -> None:
    """Для rename/delete старый путь не передаётся: его уже нет в index.

    ``git add -A -- old.txt`` завершился бы ошибкой pathspec. Нового пути
    достаточно, а старый сохранён в ``ChangedFile.old_path`` для отображения.
    """
    port = FakePort(
        state=merge_state(),
        changes=(conflicted("new.txt", old_path="old.txt"),),
        after_stage_state=merge_state(conflicted_paths=()),
        after_stage_changes=(),
    )

    make_service(port).mark_resolved(REPOSITORY, "new.txt")

    assert port.staged == [("new.txt",)]


def test_mark_resolved_keeps_rename_rename_entries_separate() -> None:
    port = FakePort(
        state=merge_state(),
        changes=(
            conflicted("new_main.txt"),
            conflicted("new_side.txt"),
            conflicted("old.txt"),
        ),
        after_stage_state=merge_state(conflicted_paths=()),
        after_stage_changes=(),
    )

    make_service(port).mark_resolved(REPOSITORY, "old.txt")

    assert port.staged == [("old.txt",)]


def test_mark_resolved_rejects_path_outside_unmerged_entries() -> None:
    port = FakePort(
        state=merge_state(),
        changes=(conflicted("conflict.txt"),),
    )

    with pytest.raises(ConflictPathNotUnmergedError):
        make_service(port).mark_resolved(REPOSITORY, "ordinary.txt")


def test_mark_resolved_reports_when_git_keeps_the_entry() -> None:
    port = FakePort(
        state=merge_state(),
        changes=(conflicted("conflict.txt"),),
        after_stage_state=merge_state(),
        after_stage_changes=(conflicted("conflict.txt"),),
    )

    result = make_service(port).mark_resolved(REPOSITORY, "conflict.txt")

    assert result.resolved is False


def test_mark_resolved_requires_supported_operation() -> None:
    port = FakePort(
        state=GitOperationState(kind=GitOperationKind.UNSUPPORTED, reason="rebase-in-progress"),
        changes=(),
    )

    with pytest.raises(OperationNotAvailableError):
        make_service(port).mark_resolved(REPOSITORY, "conflict.txt")


# --- Continue/Skip/Abort ---


def test_continue_uses_the_detected_kind_and_requires_capability() -> None:
    port = FakePort(
        state=merge_state(conflicted_paths=(), can_continue=True),
        changes=(),
    )

    snapshot = make_service(port).continue_operation(REPOSITORY)

    assert port.continued == [GitOperationKind.MERGE]
    assert snapshot.state is None


def test_continue_is_rejected_with_conflicts_without_running_git() -> None:
    port = FakePort(
        state=merge_state(conflicted_paths=("conflict.txt",)),
        changes=(conflicted("conflict.txt"),),
    )

    with pytest.raises(OperationNotAvailableError):
        make_service(port).continue_operation(REPOSITORY)

    assert port.continued == []


def test_continue_reports_operation_that_remains_active() -> None:
    port = FakePort(
        state=merge_state(conflicted_paths=(), can_continue=True),
        changes=(),
        after_action_state=merge_state(conflicted_paths=(), can_continue=True),
        after_action_changes=(),
    )

    with pytest.raises(OperationIncompleteError):
        make_service(port).continue_operation(REPOSITORY)


@pytest.mark.parametrize("action", ["continue", "skip", "abort"])
def test_operation_action_rejects_a_different_kind_than_the_one_selected(action: str) -> None:
    from git_visualizer.domain.enums import FileChangeType

    port = FakePort(
        state=cherry_state(kind=GitOperationKind.REVERT),
        changes=(ChangedFile(path="ready.txt", staged_change=FileChangeType.MODIFIED),),
    )
    service = make_service(port)

    with pytest.raises(OperationNotAvailableError):
        getattr(service, f"{action}_operation")(
            REPOSITORY, expected_kind=GitOperationKind.CHERRY_PICK
        )

    assert port.continued == []
    assert port.skipped == []
    assert port.aborted == []


def test_skip_is_rejected_for_merge() -> None:
    port = FakePort(
        state=merge_state(conflicted_paths=(), can_continue=True),
        changes=(),
    )

    with pytest.raises(OperationNotAvailableError):
        make_service(port).skip_operation(REPOSITORY)

    assert port.skipped == []


def test_skip_and_abort_use_the_detected_kind() -> None:
    port = FakePort(
        state=cherry_state(),
        changes=(conflicted("conflict.txt"),),
    )
    service = make_service(port)

    service.skip_operation(REPOSITORY)
    port.state = cherry_state()
    service.abort_operation(REPOSITORY)

    assert port.skipped == [GitOperationKind.CHERRY_PICK]
    assert port.aborted == [GitOperationKind.CHERRY_PICK]


def test_snapshot_returns_explicit_result_type() -> None:
    result = ConflictResolutionResult(
        path="a", resolved=True, snapshot=GitOperationSnapshot(changes=(), state=None)
    )

    assert result.resolved is True


# --- точный argv и marker-комбинации ---


def test_operation_continue_arguments_disable_editor() -> None:
    assert build_operation_continue_arguments(GitOperationKind.MERGE) == [
        "-c", "core.editor=true", "merge", "--continue"
    ]
    assert build_operation_continue_arguments(GitOperationKind.CHERRY_PICK) == [
        "-c", "core.editor=true", "cherry-pick", "--continue"
    ]
    assert build_operation_continue_arguments(GitOperationKind.REVERT) == [
        "-c", "core.editor=true", "revert", "--continue"
    ]


def test_operation_abort_and_skip_arguments() -> None:
    assert build_operation_abort_arguments(GitOperationKind.MERGE) == [
        "merge", "--abort"
    ]
    assert build_operation_abort_arguments(GitOperationKind.CHERRY_PICK) == [
        "cherry-pick", "--abort"
    ]
    assert build_operation_abort_arguments(GitOperationKind.REVERT) == [
        "revert", "--abort"
    ]
    assert build_operation_skip_arguments(GitOperationKind.CHERRY_PICK) == [
        "cherry-pick", "--skip"
    ]
    assert build_operation_skip_arguments(GitOperationKind.REVERT) == [
        "revert", "--skip"
    ]
    with pytest.raises(ValueError):
        build_operation_skip_arguments(GitOperationKind.MERGE)
    with pytest.raises(ValueError):
        build_operation_continue_arguments(GitOperationKind.UNSUPPORTED)


def test_stage_conflict_arguments_are_literal_and_limited_to_one_path() -> None:
    assert build_stage_conflict_arguments(("-dash name.txt",)) == [
        "--literal-pathspecs",
        "add",
        "-A",
        "--",
        "-dash name.txt",
    ]
    with pytest.raises(ValueError):
        build_stage_conflict_arguments(())
    with pytest.raises(ValueError):
        build_stage_conflict_arguments(("",))


def test_marker_and_rename_arguments_are_exact() -> None:
    arguments = build_operation_markers_arguments()
    assert arguments[:1] == ["rev-parse"]
    assert arguments.count("--git-path") == 9 and "REBASE_HEAD" in arguments and "BISECT_START" in arguments
    assert "MERGE_HEAD" in arguments and "sequencer" in arguments
    assert build_rename_status_arguments(base="base", source="HEAD") == [
        "diff", "--name-status", "-z", "-M", "base", "HEAD"
    ]


def test_marker_classification_combinations(tmp_path: Path) -> None:
    markers = {
        name: tmp_path / name
        for name in (
            "MERGE_HEAD",
            "CHERRY_PICK_HEAD",
            "REVERT_HEAD",
            "rebase-merge",
            "rebase-apply",
            "BISECT_LOG",
            "sequencer",
        )
    }
    assert _classify_operation_markers(markers) is None

    markers["MERGE_HEAD"].write_text("a" * 40, encoding="utf-8")
    state = _classify_operation_markers(markers)
    assert state is not None and state.kind is GitOperationKind.MERGE

    markers["CHERRY_PICK_HEAD"].write_text("a" * 40, encoding="utf-8")
    state = _classify_operation_markers(markers)
    assert state is not None and state.kind is GitOperationKind.UNKNOWN

    markers["sequencer"].mkdir()
    state = _classify_operation_markers(markers)
    assert state is not None and state.kind is GitOperationKind.UNSUPPORTED
    assert state.reason == "sequencer-in-progress"

    markers["sequencer"].rmdir()
    markers["rebase-merge"].mkdir()
    state = _classify_operation_markers(markers)
    assert state is not None and state.kind is GitOperationKind.UNKNOWN
    assert state.reason == "ambiguous-markers"


def test_conflicted_old_path_restoration_keeps_rename_rename_entries_separate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from git_visualizer.infrastructure.git.git_repository import GitRepository
    from git_visualizer.infrastructure.git.git_runner import GitRunner

    repository = GitRepository(GitRunner(), tmp_path)
    monkeypatch.setattr(
        repository,
        "_conflict_rename_pairs",
        lambda *_args, **_kwargs: (("old.txt", "new.txt"),),
    )
    changes = (
        ChangedFile(path="new.txt", is_conflicted=True),
        ChangedFile(path="other.txt", is_conflicted=True),
    )

    restored = repository._restore_conflicted_old_paths(
        changes, kind=GitOperationKind.REVERT, markers={}, timeout=30.0
    )

    assert restored[0].old_path == "old.txt"
    assert restored[1].old_path is None


def test_rename_rename_does_not_pair_old_and_new_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from git_visualizer.infrastructure.git.git_repository import GitRepository
    from git_visualizer.infrastructure.git.git_runner import GitRunner

    repository = GitRepository(GitRunner(), tmp_path)
    monkeypatch.setattr(
        repository,
        "_conflict_rename_pairs",
        lambda *_args, **_kwargs: (
            ("old.txt", "new_main.txt"),
            ("old.txt", "new_side.txt"),
        ),
    )
    changes = (
        ChangedFile(path="new_main.txt", is_conflicted=True),
        ChangedFile(path="new_side.txt", is_conflicted=True),
        ChangedFile(path="old.txt", is_conflicted=True),
    )

    restored = repository._restore_conflicted_old_paths(
        changes, kind=GitOperationKind.MERGE, markers={}, timeout=30.0
    )

    assert all(change.old_path is None for change in restored)
