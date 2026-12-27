"""BranchService и сопоставление refs с коммитами — с подменой порта, без запуска Git."""

from pathlib import Path
from unittest.mock import call, create_autospec

import pytest

from git_visualizer.application.errors import (
    BranchAlreadyExistsError,
    BranchInUseError,
    BranchNotFoundError,
    MergeUnavailableError,
    OperationWriteBlockedError,
    RemoteTrackingBranchNotFoundError,
    UpstreamBranchNotFoundError,
    UpstreamNotConfiguredError,
)
from git_visualizer.application.ports import GitRepositoryPort
from git_visualizer.application.services.branch_service import BranchService, build_ref_labels
from git_visualizer.domain.enums import FileChangeType, RefKind
from git_visualizer.domain.models import (
    Branch,
    BranchTrackingStatus,
    ChangedFile,
    GitOperationKind,
    GitOperationState,
    RefLabel,
    Repository,
    Tag,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitTimeoutError

H1, H2, H3 = "1" * 40, "2" * 40, "3" * 40


def local(name: str, commit: str | None, *, current: bool = False, upstream: str | None = None):
    return Branch(
        name=name, is_remote=False, is_current=current, commit_hash=commit, upstream=upstream
    )


def remote(name: str, commit: str):
    return Branch(name=name, is_remote=True, is_current=False, commit_hash=commit)


def lightweight(name: str, commit: str) -> Tag:
    return Tag(
        name=name,
        object_hash=commit,
        target_commit_hash=commit,
        is_annotated=False,
    )


def tag_without_target(name: str, commit: str) -> Tag:
    return Tag(
        name=name,
        object_hash=commit,
        target_commit_hash=None,
        is_annotated=False,
    )


def annotated(name: str, commit: str) -> Tag:
    return Tag(
        name=name,
        object_hash="a" * 40,
        target_commit_hash=commit,
        is_annotated=True,
    )


def make_repository(
    tmp_path: Path, *, branch: str | None = "main", head: str | None = H1
) -> Repository:
    return Repository(path=tmp_path, name="repo", current_branch=branch, head_commit=head)


class FakeGit:
    def __init__(
        self,
        branches: tuple[Branch, ...] = (),
        error: Exception | None = None,
        *,
        validation_error: Exception | None = None,
        create_error: Exception | None = None,
        switch_error: Exception | None = None,
        rename_error: Exception | None = None,
        delete_error: Exception | None = None,
        ahead_behind: dict[tuple[str, str], tuple[int, int]] | None = None,
        ahead_behind_error: Exception | None = None,
        set_upstream_error: Exception | None = None,
        unset_upstream_error: Exception | None = None,
        create_tracking_error: Exception | None = None,
    ) -> None:
        self.branches = branches
        self.error = error
        self.validation_error = validation_error
        self.create_error = create_error
        self.switch_error = switch_error
        self.rename_error = rename_error
        self.delete_error = delete_error
        self.ahead_behind = ahead_behind or {}
        self.ahead_behind_error = ahead_behind_error
        self.set_upstream_error = set_upstream_error
        self.unset_upstream_error = unset_upstream_error
        self.create_tracking_error = create_tracking_error
        self.validated: list[str] = []
        self.created: list[tuple[str, str | None]] = []
        self.switched: list[str] = []
        self.renamed: list[tuple[str, str]] = []
        self.deleted: list[str] = []
        self.ahead_behind_calls: list[tuple[str, str]] = []
        self.upstreams_set: list[tuple[str, str]] = []
        self.upstreams_unset: list[str] = []
        self.tracking_created: list[tuple[str, str]] = []

    def get_branches(self) -> tuple[Branch, ...]:
        if self.error is not None:
            raise self.error
        return self.branches

    def validate_branch_name(self, name: str) -> None:
        self.validated.append(name)
        if self.validation_error is not None:
            raise self.validation_error

    def create_branch(self, name: str, *, start_point: str | None = None) -> None:
        self.created.append((name, start_point))
        if self.create_error is not None:
            raise self.create_error

    def switch_branch(self, name: str) -> None:
        self.switched.append(name)
        if self.switch_error is not None:
            raise self.switch_error

    def rename_branch(self, old_name: str, new_name: str) -> None:
        self.renamed.append((old_name, new_name))
        if self.rename_error is not None:
            raise self.rename_error

    def delete_branch(self, branch_name: str) -> None:
        self.deleted.append(branch_name)
        if self.delete_error is not None:
            raise self.delete_error

    def create_tracking_branch(
        self, local_name: str, remote_branch_ref: str
    ) -> None:
        self.tracking_created.append((local_name, remote_branch_ref))
        if self.create_tracking_error is not None:
            raise self.create_tracking_error

    def get_ahead_behind(
        self, *, upstream_ref: str, local_branch_ref: str
    ) -> tuple[int, int]:
        self.ahead_behind_calls.append((upstream_ref, local_branch_ref))
        if self.ahead_behind_error is not None:
            raise self.ahead_behind_error
        return self.ahead_behind.get((upstream_ref, local_branch_ref), (0, 0))

    def set_upstream(self, branch_name: str, upstream_ref: str) -> None:
        self.upstreams_set.append((branch_name, upstream_ref))
        if self.set_upstream_error is not None:
            raise self.set_upstream_error

    def unset_upstream(self, branch_name: str) -> None:
        self.upstreams_unset.append(branch_name)
        if self.unset_upstream_error is not None:
            raise self.unset_upstream_error


def service_for(fake: FakeGit, requested: list[Path] | None = None) -> BranchService:
    def factory(path: Path) -> FakeGit:
        if requested is not None:
            requested.append(path)
        return fake

    return BranchService(factory)


# --- Branch / RefLabel ---


def test_branch_ref_name_uses_full_ref_format() -> None:
    assert local("main", H1).ref_name == "refs/heads/main"
    assert local("feature/x", H1).ref_name == "refs/heads/feature/x"
    assert remote("origin/main", H1).ref_name == "refs/remotes/origin/main"


def test_ref_label_defaults_and_immutability() -> None:
    label = RefLabel(name="main", full_name="refs/heads/main", kind=RefKind.LOCAL_BRANCH)

    assert label.is_current is False
    with pytest.raises(AttributeError):
        label.name = "other"  # type: ignore[misc]
    with pytest.raises(TypeError):
        RefLabel("main", "refs/heads/main", RefKind.LOCAL_BRANCH)  # type: ignore[misc]


# --- BranchService.get_branches ---


def test_returns_branches_from_git_in_given_order(tmp_path: Path) -> None:
    branches = (local("main", H1, current=True), local("dev", H2), remote("origin/main", H1))

    assert service_for(FakeGit(branches)).get_branches(make_repository(tmp_path)) == branches


def test_uses_repository_root_path(tmp_path: Path) -> None:
    requested: list[Path] = []

    service_for(FakeGit(), requested).get_branches(make_repository(tmp_path))

    assert requested == [tmp_path]


def test_repository_without_branches(tmp_path: Path) -> None:
    assert service_for(FakeGit()).get_branches(make_repository(tmp_path)) == ()


def test_unborn_current_branch_is_added_first(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch="main", head=None)

    (unborn,) = service_for(FakeGit()).get_branches(repository)

    assert unborn == local("main", None, current=True)


def test_unborn_branch_is_added_alongside_existing_branches(tmp_path: Path) -> None:
    # git checkout --orphan fresh: HEAD не указывает на коммит, другие ветки остаются.
    repository = make_repository(tmp_path, branch="fresh", head=None)
    existing = (local("main", H1), remote("origin/main", H1))

    branches = service_for(FakeGit(existing)).get_branches(repository)

    assert branches == (local("fresh", None, current=True), *existing)
    assert [b.is_current for b in branches] == [True, False, False]


def test_detached_head_adds_nothing(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch=None, head=H1)
    existing = (local("main", H1),)

    branches = service_for(FakeGit(existing)).get_branches(repository)

    assert branches == existing
    assert not any(b.is_current for b in branches)


def test_normal_repository_adds_nothing(tmp_path: Path) -> None:
    existing = (local("main", H1, current=True),)

    assert service_for(FakeGit(existing)).get_branches(make_repository(tmp_path)) == existing


def test_no_phantom_branch_when_repository_has_commits(tmp_path: Path) -> None:
    # Ветку из снимка Repository добавляют только в репозитории без коммитов (unborn).
    # Если снимок устарел, а коммиты есть, список веток — только то, что отдал Git.
    repository = make_repository(tmp_path, branch="deleted-meanwhile", head=H1)
    existing = (local("main", H1),)

    assert service_for(FakeGit(existing)).get_branches(repository) == existing


def test_git_errors_are_propagated_unchanged(tmp_path: Path) -> None:
    error = GitCommandError(128, command=("git", "for-each-ref"), stderr="fatal: boom\n")

    with pytest.raises(GitCommandError) as info:
        service_for(FakeGit(error=error)).get_branches(make_repository(tmp_path))

    assert info.value is error


def test_get_ref_labels_combines_branches_and_repository_state(tmp_path: Path) -> None:
    branches = (local("main", H1, current=True), remote("origin/main", H1))

    labels = service_for(FakeGit(branches)).get_ref_labels(make_repository(tmp_path))

    assert [label.full_name for label in labels[H1]] == ["refs/heads/main", "refs/remotes/origin/main"]


# --- build_ref_labels ---


def names(labels: tuple[RefLabel, ...]) -> list[str]:
    return [label.full_name for label in labels]


def test_no_branches_no_labels(tmp_path: Path) -> None:
    assert build_ref_labels(make_repository(tmp_path), ()) == {}


def test_each_branch_labels_its_commit(tmp_path: Path) -> None:
    branches = (local("main", H1, current=True), local("dev", H2), remote("origin/dev", H3))

    labels = build_ref_labels(make_repository(tmp_path), branches)

    assert set(labels) == {H1, H2, H3}
    assert labels[H1] == (
        RefLabel(name="main", full_name="refs/heads/main", kind=RefKind.LOCAL_BRANCH, is_current=True),
    )
    assert labels[H3] == (
        RefLabel(name="origin/dev", full_name="refs/remotes/origin/dev", kind=RefKind.REMOTE_BRANCH),
    )


def test_several_refs_on_one_commit_are_all_kept(tmp_path: Path) -> None:
    branches = (
        local("zeta", H1),
        local("main", H1, current=True),
        local("alpha", H1),
        remote("origin/main", H1),
        remote("backup/main", H1),
        local("elsewhere", H2),
    )

    labels = build_ref_labels(make_repository(tmp_path), branches)

    assert len(labels[H1]) == 5
    # порядок: текущая ветка, остальные локальные по имени, затем remote-tracking по имени
    assert names(labels[H1]) == [
        "refs/heads/main",
        "refs/heads/alpha",
        "refs/heads/zeta",
        "refs/remotes/backup/main",
        "refs/remotes/origin/main",
    ]
    assert [label.is_current for label in labels[H1]] == [True, False, False, False, False]
    assert names(labels[H2]) == ["refs/heads/elsewhere"]


def test_label_count_is_conserved(tmp_path: Path) -> None:
    branches = tuple(local(f"b{i}", (H1, H2, H3)[i % 3]) for i in range(30)) + (
        remote("origin/b0", H1),
        remote("origin/b1", H2),
    )

    labels = build_ref_labels(make_repository(tmp_path), branches)

    assert sum(len(v) for v in labels.values()) == len(branches)
    assert {name for v in labels.values() for name in names(v)} == {b.ref_name for b in branches}


def test_result_does_not_depend_on_input_order(tmp_path: Path) -> None:
    branches = (local("b", H1), local("a", H1, current=True), remote("origin/a", H1), local("c", H2))
    repository = make_repository(tmp_path)

    assert build_ref_labels(repository, branches) == build_ref_labels(
        repository, tuple(reversed(branches))
    )


def test_detached_head_gets_its_own_label_first(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch=None, head=H1)
    branches = (local("main", H1), remote("origin/main", H2))

    labels = build_ref_labels(repository, branches)

    head_label = labels[H1][0]
    assert head_label == RefLabel(
        name="HEAD", full_name="HEAD", kind=RefKind.DETACHED_HEAD, is_current=True
    )
    assert names(labels[H1]) == ["HEAD", "refs/heads/main"]
    assert not any(label.is_current for label in labels[H1][1:])
    assert names(labels[H2]) == ["refs/remotes/origin/main"]


def test_detached_head_on_commit_without_branches(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch=None, head=H3)

    labels = build_ref_labels(repository, (local("main", H1),))

    assert names(labels[H3]) == ["HEAD"]
    assert names(labels[H1]) == ["refs/heads/main"]


def test_attached_head_has_no_separate_head_label(tmp_path: Path) -> None:
    labels = build_ref_labels(make_repository(tmp_path), (local("main", H1, current=True),))

    assert names(labels[H1]) == ["refs/heads/main"]
    assert labels[H1][0].is_current


def test_unborn_branch_has_no_label_but_other_branches_do(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch="fresh", head=None)
    branches = (local("fresh", None, current=True), local("main", H1))

    labels = build_ref_labels(repository, branches)

    assert labels == {
        H1: (RefLabel(name="main", full_name="refs/heads/main", kind=RefKind.LOCAL_BRANCH),)
    }


def test_repository_without_commits_has_no_labels(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch="main", head=None)

    assert build_ref_labels(repository, (local("main", None, current=True),)) == {}


def test_local_and_remote_branches_with_similar_names_stay_distinct(tmp_path: Path) -> None:
    # Локальная ветка «origin/main» (редкий, но допустимый случай) не сливается с remote-tracking.
    branches = (local("origin/main", H1), remote("origin/main", H1))

    labels = build_ref_labels(make_repository(tmp_path), branches)

    assert names(labels[H1]) == ["refs/heads/origin/main", "refs/remotes/origin/main"]
    assert [label.kind for label in labels[H1]] == [RefKind.LOCAL_BRANCH, RefKind.REMOTE_BRANCH]


def test_tags_are_added_after_branches_in_name_order(tmp_path: Path) -> None:
    branches = (
        local("main", H1, current=True),
        remote("origin/main", H1),
    )
    tags = (
        lightweight("v2", H1),
        annotated("v1", H1),
    )

    labels = build_ref_labels(make_repository(tmp_path), branches, tags)

    assert names(labels[H1]) == [
        "refs/heads/main",
        "refs/remotes/origin/main",
        "refs/tags/v1",
        "refs/tags/v2",
    ]
    assert [label.kind for label in labels[H1]] == [
        RefKind.LOCAL_BRANCH,
        RefKind.REMOTE_BRANCH,
        RefKind.TAG,
        RefKind.TAG,
    ]
    assert all(not label.is_current for label in labels[H1][2:])


def test_several_tags_on_one_commit_are_all_kept(tmp_path: Path) -> None:
    tags = (
        lightweight("release", H1),
        lightweight("stable", H1),
        lightweight("old", H2),
    )

    labels = build_ref_labels(make_repository(tmp_path), (), tags)

    assert names(labels[H1]) == ["refs/tags/release", "refs/tags/stable"]
    assert names(labels[H2]) == ["refs/tags/old"]


def test_tag_without_target_commit_has_no_label(tmp_path: Path) -> None:
    tags = (tag_without_target("tree-tag", H1),)

    assert build_ref_labels(make_repository(tmp_path), (), tags) == {}


def test_detached_head_then_branches_then_tags(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch=None, head=H1)
    branches = (local("main", H1), remote("origin/main", H1))
    tags = (lightweight("v1", H1),)

    labels = build_ref_labels(repository, branches, tags)

    assert names(labels[H1]) == [
        "HEAD",
        "refs/heads/main",
        "refs/remotes/origin/main",
        "refs/tags/v1",
    ]
    assert [label.kind for label in labels[H1]] == [
        RefKind.DETACHED_HEAD,
        RefKind.LOCAL_BRANCH,
        RefKind.REMOTE_BRANCH,
        RefKind.TAG,
    ]


def test_get_ref_labels_passes_tags_to_graph(tmp_path: Path) -> None:
    service = service_for(FakeGit((local("main", H1, current=True),)))

    labels = service.get_ref_labels(
        make_repository(tmp_path), (lightweight("v1", H1),)
    )

    assert names(labels[H1]) == ["refs/heads/main", "refs/tags/v1"]


# --- validate_branch_name ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("feature/x", "feature/x"),
        ("  feature/x\t", "feature/x"),
        ("ветка/ё", "ветка/ё"),
        ("release-1.0", "release-1.0"),
    ],
)
def test_validate_branch_name_returns_trimmed_name(raw: str, expected: str) -> None:
    assert BranchService.validate_branch_name(raw) == expected


