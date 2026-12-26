"""RemoteService: сценарии Fetch/Pull/Push с подменой порта, без запуска Git."""

from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    NoCurrentBranchError,
    RemoteBranchCleanupError,
    TagNotFoundError,
    UnknownRemoteError,
    UpstreamNotConfiguredError,
)
from git_visualizer.application.services.remote_service import (
    RemoteService,
    RemoteOperationResult,
)
from git_visualizer.domain.models import Remote, Repository, Tag
from git_visualizer.infrastructure.git.git_errors import GitCommandError


class FakeGit:
    def __init__(
        self,
        *,
        remotes: tuple[Remote, ...] = (Remote(name="origin"),),
        branch: str | None = "main",
        upstream: str | None = "origin/main",
        fetch_error: BaseException | None = None,
        pull_error: BaseException | None = None,
        push_error: BaseException | None = None,
        initial_push_error: BaseException | None = None,
        delete_error: BaseException | None = None,
        push_tag_error: BaseException | None = None,
        delete_tag_error: BaseException | None = None,
        tags: tuple[Tag, ...] = (),
        tracking_ref_exists: bool = False,
        tracking_ref_check_error: BaseException | None = None,
        tracking_ref_delete_error: BaseException | None = None,
    ) -> None:
        self.remotes = remotes
        self.branch = branch
        self.upstream = upstream
        self.fetch_error = fetch_error
        self.pull_error = pull_error
        self.push_error = push_error
        self.initial_push_error = initial_push_error
        self.delete_error = delete_error
        self.push_tag_error = push_tag_error
        self.delete_tag_error = delete_tag_error
        self.tags = tags
        self.tracking_ref_exists = tracking_ref_exists
        self.tracking_ref_check_error = tracking_ref_check_error
        self.tracking_ref_delete_error = tracking_ref_delete_error
        self.fetch_calls: list[tuple[str, float]] = []
        self.fetch_tags_flags: list[bool] = []
        self.pull_calls: list[float] = []
        self.push_calls: list[float] = []
        self.initial_push_calls: list[tuple[str, str, float]] = []
        self.delete_calls: list[tuple[str, str, float]] = []
        self.push_tag_calls: list[tuple[str, str, float]] = []
        self.delete_tag_calls: list[tuple[str, str, float]] = []
        self.tracking_ref_checks: list[tuple[str, str]] = []
        self.tracking_ref_deletes: list[tuple[str, str]] = []

    def get_remotes(self) -> tuple[Remote, ...]:
        return self.remotes

    def get_current_branch(self) -> str | None:
        return self.branch

    def get_branch_upstream(self, branch_name: str) -> str | None:
        assert branch_name == self.branch
        return self.upstream

    def fetch(
        self, remote_name: str, *, timeout: float, tags: bool = False
    ) -> str:
        self.fetch_calls.append((remote_name, timeout))
        self.fetch_tags_flags.append(tags)
        if self.fetch_error is not None:
            raise self.fetch_error
        return f"From origin\n * [new branch] main -> origin/main\n"

    def get_tags(self) -> tuple[Tag, ...]:
        return self.tags

    def push_tag(
        self, remote_name: str, tag_name: str, *, timeout: float
    ) -> str:
        self.push_tag_calls.append((remote_name, tag_name, timeout))
        if self.push_tag_error is not None:
            raise self.push_tag_error
        return f"To {remote_name}\n * [new tag] {tag_name} -> {tag_name}\n"

    def delete_remote_tag(
        self, remote_name: str, tag_name: str, *, timeout: float
    ) -> str:
        self.delete_tag_calls.append((remote_name, tag_name, timeout))
        if self.delete_tag_error is not None:
            raise self.delete_tag_error
        return f"To {remote_name}\n - [deleted]         {tag_name}\n"

    def pull_ff_only(self, *, timeout: float) -> str:
        self.pull_calls.append(timeout)
        if self.pull_error is not None:
            raise self.pull_error
        return "Fast-forward\n file.txt | 1 +\n"

    def push(self, *, timeout: float) -> str:
        self.push_calls.append(timeout)
        if self.push_error is not None:
            raise self.push_error
        return "To origin\n   abc..def  main -> main\n"

    def push_set_upstream(
        self, remote_name: str, branch_name: str, *, timeout: float
    ) -> str:
        self.initial_push_calls.append((remote_name, branch_name, timeout))
        if self.initial_push_error is not None:
            raise self.initial_push_error
        return f"To {remote_name}\n * [new branch] {branch_name} -> {branch_name}\n"

    def push_delete_branch(
        self, remote_name: str, branch_name: str, *, timeout: float
    ) -> str:
        self.delete_calls.append((remote_name, branch_name, timeout))
        if self.delete_error is not None:
            raise self.delete_error
        return (
            f"To {remote_name}\n"
            f" - [deleted]         {branch_name}\n"
        )

    def has_remote_tracking_ref(
        self, remote_name: str, branch_name: str
    ) -> bool:
        self.tracking_ref_checks.append((remote_name, branch_name))
        if self.tracking_ref_check_error is not None:
            raise self.tracking_ref_check_error
        return self.tracking_ref_exists

    def delete_remote_tracking_ref(
        self, remote_name: str, branch_name: str
    ) -> None:
        self.tracking_ref_deletes.append((remote_name, branch_name))
        if self.tracking_ref_delete_error is not None:
            raise self.tracking_ref_delete_error


