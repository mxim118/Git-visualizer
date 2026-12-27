"""Unit-тесты создания коммита: stdin, валидация сообщения и политика индекса."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    AmendUnavailableError,
    CherryPickUnavailableError,
    OperationWriteBlockedError,
    RevertUnavailableError,
)
from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import ChangedFile, Commit, GitOperationKind, GitOperationState, Repository
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitTimeoutError
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_commit_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitResult

H = "3" * 40
REPOSITORY = Repository(
    path=Path("repo"), name="repo", current_branch="main", head_commit=H
)


# --- аргументы Git и передача сообщения через stdin ---


def test_commit_arguments_read_message_from_stdin() -> None:
    assert build_commit_arguments() == ["commit", "-F", "-"]


class RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def run(self, args, *, cwd=None, check=True, stdin_data=None, timeout=None):
        self.calls.append(
            {
                "args": list(args),
                "cwd": cwd,
                "check": check,
                "stdin_data": stdin_data,
                "timeout": timeout,
            }
        )
        return GitResult(command=tuple(args), returncode=0, stdout="", stderr="")


def test_repository_commit_passes_message_only_through_stdin() -> None:
    runner = RecordingRunner()
    repository = GitRepository(runner, Path("repo"))
    message = "Заголовок\n\nТело с 'кавычками' и $символами\n"

    repository.commit(message)

    assert len(runner.calls) == 1
    call = runner.calls[0]
    assert call["args"] == ["commit", "-F", "-"]
    assert call["stdin_data"] == message
    # Сообщение не попадает в аргументы процесса (ни целиком, ни частями).
    assert message not in call["args"]
    assert call["cwd"] == Path("repo")
    assert call["check"] is True


# --- CommitService: валидация сообщения ---


@pytest.mark.parametrize("message", ["", " ", "   \n\t ", "\r\n  \r\n"])
def test_blank_message_is_rejected(message: str) -> None:
    with pytest.raises(ValueError):
        CommitService.validate_message(message)


def test_message_with_text_is_returned_unchanged() -> None:
    message = "  Subject  \n\n  Body  "

    assert CommitService.validate_message(message) == message


def test_blank_message_is_rejected_before_git_is_called() -> None:
    created: list[Path] = []

    def factory(path: Path) -> FakeGit:
        created.append(path)
        return FakeGit()

    with pytest.raises(ValueError):
        CommitService(factory).commit(REPOSITORY, "   ")

    assert created == []


# --- CommitService: коммит только из индекса ---


class FakeGit:
    def __init__(
        self,
        *,
        status: tuple[ChangedFile, ...] = (),
        status_error: BaseException | None = None,
        commit_error: BaseException | None = None,
    ) -> None:
        self.status = status
        self.status_error = status_error
        self.commit_error = commit_error
        self.status_requests = 0
        self.commit_calls: list[str] = []

    def get_status(self) -> tuple[ChangedFile, ...]:
        self.status_requests += 1
        if self.status_error is not None:
            raise self.status_error
        return self.status

    def commit(self, message: str) -> None:
        self.commit_calls.append(message)
        if self.commit_error is not None:
            raise self.commit_error


def build_service(git: FakeGit) -> CommitService:
    return CommitService(lambda path: git)


@pytest.mark.parametrize(
    "changes",
    [
        (),
        (ChangedFile(path="modified.txt", unstaged_change=FileChangeType.MODIFIED),),
        (ChangedFile(path="new.txt", is_untracked=True),),
        (ChangedFile(path="conflict.txt", is_conflicted=True),),
    ],
)
def test_commit_rejects_empty_index_before_running_git(
    changes: tuple[ChangedFile, ...],
) -> None:
    git = FakeGit(status=changes)

    with pytest.raises(ValueError):
        build_service(git).commit(REPOSITORY, "Message")

    assert git.status_requests == 1
    assert git.commit_calls == []


def test_commit_uses_current_status_and_passes_message() -> None:
    git = FakeGit(
        status=(
            ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),
            ChangedFile(path="unstaged.txt", unstaged_change=FileChangeType.MODIFIED),
            ChangedFile(path="untracked.txt", is_untracked=True),
        )
    )

    build_service(git).commit(REPOSITORY, "Commit message")

    assert git.status_requests == 1
    assert git.commit_calls == ["Commit message"]


def test_git_errors_are_propagated() -> None:
    status_error = GitCommandError(128, command=("git", "status"))
    commit_error = GitCommandError(1, command=("git", "commit", "-F", "-"))

    with pytest.raises(GitCommandError) as status_raised:
        build_service(FakeGit(status_error=status_error)).commit(REPOSITORY, "Message")
    assert status_raised.value is status_error

    git = FakeGit(
        status=(ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),),
        commit_error=commit_error,
    )
    with pytest.raises(GitCommandError) as commit_raised:
        build_service(git).commit(REPOSITORY, "Message")
    assert commit_raised.value is commit_error


def test_has_staged_changes_policy() -> None:
    staged = ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED)
    both = ChangedFile(
        path="both.txt",
        staged_change=FileChangeType.MODIFIED,
        unstaged_change=FileChangeType.MODIFIED,
    )
    unstaged = ChangedFile(path="unstaged.txt", unstaged_change=FileChangeType.MODIFIED)

    assert CommitService.has_staged_changes((staged, unstaged)) is True
    assert CommitService.has_staged_changes((both,)) is True
    assert CommitService.has_staged_changes((unstaged,)) is False
    assert CommitService.has_staged_changes(()) is False


ORIGINAL_MESSAGE = "Subject\n\nOriginal body\n\n\nSecond paragraph\n"
CHANGED_MESSAGE = ORIGINAL_MESSAGE.replace("Original body", "Edited body")
STAGED = ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED)
UNSTAGED = ChangedFile(path="unstaged.txt", unstaged_change=FileChangeType.MODIFIED)


class FakeAmendGit(FakeGit):
    def __init__(self) -> None:
        super().__init__()
        self.head: str | None = H
        self.operation: GitOperationState | None = None
        self.writable = True
        self.amend_calls: list[tuple[str | None, float]] = []

    def get_head_commit(self) -> str | None:
        return self.head

    def get_commit_message(self, head_hash: str) -> str:
        assert head_hash == H
        return ORIGINAL_MESSAGE

    def get_operation_state(self, *, timeout: float) -> GitOperationState | None:
        assert timeout == 120.0
        return self.operation

    def is_commit_writable(self) -> bool:
        return self.writable

    def amend_commit(self, *, message: str | None, timeout: float) -> None:
        self.amend_calls.append((message, timeout))


@pytest.mark.parametrize(
    ("message", "flags"),
    [(None, ["--no-edit"]), (CHANGED_MESSAGE, ["-F", "-"])],
)
def test_repository_amend_uses_agreed_flags_and_stdin(message, flags) -> None:
    runner = RecordingRunner()
    repository = GitRepository(runner, Path("repo"))

    repository.amend_commit(message=message, timeout=120.0)

    assert runner.calls == [{
        "args": ["-c", "commit.cleanup=verbatim", "commit", "--amend", *flags],
        "cwd": Path("repo"),
        "check": True,
        "stdin_data": message,
        "timeout": 120.0,
    }]


@pytest.mark.parametrize("changes", [(), (UNSTAGED,)])
def test_amend_rejects_unchanged_message_and_accepts_body_edit(changes) -> None:
    git = FakeAmendGit()
    git.status = changes
    service = build_service(git)
    preview = service.prepare_amend(REPOSITORY, H)
    assert preview.message == ORIGINAL_MESSAGE
    assert preview.staged_count == 0

    with pytest.raises(AmendUnavailableError, match="no_changes"):
        service.amend(REPOSITORY, H, preview.message)
    assert git.amend_calls == []

    service.amend(REPOSITORY, H, CHANGED_MESSAGE)
    assert git.amend_calls == [(CHANGED_MESSAGE, 120.0)]


def test_amend_uses_no_edit_when_only_index_changed() -> None:
    git = FakeAmendGit()
    git.status = (STAGED, UNSTAGED)
    service = build_service(git)
    preview = service.prepare_amend(REPOSITORY, H)

    service.amend(REPOSITORY, H, preview.message)

    assert preview.staged_count == 1
    assert git.amend_calls == [(None, 120.0)]


def test_amend_rejects_blank_message_before_requesting_git() -> None:
    def factory(path):
        pytest.fail("blank message reached Git")

    with pytest.raises(ValueError, match="Commit message"):
        CommitService(factory).amend(REPOSITORY, H, "  \t\n")


@pytest.mark.parametrize(
    ("attribute", "value", "reason"),
    [
        ("head", None, "no_head"),
        ("head", "4" * 40, "head_changed"),
        ("status", (STAGED, ChangedFile(path="conflict", is_conflicted=True)), "unmerged_files"),
        ("writable", False, "not_writable"),
        ("status", (UNSTAGED,), "no_changes"),
    ],
)
def test_amend_rechecks_preconditions_after_preview(attribute, value, reason) -> None:
    git = FakeAmendGit()
    git.status = (STAGED,)
    service = build_service(git)
    preview = service.prepare_amend(REPOSITORY, H)
    setattr(git, attribute, value)

    with pytest.raises(AmendUnavailableError, match=reason):
        service.amend(REPOSITORY, H, preview.message)
    assert git.amend_calls == []


@pytest.mark.parametrize("kind", list(GitOperationKind))
def test_amend_rechecks_operation_markers_after_preview(kind) -> None:
    git = FakeAmendGit()
    service = build_service(git)
    service.prepare_amend(REPOSITORY, H)
    git.operation = GitOperationState(kind=kind)

    with pytest.raises(OperationWriteBlockedError) as error:
        service.amend(REPOSITORY, H, CHANGED_MESSAGE)
    assert error.value.state is git.operation
    assert git.amend_calls == []


# --- Revert ---

PARENT = "6" * 40
TARGET = Commit(
    hash="7" * 40, short_hash="7" * 7, parent_hashes=(PARENT,),
    author_name="Test", author_email="test@example.com",
    authored_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
    committer_name="Test", committer_email="test@example.com",
    committed_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
    subject="Test target", body="",
)


class FakeRevertGit(FakeAmendGit):
    branch = "main"
    parents = (PARENT,)

    def get_current_branch(self) -> str | None:
        return self.branch

    def get_commit_parents(self, *, commit_hash: str, timeout: float):
        assert commit_hash == TARGET.hash
        assert timeout == 120.0
        return self.parents

    def is_patch_operation_writable(self) -> bool:
        return self.writable

    def revert_commit(self, *, commit_hash: str, timeout: float) -> None:
        self.revert_calls.append((commit_hash, timeout))
        if self.failure:
            self.operation = self.state_after_failure
            raise self.failure

    def __init__(self) -> None:
        super().__init__()
        self.revert_calls = []
        self.failure = None
        self.state_after_failure = None
        self.snapshot_requests = []

    def get_operation_state_and_changes(self, *, timeout: float, known_changes=None):
        # The real port reads one paired post-operation snapshot. Preserve
        # independence of pre-write checks and the fresh failure evidence.
        self.snapshot_requests.append((timeout, known_changes))
        assert timeout == 120.0 and known_changes is None
        return self.operation, self.status


@pytest.mark.parametrize("target_hash", [TARGET.short_hash, "HEAD", "HEAD..main", "-n", "a" * 40 + "\n"])
def test_revert_rejects_noncanonical_hash_before_git(target_hash) -> None:
    def unexpected_git(_path):
        pytest.fail("Git was called with an invalid commit model")

    with pytest.raises(RevertUnavailableError, match="invalid_hash"):
        CommitService(unexpected_git).revert(REPOSITORY, replace(TARGET, hash=target_hash))


@pytest.mark.parametrize("hash_length", [40, 64])
def test_revert_argv_contains_only_one_full_hash(hash_length) -> None:
    runner = RecordingRunner()
    git = GitRepository(runner, Path("repo"))
    target_hash = "1" * hash_length

    git.revert_commit(commit_hash=target_hash, timeout=120.0)

    assert runner.calls == [{
        "args": ["revert", "--no-edit", target_hash],
        "cwd": Path("repo"),
        "check": True,
        "stdin_data": None,
        "timeout": 120.0,
    }]


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("head", None, "no_head"),
        ("branch", None, "detached_head"),
        ("branch", "another-branch", "head_changed"),
        ("head", "8" * 40, "head_changed"),
        ("status", (STAGED,), "dirty_worktree"),
        ("status", (UNSTAGED,), "dirty_worktree"),
        ("writable", False, "not_writable"),
        ("parents", (), "root_commit"),
        ("parents", (PARENT, H), "merge_commit"),
        ("parents", (H,), "target_changed"),
    ],
)
def test_revert_checks_live_preconditions(field, value, reason) -> None:
    git = FakeRevertGit()
    setattr(git, field, value)

    with pytest.raises(RevertUnavailableError, match=reason):
        build_service(git).revert(REPOSITORY, TARGET)

    assert git.revert_calls == []


@pytest.mark.parametrize("kind", list(GitOperationKind))
def test_revert_rejects_any_active_operation(kind) -> None:
    git = FakeRevertGit()
    git.operation = GitOperationState(kind=kind)

    with pytest.raises(OperationWriteBlockedError):
        build_service(git).revert(REPOSITORY, TARGET)

    assert git.revert_calls == []


def test_revert_command_failure_is_a_conflict_only_with_revert_marker() -> None:
    git = FakeRevertGit()
    git.failure = GitCommandError(1, command=("git", "revert", "--no-edit", TARGET.hash))
    service = build_service(git)

    with pytest.raises(GitCommandError) as error:
        service.revert(REPOSITORY, TARGET)
    assert error.value is git.failure

    git.state_after_failure = GitOperationState(kind=GitOperationKind.REVERT)
    snapshot = service.revert(REPOSITORY, TARGET)
    assert snapshot.state is not None and snapshot.state.can_skip
    assert git.revert_calls == [(TARGET.hash, 120.0)] * 2
    assert git.snapshot_requests == [(120.0, None)] * 2
    assert git.status_requests == 2  # once per pre-write check

# --- Cherry-pick ---


class FakeCherryPickGit(FakeRevertGit):
    def __init__(self) -> None:
        super().__init__()
        self.already_ancestor = False
        self.ancestry_calls = []
        self.cherry_pick_calls = []
        self.status_after_failure = ()
        self.operation_reads = 0

    def get_operation_state(self, *, timeout: float) -> GitOperationState | None:
        self.operation_reads += 1
        return super().get_operation_state(timeout=timeout)

    def is_ancestor(self, *, ancestor_hash: str, descendant_hash: str, timeout: float) -> bool:
        self.ancestry_calls.append((ancestor_hash, descendant_hash, timeout))
        return self.already_ancestor

    def cherry_pick_commit(self, *, commit_hash: str, timeout: float) -> None:
        self.cherry_pick_calls.append((commit_hash, timeout))
        if self.failure:
            self.status = self.status_after_failure
            self.operation = self.state_after_failure
            raise self.failure


@pytest.mark.parametrize("hash_length", [40, 64])
def test_cherry_pick_passes_one_hash_and_checks_ancestry_with_separate_args(hash_length):
    runner = RecordingRunner()
    git = GitRepository(runner, Path("repo"))
    source, head = "1" * hash_length, "2" * hash_length

    assert git.is_ancestor(ancestor_hash=source, descendant_hash=head, timeout=120.0)
    git.cherry_pick_commit(commit_hash=source, timeout=120.0)

    assert [call["args"] for call in runner.calls] == [
        ["merge-base", "--is-ancestor", source, head],
        ["cherry-pick", source],
    ]
    assert [call["check"] for call in runner.calls] == [False, True]
    assert all(call["timeout"] == 120.0 for call in runner.calls)


@pytest.mark.parametrize("target_hash", [TARGET.short_hash, "HEAD", f"{H}..{PARENT}", f"{H} {PARENT}"])
def test_cherry_pick_rejects_revisions_ranges_and_multiple_hashes(target_hash):
    def unexpected_git(_path):
        pytest.fail("Git was called with an invalid commit model")

    with pytest.raises(CherryPickUnavailableError, match="invalid_hash"):
        CommitService(unexpected_git).cherry_pick(REPOSITORY, replace(TARGET, hash=target_hash))
    runner = RecordingRunner()
    with pytest.raises(ValueError, match="full commit hash"):
        GitRepository(runner, Path("repo")).cherry_pick_commit(
            commit_hash=target_hash, timeout=120.0
        )
    assert not runner.calls


@pytest.mark.parametrize(("parents", "reason"), [((), "root_commit"), ((PARENT, H), "merge_commit")])
def test_cherry_pick_rejects_root_and_merge_from_model_and_git(parents, reason):
    git = FakeCherryPickGit()
    service = build_service(git)
    with pytest.raises(CherryPickUnavailableError, match=reason):
        service.check_cherry_pick(REPOSITORY, replace(TARGET, parent_hashes=parents))
    git.parents = parents
    with pytest.raises(CherryPickUnavailableError, match=reason):
        service.cherry_pick(REPOSITORY, TARGET)
    assert not git.cherry_pick_calls
    assert not git.ancestry_calls


def test_cherry_pick_checks_ancestor_before_confirmation_and_again_under_lock():
    git = FakeCherryPickGit()
    service = build_service(git)
    service.check_cherry_pick(REPOSITORY, TARGET)
    git.already_ancestor = True

    with pytest.raises(CherryPickUnavailableError, match="already_ancestor"):
        service.cherry_pick(REPOSITORY, TARGET)
    with pytest.raises(CherryPickUnavailableError, match="already_ancestor"):
        service.check_cherry_pick(REPOSITORY, TARGET)

    assert git.ancestry_calls == [(TARGET.hash, H, 120.0)] * 3
    assert not git.cherry_pick_calls


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("head", None, "no_head"),
        ("branch", None, "detached_head"),
        ("branch", "side", "head_changed"),
        ("head", "8" * 40, "head_changed"),
        ("writable", False, "not_writable"),
        ("status", (STAGED,), "dirty_worktree"),
        ("status", (UNSTAGED,), "dirty_worktree"),
        ("status", (ChangedFile(path="new.txt", is_untracked=True),), "dirty_worktree"),
        ("status", (ChangedFile(path="conflict.txt", is_conflicted=True),), "dirty_worktree"),
    ],
)
def test_cherry_pick_rechecks_destination_after_preview(field, value, reason):
    git = FakeCherryPickGit()
    service = build_service(git)
    service.check_cherry_pick(REPOSITORY, TARGET)
    setattr(git, field, value)

    with pytest.raises(CherryPickUnavailableError, match=reason):
        service.cherry_pick(REPOSITORY, TARGET)
    assert not git.cherry_pick_calls


@pytest.mark.parametrize("kind", list(GitOperationKind))
def test_cherry_pick_rechecks_operation_markers_after_preview(kind):
    git = FakeCherryPickGit()
    service = build_service(git)
    service.check_cherry_pick(REPOSITORY, TARGET)
    git.operation = GitOperationState(kind=kind)

    with pytest.raises(OperationWriteBlockedError):
        service.cherry_pick(REPOSITORY, TARGET)
    assert not git.cherry_pick_calls


@pytest.mark.parametrize("failed", ["no-marker", "commit-refused", "timeout"])
def test_cherry_pick_rereads_state_and_status_after_failure(failed):
    git = FakeCherryPickGit()
    git.failure = (
        GitCommandError(1, command=("git", "cherry-pick", TARGET.hash))
        if failed != "timeout"
        else GitTimeoutError(120.0, command=("git", "cherry-pick", TARGET.hash))
    )
    git.state_after_failure = (
        GitOperationState(kind=GitOperationKind.CHERRY_PICK) if failed != "no-marker" else None
    )
    if failed == "commit-refused":
        git.status_after_failure = (STAGED,)

    with pytest.raises(type(git.failure)) as error:
        build_service(git).cherry_pick(REPOSITORY, TARGET)

    assert error.value is git.failure
    assert git.cherry_pick_calls == [(TARGET.hash, 120.0)]
    assert git.operation_reads == git.status_requests == 1
    assert git.snapshot_requests == [(120.0, None)]