@pytest.mark.parametrize(
    "name",
    ["", "   ", "\t\r\n", "-bad", "@{-1}", "feature@{1}"],
)
def test_validate_branch_name_rejects_obviously_invalid_names(name: str) -> None:
    with pytest.raises(ValueError):
        BranchService.validate_branch_name(name)


# --- create_branch / switch_branch ---


def test_create_branch_validates_with_git_and_uses_current_head(tmp_path: Path) -> None:
    fake = FakeGit()
    requested: list[Path] = []

    service_for(fake, requested).create_branch(make_repository(tmp_path), " feature/new ")

    assert requested == [tmp_path]
    assert fake.validated == ["feature/new"]
    assert fake.created == [("feature/new", None)]
    assert fake.switched == []


def test_create_branch_from_selected_commit_forwards_start_point(tmp_path: Path) -> None:
    fake = FakeGit()

    service_for(fake).create_branch(
        make_repository(tmp_path), "from-old", start_point=H2
    )

    assert fake.validated == ["from-old"]
    assert fake.created == [("from-old", H2)]


@pytest.mark.parametrize("name", ["", "   ", "-bad", "@{-1}"])
def test_create_branch_does_not_touch_git_for_invalid_name(
    tmp_path: Path, name: str
) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).create_branch(make_repository(tmp_path), name)

    assert fake.validated == []
    assert fake.created == []