def make_repository(tmp_path: Path) -> Repository:
    return Repository(
        path=tmp_path, name="repo", current_branch="main", head_commit="a" * 40
    )


def service_for(
    fake: FakeGit, requested: list[Path] | None = None, *, timeout: float = 42.0
) -> RemoteService:
    def factory(path: Path) -> FakeGit:
        if requested is not None:
            requested.append(path)
        return fake

    return RemoteService(factory, timeout=timeout)


def test_fetch_uses_selected_remote_and_network_timeout(tmp_path: Path) -> None:
    fake = FakeGit()
    requested: list[Path] = []

    result = service_for(fake, requested, timeout=99.0).fetch(
        make_repository(tmp_path), "origin"
    )

    assert requested == [tmp_path]
    assert fake.fetch_calls == [("origin", 99.0)]
    assert result == RemoteOperationResult(
        operation="fetch",
        remote="origin",
        output="From origin\n * [new branch] main -> origin/main\n",
    )


def test_fetch_rejects_unknown_remote_before_running_git(tmp_path: Path) -> None:
    fake = FakeGit(remotes=(Remote(name="origin"),))

    with pytest.raises(UnknownRemoteError) as info:
        service_for(fake).fetch(make_repository(tmp_path), "fork")

    assert info.value.remote_name == "fork"
    assert fake.fetch_calls == []


def test_fetch_requires_remote_name(tmp_path: Path) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).fetch(make_repository(tmp_path), "  ")

    assert fake.fetch_calls == []


def test_pull_requires_current_branch(tmp_path: Path) -> None:
    fake = FakeGit(branch=None)

    with pytest.raises(NoCurrentBranchError):
        service_for(fake).pull(make_repository(tmp_path))

    assert fake.pull_calls == []


def test_pull_requires_upstream(tmp_path: Path) -> None:
    fake = FakeGit(upstream=None)

    with pytest.raises(UpstreamNotConfiguredError) as info:
        service_for(fake).pull(make_repository(tmp_path))

    assert info.value.branch_name == "main"
    assert fake.pull_calls == []


def test_pull_runs_ff_only_with_timeout(tmp_path: Path) -> None:
    fake = FakeGit()

    result = service_for(fake, timeout=77.0).pull(make_repository(tmp_path))

    assert fake.pull_calls == [77.0]
    assert result.operation == "pull"
    assert result.branch == "main"
    assert result.upstream == "origin/main"
    assert "Fast-forward" in result.output


def test_push_uses_upstream(tmp_path: Path) -> None:
    fake = FakeGit()

    result = service_for(fake, timeout=55.0).push(make_repository(tmp_path))

    assert fake.push_calls == [55.0]
    assert result.operation == "push"
    assert result.branch == "main"
    assert result.upstream == "origin/main"


def test_push_without_upstream_is_rejected(tmp_path: Path) -> None:
    fake = FakeGit(upstream=None)

    with pytest.raises(UpstreamNotConfiguredError):
        service_for(fake).push(make_repository(tmp_path))

    assert fake.push_calls == []


def test_push_initial_sets_upstream_for_explicit_remote(tmp_path: Path) -> None:
    fake = FakeGit(upstream=None, remotes=(Remote(name="fork"),))

    result = service_for(fake, timeout=66.0).push_initial(
        make_repository(tmp_path), "fork"
    )

    assert fake.initial_push_calls == [("fork", "main", 66.0)]
    assert result.operation == "push"
    assert result.remote == "fork"
    assert result.branch == "main"
    assert result.upstream == "fork/main"


def test_push_initial_rejects_unknown_remote(tmp_path: Path) -> None:
    fake = FakeGit(upstream=None, remotes=(Remote(name="origin"),))

    with pytest.raises(UnknownRemoteError):
        service_for(fake).push_initial(make_repository(tmp_path), "fork")

    assert fake.initial_push_calls == []


def test_push_initial_requires_current_branch(tmp_path: Path) -> None:
    fake = FakeGit(branch=None)

    with pytest.raises(NoCurrentBranchError):
        service_for(fake).push_initial(make_repository(tmp_path), "origin")

    assert fake.initial_push_calls == []