def test_create_branch_stops_when_git_rejects_name(tmp_path: Path) -> None:
    error = GitCommandError(
        128,
        command=("git", "check-ref-format", "--branch", "bad name"),
        stderr="fatal: 'bad name' is not a valid branch name\n",
    )
    fake = FakeGit(validation_error=error)

    with pytest.raises(GitCommandError) as info:
        service_for(fake).create_branch(make_repository(tmp_path), "bad name")

    assert info.value is error
    assert fake.created == []


def test_switch_branch_uses_port(tmp_path: Path) -> None:
    fake = FakeGit()

    service_for(fake).switch_branch(make_repository(tmp_path), "dev")

    assert fake.switched == ["dev"]
    assert fake.validated == []  # существующую ветку не нужно проверять check-ref-format


def test_switch_branch_does_not_touch_git_for_invalid_name(tmp_path: Path) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).switch_branch(make_repository(tmp_path), "  ")

    assert fake.switched == []


def test_create_and_switch_errors_are_propagated_unchanged(tmp_path: Path) -> None:
    create_error = GitCommandError(128, stderr="fatal: a branch named 'x' already exists\n")
    switch_error = GitCommandError(1, stderr="error: Your local changes would be overwritten\n")
    fake = FakeGit(create_error=create_error, switch_error=switch_error)
    service = service_for(fake)

    with pytest.raises(GitCommandError) as created:
        service.create_branch(make_repository(tmp_path), "x")
    with pytest.raises(GitCommandError) as switched:
        service.switch_branch(make_repository(tmp_path), "dev")

    assert created.value is create_error
    assert switched.value is switch_error


# --- rename_branch / delete_branch (FR-BRANCH-12–13) ---


def test_rename_branch_validates_new_name_and_uses_port(tmp_path: Path) -> None:
    fake = FakeGit(
        (
            local("main", H1, current=True),
            local("old", H2, upstream="origin/old"),
        )
    )

    service_for(fake).rename_branch(
        make_repository(tmp_path), " old ", " feature/renamed "
    )

    assert fake.validated == ["feature/renamed"]
    assert fake.renamed == [("old", "feature/renamed")]
    # Переименование не переключает HEAD и не создаёт/удаляет другие ветки.
    assert fake.switched == []
    assert fake.created == []
    assert fake.deleted == []


def test_rename_branch_works_for_current_and_non_current_branch(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        (local("main", H1, current=True), local("dev", H2))
    )
    service = service_for(fake)

    service.rename_branch(make_repository(tmp_path), "main", "main-renamed")
    service.rename_branch(make_repository(tmp_path), "dev", "dev-renamed")

    assert fake.renamed == [
        ("main", "main-renamed"),
        ("dev", "dev-renamed"),
    ]


def test_rename_branch_rejects_missing_branch_before_git(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1),))

    with pytest.raises(BranchNotFoundError) as info:
        service_for(fake).rename_branch(
            make_repository(tmp_path), "gone", "new"
        )

    assert info.value.branch_name == "gone"
    assert fake.renamed == []
    assert fake.validated == []


def test_rename_branch_rejects_occupied_name_before_git(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1), local("taken", H2)))

    with pytest.raises(BranchAlreadyExistsError) as info:
        service_for(fake).rename_branch(
            make_repository(tmp_path), "main", "taken"
        )

    assert info.value.branch_name == "taken"
    assert fake.renamed == []
    # Имя уже известно как занятое: Git не запускается.
    assert fake.validated == []


@pytest.mark.parametrize("new_name", ["", "   ", "-bad", "@{-1}"])
def test_rename_branch_rejects_invalid_name_before_git(
    tmp_path: Path, new_name: str
) -> None:
    fake = FakeGit((local("main", H1),))

    with pytest.raises(ValueError):
        service_for(fake).rename_branch(
            make_repository(tmp_path), "main", new_name
        )

    assert fake.renamed == []


def test_rename_branch_rejects_same_name(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1),))

    with pytest.raises(ValueError):
        service_for(fake).rename_branch(
            make_repository(tmp_path), "main", "main"
        )

    assert fake.renamed == []


def test_rename_branch_stops_when_git_rejects_name(tmp_path: Path) -> None:
    error = GitCommandError(
        128, stderr="fatal: 'bad name' is not a valid branch name\n"
    )
    fake = FakeGit((local("main", H1),), validation_error=error)

    with pytest.raises(GitCommandError) as info:
        service_for(fake).rename_branch(
            make_repository(tmp_path), "main", "bad name"
        )

    assert info.value is error
    assert fake.renamed == []


def test_rename_branch_git_error_is_propagated_unchanged(tmp_path: Path) -> None:
    error = GitCommandError(
        128, stderr="fatal: a branch named 'taken' already exists\n"
    )
    # Ветки с новым именем ещё нет в снимке: имя заняли снаружи между проверкой
    # и командой. Ошибка Git должна проброситься без изменений.
    fake = FakeGit((local("main", H1),), rename_error=error)

    with pytest.raises(GitCommandError) as info:
        service_for(fake).rename_branch(
            make_repository(tmp_path), "main", "taken"
        )

    assert info.value is error


def test_delete_branch_uses_safe_delete_for_non_current_branch(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        (local("main", H1, current=True), local("feature", H2))
    )

    service_for(fake).delete_branch(make_repository(tmp_path), " feature ")

    assert fake.deleted == ["feature"]
    # Принудительное удаление и fallback не вызываются.
    assert fake.renamed == []
    assert fake.switched == []