@pytest.mark.parametrize(
    ("method", "error"),
    [
        ("fetch", GitCommandError(128, command=("git", "fetch"))),
        ("pull", GitCommandError(1, command=("git", "pull"))),
        ("push", GitCommandError(1, command=("git", "push"))),
    ],
)
def test_git_errors_are_propagated_unchanged(
    tmp_path: Path, method: str, error: GitCommandError
) -> None:
    fake = FakeGit(
        fetch_error=error if method == "fetch" else None,
        pull_error=error if method == "pull" else None,
        push_error=error if method == "push" else None,
    )
    service = service_for(fake)

    with pytest.raises(GitCommandError) as info:
        if method == "fetch":
            service.fetch(make_repository(tmp_path), "origin")
        elif method == "pull":
            service.pull(make_repository(tmp_path))
        else:
            service.push(make_repository(tmp_path))

    assert info.value is error


def test_timeout_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        RemoteService(lambda path: FakeGit(), timeout=0)


# --- удаление ветки на remote (FR-BRANCH-14) ---


def test_delete_remote_branch_uses_push_delete_and_network_timeout(
    tmp_path: Path,
) -> None:
    fake = FakeGit()
    requested: list[Path] = []

    result = service_for(fake, requested, timeout=99.0).delete_remote_branch(
        make_repository(tmp_path), "origin", "feature/x"
    )

    assert requested == [tmp_path]
    assert fake.delete_calls == [("origin", "feature/x", 99.0)]
    assert result.operation == "delete-branch"
    assert result.remote == "origin"
    assert result.branch == "feature/x"
    assert "[deleted]" in result.output


def test_delete_remote_branch_does_not_touch_local_branch_or_upstream(
    tmp_path: Path,
) -> None:
    fake = FakeGit(tracking_ref_exists=False)

    service_for(fake).delete_remote_branch(
        make_repository(tmp_path), "origin", "feature"
    )

    # Одноимённая локальная ветка и upstream других веток не меняются:
    # сервис работает только с remote-tracking ref.
    assert fake.push_calls == []
    assert fake.pull_calls == []
    assert fake.tracking_ref_checks == [("origin", "feature")]
    assert fake.tracking_ref_deletes == []


def test_delete_remote_branch_cleans_up_only_remaining_tracking_ref(
    tmp_path: Path,
) -> None:
    fake = FakeGit(tracking_ref_exists=True)

    result = service_for(fake).delete_remote_branch(
        make_repository(tmp_path), "origin", "feature/x"
    )

    assert result.operation == "delete-branch"
    assert fake.tracking_ref_checks == [("origin", "feature/x")]
    assert fake.tracking_ref_deletes == [("origin", "feature/x")]


def test_delete_remote_branch_rejects_unknown_remote_before_push(
    tmp_path: Path,
) -> None:
    fake = FakeGit(remotes=(Remote(name="origin"),))

    with pytest.raises(UnknownRemoteError) as info:
        service_for(fake).delete_remote_branch(
            make_repository(tmp_path), "fork", "main"
        )

    assert info.value.remote_name == "fork"
    assert fake.delete_calls == []


def test_delete_remote_branch_requires_non_empty_branch(tmp_path: Path) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).delete_remote_branch(
            make_repository(tmp_path), "origin", "   "
        )

    assert fake.delete_calls == []


def test_delete_remote_branch_server_failure_keeps_local_refs(tmp_path: Path) -> None:
    error = GitCommandError(
        1,
        command=("git", "push", "--delete", "origin", "feature"),
        stderr=(
            "error: unable to delete 'feature': remote ref does not exist\n"
            "error: failed to push some refs to 'remote'\n"
        ),
    )
    fake = FakeGit(delete_error=error, tracking_ref_exists=True)

    with pytest.raises(GitCommandError) as info:
        service_for(fake).delete_remote_branch(
            make_repository(tmp_path), "origin", "feature"
        )

    assert info.value is error
    assert fake.tracking_ref_checks == []
    assert fake.tracking_ref_deletes == []


def test_delete_remote_branch_cleanup_error_reports_partial_success(
    tmp_path: Path,
) -> None:
    cleanup_error = GitCommandError(
        128, command=("git", "update-ref", "-d", "refs/remotes/origin/feature")
    )
    fake = FakeGit(
        tracking_ref_exists=True, tracking_ref_delete_error=cleanup_error
    )

    with pytest.raises(RemoteBranchCleanupError) as info:
        service_for(fake).delete_remote_branch(
            make_repository(tmp_path), "origin", "feature"
        )

    assert info.value.remote_name == "origin"
    assert info.value.branch_name == "feature"
    assert info.value.__cause__ is cleanup_error
    # Серверная операция была ровно одна; повторно push не выполняется.
    assert fake.delete_calls == [("origin", "feature", 42.0)]