def test_delete_branch_blocks_current_branch_without_git(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1, current=True),))

    with pytest.raises(BranchInUseError) as info:
        service_for(fake).delete_branch(make_repository(tmp_path), "main")

    assert info.value.branch_name == "main"
    assert fake.deleted == []


def test_delete_branch_rejects_missing_branch_without_git(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1, current=True),))

    with pytest.raises(BranchNotFoundError) as info:
        service_for(fake).delete_branch(make_repository(tmp_path), "gone")

    assert info.value.branch_name == "gone"
    assert fake.deleted == []


def test_delete_branch_git_refusal_is_propagated_unchanged(tmp_path: Path) -> None:
    error = GitCommandError(
        1, stderr="error: the branch 'feature' is not fully merged\n"
    )
    fake = FakeGit(
        (local("main", H1, current=True), local("feature", H2)),
        delete_error=error,
    )

    with pytest.raises(GitCommandError) as info:
        service_for(fake).delete_branch(make_repository(tmp_path), "feature")

    assert info.value is error
    assert fake.deleted == ["feature"]


# --- create_tracking_branch (FR-BRANCH-08) ---


def test_create_tracking_branch_uses_full_remote_ref_and_validates_name(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        (
            local("main", H1, current=True),
            remote("origin/feature/x", H2),
        )
    )

    service_for(fake).create_tracking_branch(
        make_repository(tmp_path), "origin/feature/x", " local/feature "
    )

    # Короткое имя origin/feature/x неоднозначно рядом с локальной веткой того
    # же имени, поэтому Infrastructure получает полный ref.
    assert fake.validated == ["local/feature"]
    assert fake.tracking_created == [
        ("local/feature", "refs/remotes/origin/feature/x")
    ]
    # Отдельные create/switch не вызываются: одна команда создаёт и переключает.
    assert fake.created == []
    assert fake.switched == []


def test_create_tracking_branch_does_not_depend_on_head(tmp_path: Path) -> None:
    # Detached HEAD не запрет: ветка создаётся от remote-tracking ref.
    repository = make_repository(tmp_path, branch=None, head=H1)
    fake = FakeGit((local("main", H1), remote("origin/main", H2)))

    service_for(fake).create_tracking_branch(
        repository, "origin/main", "tracked-main"
    )

    assert fake.tracking_created == [
        ("tracked-main", "refs/remotes/origin/main")
    ]


def test_create_tracking_branch_supports_several_remotes(tmp_path: Path) -> None:
    fake = FakeGit(
        (
            local("main", H1),
            remote("origin/feature", H1),
            remote("backup/feature", H2),
        )
    )

    service_for(fake).create_tracking_branch(
        make_repository(tmp_path), "backup/feature", "feature"
    )

    assert fake.tracking_created == [
        ("feature", "refs/remotes/backup/feature")
    ]


def test_create_tracking_branch_supports_remote_name_with_slash(
    tmp_path: Path,
) -> None:
    # Git разрешает имя remote с «/»: remote-tracking ветка называется a/b/main.
    fake = FakeGit(
        (local("main", H1), remote("a/b/main", H2))
    )

    service_for(fake).create_tracking_branch(
        make_repository(tmp_path), "a/b/main", "from-ab"
    )

    assert fake.tracking_created == [
        ("from-ab", "refs/remotes/a/b/main")
    ]


def test_create_tracking_branch_rejects_missing_remote_ref_without_git(
    tmp_path: Path,
) -> None:
    fake = FakeGit((local("main", H1), remote("origin/main", H1)))

    with pytest.raises(RemoteTrackingBranchNotFoundError) as info:
        service_for(fake).create_tracking_branch(
            make_repository(tmp_path), "origin/missing", "feature"
        )

    assert info.value.remote_branch == "origin/missing"
    assert fake.tracking_created == []
    assert fake.validated == []


def test_create_tracking_branch_rejects_existing_local_branch_without_git(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        (
            local("main", H1),
            local("feature", H2),
            remote("origin/feature", H3),
        )
    )

    with pytest.raises(BranchAlreadyExistsError) as info:
        service_for(fake).create_tracking_branch(
            make_repository(tmp_path), "origin/feature", "feature"
        )

    assert info.value.branch_name == "feature"
    assert fake.tracking_created == []
    # Существующее имя уже валидно: Git не запускается вообще.
    assert fake.validated == []


@pytest.mark.parametrize("local_name", ["", "   ", "-bad", "@{-1}"])
def test_create_tracking_branch_rejects_invalid_name_before_git(
    tmp_path: Path, local_name: str
) -> None:
    fake = FakeGit((local("main", H1), remote("origin/main", H1)))

    with pytest.raises(ValueError):
        service_for(fake).create_tracking_branch(
            make_repository(tmp_path), "origin/main", local_name
        )

    assert fake.tracking_created == []


def test_create_tracking_branch_requires_non_empty_remote_name(
    tmp_path: Path,
) -> None:
    fake = FakeGit((local("main", H1), remote("origin/main", H1)))

    with pytest.raises(ValueError):
        service_for(fake).create_tracking_branch(
            make_repository(tmp_path), "   ", "local"
        )

    assert fake.tracking_created == []


def test_create_tracking_branch_stops_when_git_rejects_name(
    tmp_path: Path,
) -> None:
    error = GitCommandError(
        128,
        stderr="fatal: 'bad name' is not a valid branch name\n",
    )
    fake = FakeGit(
        (local("main", H1), remote("origin/main", H1)),
        validation_error=error,
    )

    with pytest.raises(GitCommandError) as info:
        service_for(fake).create_tracking_branch(
            make_repository(tmp_path), "origin/main", "bad name"
        )

    assert info.value is error
    assert fake.tracking_created == []


def test_create_tracking_branch_git_error_is_propagated_unchanged(
    tmp_path: Path,
) -> None:
    error = GitCommandError(
        1,
        stderr="error: Your local changes would be overwritten by checkout\n",
    )
    fake = FakeGit(
        (local("main", H1), remote("origin/feature", H2)),
        create_tracking_error=error,
    )

    with pytest.raises(GitCommandError) as info:
        service_for(fake).create_tracking_branch(
            make_repository(tmp_path), "origin/feature", "feature"
        )

    assert info.value is error
    assert fake.tracking_created == [
        ("feature", "refs/remotes/origin/feature")
    ]


# --- set_upstream / unset_upstream (FR-BRANCH-09/10) ---


def test_set_upstream_uses_full_remote_ref_for_selected_branch(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        (local("main", H1, current=True), local("dev", H2), remote("origin/main", H1))
    )

    service_for(fake).set_upstream(make_repository(tmp_path), "dev", "origin/main")

    # Короткое имя origin/main неоднозначно рядом с локальной веткой того же
    # имени, поэтому Infrastructure получает полный ref.
    assert fake.upstreams_set == [("dev", "refs/remotes/origin/main")]


def test_set_upstream_works_for_current_and_non_current_branch(
    tmp_path: Path,
) -> None:
    fake = FakeGit(
        (
            local("main", H1, current=True),
            local("dev", H2),
            remote("origin/main", H1),
        )
    )
    service = service_for(fake)

    service.set_upstream(make_repository(tmp_path), "main", "origin/main")
    service.set_upstream(make_repository(tmp_path), "dev", "origin/main")

    assert fake.upstreams_set == [
        ("main", "refs/remotes/origin/main"),
        ("dev", "refs/remotes/origin/main"),
    ]


def test_set_upstream_does_not_depend_on_head(tmp_path: Path) -> None:
    # Detached HEAD: repository.current_branch is None, но выбранная ветка известна.
    repository = make_repository(tmp_path, branch=None, head=H1)
    fake = FakeGit((local("main", H1), local("dev", H2), remote("origin/main", H1)))

    service_for(fake).set_upstream(repository, "dev", "origin/main")

    assert fake.upstreams_set == [("dev", "refs/remotes/origin/main")]


def test_set_upstream_supports_several_remotes(tmp_path: Path) -> None:
    fake = FakeGit(
        (
            local("main", H1),
            remote("origin/main", H1),
            remote("backup/main", H2),
        )
    )

    service_for(fake).set_upstream(make_repository(tmp_path), "main", "backup/main")

    assert fake.upstreams_set == [("main", "refs/remotes/backup/main")]


def test_set_upstream_rejects_missing_local_branch_without_git(
    tmp_path: Path,
) -> None:
    fake = FakeGit((local("main", H1), remote("origin/main", H1)))

    with pytest.raises(BranchNotFoundError) as info:
        service_for(fake).set_upstream(make_repository(tmp_path), "gone", "origin/main")

    assert info.value.branch_name == "gone"
    assert fake.upstreams_set == []


def test_set_upstream_rejects_missing_remote_branch_without_changing_config(
    tmp_path: Path,
) -> None:
    fake = FakeGit((local("main", H1), local("dev", H2), remote("origin/main", H1)))

    with pytest.raises(UpstreamBranchNotFoundError) as info:
        service_for(fake).set_upstream(
            make_repository(tmp_path), "dev", "origin/missing"
        )

    assert info.value.upstream == "origin/missing"
    # Git не запускался: прежний upstream (если был) не очищен и не заменён.
    assert fake.upstreams_set == []


@pytest.mark.parametrize("branch", ["", "   ", "-bad", "dev@{1}"])
def test_set_upstream_validates_branch_name(tmp_path: Path, branch: str) -> None:
    fake = FakeGit((local("main", H1), remote("origin/main", H1)))

    with pytest.raises(ValueError):
        service_for(fake).set_upstream(make_repository(tmp_path), branch, "origin/main")

    assert fake.upstreams_set == []


def test_set_upstream_requires_non_empty_upstream(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1), remote("origin/main", H1)))

    with pytest.raises(ValueError):
        service_for(fake).set_upstream(make_repository(tmp_path), "main", "   ")

    assert fake.upstreams_set == []


def test_set_upstream_git_error_is_propagated_unchanged(tmp_path: Path) -> None:
    error = GitCommandError(
        128, stderr="fatal: cannot set up tracking information\n"
    )
    fake = FakeGit(
        (local("main", H1), remote("origin/main", H1)), set_upstream_error=error
    )

    with pytest.raises(GitCommandError) as info:
        service_for(fake).set_upstream(make_repository(tmp_path), "main", "origin/main")

    assert info.value is error


def test_unset_upstream_calls_port_for_selected_branch(tmp_path: Path) -> None:
    fake = FakeGit(
        (
            local("main", H1, upstream="origin/main"),
            local("dev", H2, upstream="origin/main"),
        )
    )

    service_for(fake).unset_upstream(make_repository(tmp_path), "dev")

    assert fake.upstreams_unset == ["dev"]


def test_unset_upstream_does_not_depend_on_head(tmp_path: Path) -> None:
    repository = make_repository(tmp_path, branch=None, head=H1)
    fake = FakeGit((local("main", H1, upstream="origin/main"),))

    service_for(fake).unset_upstream(repository, "main")

    assert fake.upstreams_unset == ["main"]


def test_unset_upstream_rejects_branch_without_upstream(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1),))

    with pytest.raises(UpstreamNotConfiguredError) as info:
        service_for(fake).unset_upstream(make_repository(tmp_path), "main")

    assert info.value.branch_name == "main"
    assert fake.upstreams_unset == []


def test_unset_upstream_rejects_missing_branch(tmp_path: Path) -> None:
    fake = FakeGit((local("main", H1, upstream="origin/main"),))

    with pytest.raises(BranchNotFoundError):
        service_for(fake).unset_upstream(make_repository(tmp_path), "gone")

    assert fake.upstreams_unset == []