def test_delete_remote_branch_ref_check_error_reports_partial_success(
    tmp_path: Path,
) -> None:
    check_error = GitCommandError(
        128, command=("git", "show-ref", "--verify", "--quiet", "x")
    )
    fake = FakeGit(tracking_ref_check_error=check_error)

    with pytest.raises(RemoteBranchCleanupError) as info:
        service_for(fake).delete_remote_branch(
            make_repository(tmp_path), "origin", "feature"
        )

    assert info.value.__cause__ is check_error
    assert fake.delete_calls == [("origin", "feature", 42.0)]


# --- теги ---


def test_fetch_tags_is_explicit_and_keeps_same_timeout(tmp_path: Path) -> None:
    fake = FakeGit()

    result = service_for(fake, timeout=99.0).fetch(
        make_repository(tmp_path), "origin", tags=True
    )

    assert fake.fetch_calls == [("origin", 99.0)]
    assert fake.fetch_tags_flags == [True]
    assert result.operation == "fetch-tags"
    assert result.remote == "origin"


def test_default_fetch_never_passes_tags(tmp_path: Path) -> None:
    fake = FakeGit()

    result = service_for(fake).fetch(make_repository(tmp_path), "origin")

    assert fake.fetch_tags_flags == [False]
    assert result.operation == "fetch"


def test_push_tag_sends_only_selected_tag_with_network_timeout(
    tmp_path: Path,
) -> None:
    tag = Tag(
        name="v1",
        object_hash="a" * 40,
        target_commit_hash="a" * 40,
        is_annotated=False,
    )
    fake = FakeGit(tags=(tag,))

    result = service_for(fake, timeout=77.0).push_tag(
        make_repository(tmp_path), "origin", " v1 "
    )

    assert fake.push_tag_calls == [("origin", "v1", 77.0)]
    assert result.operation == "push-tag"
    assert result.remote == "origin"
    assert result.tag == "v1"


def test_push_tag_requires_local_tag(tmp_path: Path) -> None:
    fake = FakeGit(tags=())

    with pytest.raises(TagNotFoundError):
        service_for(fake).push_tag(make_repository(tmp_path), "origin", "v1")

    assert fake.push_tag_calls == []


def test_delete_remote_tag_keeps_local_tag_and_uses_network_timeout(
    tmp_path: Path,
) -> None:
    tag = Tag(
        name="v1",
        object_hash="a" * 40,
        target_commit_hash="a" * 40,
        is_annotated=False,
    )
    fake = FakeGit(tags=(tag,))

    result = service_for(fake, timeout=88.0).delete_remote_tag(
        make_repository(tmp_path), "origin", "v1"
    )

    assert fake.delete_tag_calls == [("origin", "v1", 88.0)]
    assert fake.tags == (tag,)  # локальный список не изменяется сервисом
    assert result.operation == "delete-tag"
    assert result.tag == "v1"


def test_remote_tag_operations_require_configured_remote(tmp_path: Path) -> None:
    fake = FakeGit(remotes=())
    repository = make_repository(tmp_path)

    with pytest.raises(UnknownRemoteError):
        service_for(fake).push_tag(repository, "origin", "v1")
    with pytest.raises(UnknownRemoteError):
        service_for(fake).delete_remote_tag(repository, "origin", "v1")

    assert fake.push_tag_calls == []
    assert fake.delete_tag_calls == []


def test_delete_remote_tag_propagates_server_error_unchanged(tmp_path: Path) -> None:
    error = GitCommandError(
        1,
        command=("git", "push", "origin", ":refs/tags/v1"),
        stderr=(
            "error: unable to delete 'refs/tags/v1': remote ref does not exist\n"
            "error: failed to push some refs to 'origin'\n"
        ),
    )
    fake = FakeGit(delete_tag_error=error)

    with pytest.raises(GitCommandError) as info:
        service_for(fake).delete_remote_tag(
            make_repository(tmp_path), "origin", "v1"
        )

    assert info.value is error
    assert fake.delete_tag_calls == [("origin", "v1", 42.0)]

@pytest.mark.parametrize("operation", ["push", "pull", "push_initial"])
def test_deferred_gate_sees_the_exact_preflight_branch_and_can_refuse(tmp_path, operation):
    fake = FakeGit(branch="other")
    service = service_for(fake)
    seen = []

    def refuse(branch):
        seen.append(branch)
        raise ValueError("confirmed branch changed")

    args = (make_repository(tmp_path), "origin") if operation == "push_initial" else (make_repository(tmp_path),)
    with pytest.raises(ValueError, match="confirmed branch changed"):
        getattr(service, operation)(*args, before_transport=refuse)
    assert seen == ["other"]
    assert not (fake.pull_calls or fake.push_calls or fake.initial_push_calls)