def test_unset_upstream_git_error_is_propagated_unchanged(tmp_path: Path) -> None:
    error = GitCommandError(128, stderr="fatal: branch 'main' has no upstream\n")
    fake = FakeGit(
        (local("main", H1, upstream="origin/main"),), unset_upstream_error=error
    )

    with pytest.raises(GitCommandError) as info:
        service_for(fake).unset_upstream(make_repository(tmp_path), "main")

    assert info.value is error


# --- get_tracking_statuses (FR-BRANCH-11) ---


def test_tracking_statuses_zero_zero_are_reported_as_zero(
    tmp_path: Path,
) -> None:
    branches = (
        local("main", H1, current=True, upstream="origin/main"),
        remote("origin/main", H1),
    )
    fake = FakeGit(
        branches,
        ahead_behind={
            ("refs/remotes/origin/main", "refs/heads/main"): (0, 0)
        },
    )

    statuses = service_for(fake).get_tracking_statuses(
        make_repository(tmp_path), branches
    )

    assert statuses == {
        "main": BranchTrackingStatus(
            local_branch="main", upstream="origin/main", ahead_count=0, behind_count=0
        )
    }


def test_tracking_statuses_left_column_is_behind_and_right_is_ahead(
    tmp_path: Path,
) -> None:
    branches = (
        local("main", H1, upstream="origin/main"),
        remote("origin/main", H2),
    )
    # rev-list --left-right --count upstream...local → (behind, ahead)
    fake = FakeGit(
        branches,
        ahead_behind={("refs/remotes/origin/main", "refs/heads/main"): (3, 2)},
    )

    (status,) = service_for(fake).get_tracking_statuses(
        make_repository(tmp_path), branches
    ).values()

    assert status.ahead_count == 2
    assert status.behind_count == 3


def test_tracking_statuses_uses_full_refs_for_ambiguous_names(
    tmp_path: Path,
) -> None:
    # Локальная ветка origin/main делает короткое имя неоднозначным.
    branches = (
        local("main", H1, current=True, upstream="origin/main"),
        local("origin/main", H2),
        remote("origin/main", H3),
    )
    fake = FakeGit(branches)

    service_for(fake).get_tracking_statuses(make_repository(tmp_path), branches)

    assert fake.ahead_behind_calls == [
        ("refs/remotes/origin/main", "refs/heads/main")
    ]


def test_tracking_statuses_supports_multiple_remotes(tmp_path: Path) -> None:
    branches = (
        local("main", H1, upstream="backup/main"),
        remote("origin/main", H1),
        remote("backup/main", H2),
    )
    fake = FakeGit(branches)

    service_for(fake).get_tracking_statuses(make_repository(tmp_path), branches)

    assert fake.ahead_behind_calls == [
        ("refs/remotes/backup/main", "refs/heads/main")
    ]


def test_tracking_statuses_supports_local_upstream(tmp_path: Path) -> None:
    # branch.<имя>.remote = ".": upstream — локальная ветка.
    branches = (
        local("on-local", H1, upstream="main"),
        local("main", H2),
    )
    fake = FakeGit(branches)

    service_for(fake).get_tracking_statuses(make_repository(tmp_path), branches)

    assert fake.ahead_behind_calls == [
        ("refs/heads/main", "refs/heads/on-local")
    ]


def test_tracking_statuses_skips_remote_branches_and_branches_without_upstream(
    tmp_path: Path,
) -> None:
    branches = (
        local("main", H1, upstream="origin/main"),
        local("plain", H2),
        remote("origin/main", H1),
    )
    fake = FakeGit(branches)

    statuses = service_for(fake).get_tracking_statuses(
        make_repository(tmp_path), branches
    )

    assert list(statuses) == ["main"]
    assert len(fake.ahead_behind_calls) == 1


def test_tracking_statuses_skips_gone_upstream_but_branch_keeps_configuration(
    tmp_path: Path,
) -> None:
    branches = (local("feature", H1, upstream="origin/feature"),)
    fake = FakeGit(branches)

    statuses = service_for(fake).get_tracking_statuses(
        make_repository(tmp_path), branches
    )

    assert statuses == {}
    assert branches[0].upstream == "origin/feature"
    assert fake.ahead_behind_calls == []


def test_tracking_statuses_marks_count_failure_as_none_not_zero(
    tmp_path: Path,
) -> None:
    branches = (
        local("main", H1, upstream="origin/main"),
        remote("origin/main", H2),
    )
    fake = FakeGit(branches, ahead_behind_error=GitCommandError(128, stderr="fatal\n"))

    statuses = service_for(fake).get_tracking_statuses(
        make_repository(tmp_path), branches
    )

    assert statuses == {"main": None}


def test_tracking_statuses_skips_unborn_branch(tmp_path: Path) -> None:
    branches = (local("fresh", None, current=True, upstream="origin/main"),)
    fake = FakeGit(branches)

    statuses = service_for(fake).get_tracking_statuses(
        make_repository(tmp_path, branch="fresh", head=None), branches
    )

    assert statuses == {}
    assert fake.ahead_behind_calls == []


def test_tracking_status_rejects_negative_counts() -> None:
    with pytest.raises(ValueError):
        BranchTrackingStatus(
            local_branch="main",
            upstream="origin/main",
            ahead_count=-1,
            behind_count=0,
        )
    with pytest.raises(ValueError):
        BranchTrackingStatus(
            local_branch="main",
            upstream="origin/main",
            ahead_count=0,
            behind_count=-2,
        )


# --- Merge ---

@pytest.fixture
def merge_git():
    git = create_autospec(GitRepositoryPort, instance=True)
    git.get_head_commit.return_value = H1
    git.get_current_branch.return_value = "main"
    git.get_operation_state.return_value = None
    git.get_status.return_value = ()
    # Post-command reconciliation uses a *fresh, paired* marker/status
    # snapshot, independent from the separate pre-write checks.
    git.get_operation_state_and_changes.return_value = (None, ())
    git.is_patch_operation_writable.return_value = True
    git.get_branch_tip.return_value = H2
    return git


def test_merge_resolves_source_again_after_preflight(tmp_path, merge_git) -> None:
    repository = make_repository(tmp_path)
    service = BranchService(lambda _: merge_git)
    merge_git.get_head_commit.side_effect = [H1, H1, H3]

    service.check_merge(repository, "refs/heads/feature/dev")
    merge_git.merge_commit.assert_not_called()
    merge_git.get_branch_tip.return_value = H3
    result = service.merge(repository, "refs/heads/feature/dev")

    get_tip = call.get_branch_tip(branch_name="feature/dev", timeout=120.0)
    assert merge_git.get_branch_tip.call_args_list == [get_tip, get_tip]
    assert merge_git.mock_calls[-4:] == [
        get_tip, call.merge_commit(source_commit_hash=H3, timeout=120.0),
        call.get_operation_state_and_changes(timeout=120.0, known_changes=None), call.get_head_commit(),
    ]
    merge_git.get_operation_state_and_changes.assert_called_once_with(timeout=120.0, known_changes=None)
    assert not result.already_up_to_date and result.snapshot.state is None


@pytest.mark.parametrize("source_ref", ["", "dev", "refs/heads/", "refs/remotes/origin/dev", "refs/tags/dev"])
def test_merge_rejects_non_local_source_refs(tmp_path, merge_git, source_ref) -> None:
    service = BranchService(lambda _: merge_git)
    with pytest.raises(MergeUnavailableError, match="invalid_source"):
        service.merge(make_repository(tmp_path), source_ref)
    assert merge_git.mock_calls == []


@pytest.mark.parametrize(("method", "value", "reason"), [
    ("get_head_commit", None, "no_head"),
    ("get_current_branch", None, "detached_head"),
    ("get_current_branch", "dev", "self_merge"),
    ("get_current_branch", "other", "head_changed"),
    ("get_head_commit", H3, "head_changed"),
    ("get_status", (ChangedFile(path="x", staged_change=FileChangeType.ADDED),), "dirty_worktree"),
    ("get_status", (ChangedFile(path="x", unstaged_change=FileChangeType.MODIFIED),), "dirty_worktree"),
    ("get_status", (ChangedFile(path="x", is_untracked=True),), "dirty_worktree"),
    ("get_status", (ChangedFile(path="x", is_conflicted=True),), "dirty_worktree"),
    ("get_branch_tip", "", "invalid_source"),
    ("is_patch_operation_writable", False, "not_writable"),
])
def test_merge_revalidates_preconditions_after_preflight(
    tmp_path, merge_git, method, value, reason
) -> None:
    service = BranchService(lambda _: merge_git)
    repository = make_repository(tmp_path)
    service.check_merge(repository, "refs/heads/dev")
    getattr(merge_git, method).return_value = value

    with pytest.raises(MergeUnavailableError, match=reason):
        service.merge(repository, "refs/heads/dev")
    merge_git.merge_commit.assert_not_called()


@pytest.mark.parametrize("kind", list(GitOperationKind))
def test_merge_checks_live_operation_state(tmp_path, merge_git, kind) -> None:
    service = BranchService(lambda _: merge_git)
    repository = make_repository(tmp_path)
    service.check_merge(repository, "refs/heads/dev")
    state = GitOperationState(kind=kind)
    merge_git.get_operation_state.return_value = state

    with pytest.raises(OperationWriteBlockedError) as error:
        service.merge(repository, "refs/heads/dev")
    assert error.value.state is state
    merge_git.merge_commit.assert_not_called()


@pytest.mark.parametrize("conflict", [False, True])
def test_merge_distinguishes_command_refusal_from_merge_conflicts(
    tmp_path, merge_git, conflict
) -> None:
    repository = make_repository(tmp_path)
    service = BranchService(lambda _: merge_git)
    error = GitCommandError(1, command=("git", "merge", "--no-edit", H2))
    merge_git.merge_commit.side_effect = error
    state = GitOperationState(kind=GitOperationKind.MERGE)
    changes = (ChangedFile(path="conflict", is_conflicted=True),) if conflict else ()
    merge_git.get_operation_state_and_changes.return_value = (state, changes)

    if conflict:
        snapshot = service.merge(repository, "refs/heads/dev").snapshot
        assert snapshot.state.kind is GitOperationKind.MERGE
        assert snapshot.state.conflicted_paths == ("conflict",)
        assert not snapshot.state.can_continue and not snapshot.state.can_skip
    else:
        with pytest.raises(GitCommandError) as caught:
            service.merge(repository, "refs/heads/dev")
        assert caught.value is error
    merge_git.get_operation_state.assert_called_once_with(timeout=120.0)
    merge_git.get_status.assert_called_once_with()
    merge_git.get_operation_state_and_changes.assert_called_once_with(timeout=120.0, known_changes=None)
    assert merge_git.mock_calls[-2:] == [
        call.merge_commit(source_commit_hash=H2, timeout=120.0),
        call.get_operation_state_and_changes(timeout=120.0, known_changes=None),
    ]


def test_merge_rereads_state_and_status_after_timeout(tmp_path, merge_git) -> None:
    service = BranchService(lambda _: merge_git)
    error = GitTimeoutError(120.0, command=("git", "merge", "--no-edit", H2))
    merge_git.merge_commit.side_effect = error
    with pytest.raises(GitTimeoutError) as caught:
        service.merge(make_repository(tmp_path), "refs/heads/dev")
    assert caught.value is error
    merge_git.get_operation_state.assert_called_once_with(timeout=120.0)
    merge_git.get_status.assert_called_once_with()
    assert merge_git.mock_calls[-2:] == [
        call.merge_commit(source_commit_hash=H2, timeout=120.0),
        call.get_operation_state_and_changes(timeout=120.0, known_changes=None),
    ]
