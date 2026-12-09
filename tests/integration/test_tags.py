"""Теги на реальном Git: lightweight/annotated, удаление, Push, Fetch, история."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from time import monotonic, sleep

import pytest

from git_visualizer.application.errors import (
    InvalidTagMessageError,
    InvalidTagNameError,
    TagAlreadyExistsError,
    TagNotFoundError,
)
from git_visualizer.application.services.branch_service import (
    BranchService,
    build_ref_labels,
)
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


def make_factory():
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def open_repository(path: Path):
    return RepositoryService(make_factory()).open_repository(path)


def tag_service() -> TagService:
    return TagService(make_factory())


def remote_service() -> RemoteService:
    return RemoteService(make_factory())


def configure_author(git: Git, path: Path) -> None:
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


def rev(git: Git, repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).strip()


def commit_file(
    git: Git, repo: Path, content: str, message: str, *, name: str = "file0.txt"
) -> str:
    (repo / name).write_text(content, encoding="utf-8")
    git(repo, "add", "--", name)
    git(repo, "commit", "-q", "-m", message)
    return rev(git, repo, "HEAD")


def make_bare_remote(tmp_path: Path, git: Git, name: str = "remote.git") -> Path:
    path = tmp_path / name
    git(tmp_path, "init", "--bare", "-q", str(path))
    return path


def clone_local(
    tmp_path: Path,
    git: Git,
    remote: Path,
    *,
    name: str = "local",
) -> Path:
    local = tmp_path / name
    # У bare-remote HEAD по умолчанию смотрит на master, а публикуется main:
    # без -b main клон остался бы на пустой (unborn) ветке master.
    git(tmp_path, "clone", "-q", "-b", "main", str(remote), str(local))
    configure_author(git, local)
    return local


def local_repo_without_tags(
    tmp_path: Path, git: Git, remote: Path, *, name: str
) -> Path:
    """Локальный репозиторий с origin и только веткой main, без тегов.

    ``git clone`` по умолчанию приносит теги remote (и объекты, на которые они
    указывают), поэтому для проверки Fetch Tags создаётся пустой репозиторий и
    получается только main. Тогда недостижимый из веток тег действительно
    отсутствует локально до Fetch.
    """
    local = tmp_path / name
    local.mkdir()
    git(local, "init", "-q")
    git(local, "symbolic-ref", "HEAD", "refs/heads/main")
    git(local, "remote", "add", "origin", str(remote))
    git(local, "fetch", "-q", "origin", "refs/heads/main")
    git(local, "checkout", "-q", "-B", "main", "FETCH_HEAD")
    configure_author(git, local)
    assert refs(git, local, "refs/tags") == []
    return local


def refs(git: Git, repo: Path, *args: str) -> list[str]:
    return git(repo, "for-each-ref", "--format=%(refname)", *args).split()


# --- FR-TAG-01: список ---


def test_get_tags_returns_lightweight_and_annotated_with_peeled_target(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=1)
    head = rev(git, repo, "HEAD")
    configure_author(git, repo)
    git(repo, "tag", "light")
    git(repo, "tag", "-a", "-m", "Release one", "ann")

    tags = {tag.name: tag for tag in tag_service().get_tags(open_repository(repo))}

    assert set(tags) == {"light", "ann"}
    assert tags["light"].is_annotated is False
    assert tags["light"].object_hash == head
    assert tags["light"].target_commit_hash == head
    assert tags["ann"].is_annotated is True
    assert tags["ann"].object_hash != head
    assert tags["ann"].target_commit_hash == head
    assert tags["ann"].subject == "Release one"


def test_get_tags_keeps_tag_on_non_commit_without_target(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=1)
    tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
    git(repo, "tag", "tree-tag", tree)

    (tag,) = tag_service().get_tags(open_repository(repo))

    assert tag.name == "tree-tag"
    assert tag.target_commit_hash is None


# --- FR-TAG-02/03: создание ---


def test_create_lightweight_and_annotated_tags_point_to_selected_commit(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=2)
    configure_author(git, repo)
    target = rev(git, repo, "HEAD~1")
    service = tag_service()
    repository = open_repository(repo)

    service.create_lightweight_tag(repository, "light", target)
    service.create_annotated_tag(repository, "ann", target, "Annotation\n")

    assert rev(git, repo, "refs/tags/light") == target
    assert rev(git, repo, "refs/tags/ann^{}") == target
    assert git(repo, "cat-file", "-t", "refs/tags/light").strip() == "commit"
    assert git(repo, "cat-file", "-t", "refs/tags/ann").strip() == "tag"


def test_annotated_message_is_saved_verbatim(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)
    message = "Subject line\n\n  indented body\n\ttabbed\n\nlast line without newline"

    tag_service().create_annotated_tag(
        open_repository(repo), "release", rev(git, repo, "HEAD"), message
    )

    raw = git(repo, "cat-file", "-p", "refs/tags/release")
    stored = raw.split("\n\n", 1)[1]
    assert stored == message


def test_existing_tag_name_is_not_overwritten(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo(commits=2)
    configure_author(git, repo)
    old = rev(git, repo, "HEAD~1")
    new = rev(git, repo, "HEAD")
    git(repo, "tag", "v1", old)

    with pytest.raises(TagAlreadyExistsError):
        tag_service().create_lightweight_tag(open_repository(repo), "v1", new)

    assert rev(git, repo, "refs/tags/v1") == old


def test_annotated_tag_requires_message_before_git(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)

    with pytest.raises(InvalidTagMessageError):
        tag_service().create_annotated_tag(
            open_repository(repo), "empty", rev(git, repo, "HEAD"), "  \n\t "
        )

    assert "refs/tags/empty" not in refs(git, repo, "refs/tags")


def test_invalid_tag_name_is_rejected_without_git_tag(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=1)
    head = rev(git, repo, "HEAD")

    with pytest.raises(InvalidTagNameError):
        tag_service().create_lightweight_tag(open_repository(repo), "bad..name", head)

    assert refs(git, repo, "refs/tags") == []


def test_create_tag_on_missing_commit_reports_ref_not_found(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)

    with pytest.raises(GitCommandError) as info:
        tag_service().create_lightweight_tag(
            open_repository(repo), "v1", "b" * 40
        )

    assert info.value.kind is GitErrorKind.REF_NOT_FOUND
    assert refs(git, repo, "refs/tags") == []


# --- FR-TAG-04: удаление локального ---


def test_delete_local_tag_changes_only_selected_ref(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)
    head = rev(git, repo, "HEAD")
    git(repo, "tag", "v1")
    git(repo, "tag", "v2")

    tag_service().delete_tag(open_repository(repo), "v1")

    assert refs(git, repo, "refs/tags") == ["refs/tags/v2"]
    assert rev(git, repo, "HEAD") == head
    assert rev(git, repo, "refs/tags/v2") == head


def test_delete_missing_local_tag_keeps_refs(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)
    git(repo, "tag", "v1")

    with pytest.raises(TagNotFoundError):
        tag_service().delete_tag(open_repository(repo), "missing")

    assert refs(git, repo, "refs/tags") == ["refs/tags/v1"]


# --- FR-HIST-08 / FR-GRAPH-12 ---


def test_history_and_labels_include_tags_but_not_stash(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=2)
    configure_author(git, repo)
    head = rev(git, repo, "HEAD")
    git(repo, "tag", "v1")
    (repo / "file0.txt").write_text("changed\n", encoding="utf-8")
    git(repo, "stash", "push", "-q")
    factory = make_factory()
    repository = open_repository(repo)

    page = HistoryService(factory).get_history(repository)
    labels = build_ref_labels(
        repository,
        BranchService(factory).get_branches(repository),
        tag_service().get_tags(repository),
    )

    assert "refs/tags/v1" in page.commits[0].refs
    assert "refs/stash" not in page.commits[0].refs
    assert [label.full_name for label in labels[head]] == [
        "refs/heads/main",
        "refs/tags/v1",
    ]


def test_tag_on_commit_outside_loaded_page_does_not_expand_page(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=6)
    configure_author(git, repo)
    oldest = git(repo, "rev-list", "--max-parents=0", "HEAD").strip()
    git(repo, "tag", "old", oldest)
    factory = make_factory()
    repository = open_repository(repo)

    page = HistoryService(factory).get_history(repository, limit=2)

    assert len(page.commits) == 2
    assert page.has_more is True
    assert oldest not in {commit.hash for commit in page.commits}


def test_multiple_refs_on_one_commit_keep_their_order(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)
    head = rev(git, repo, "HEAD")
    git(repo, "tag", "v2")
    git(repo, "tag", "v1")
    repository = open_repository(repo)

    labels = build_ref_labels(
        repository,
        BranchService(make_factory()).get_branches(repository),
        tag_service().get_tags(repository),
    )

    assert [label.full_name for label in labels[head]] == [
        "refs/heads/main",
        "refs/tags/v1",
        "refs/tags/v2",
    ]


def test_detached_head_refs_order(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo(commits=2)
    configure_author(git, repo)
    head = rev(git, repo, "HEAD")
    git(repo, "tag", "v1")
    git(repo, "checkout", "-q", "--detach", "HEAD")
    repository = open_repository(repo)

    labels = build_ref_labels(
        repository,
        BranchService(make_factory()).get_branches(repository),
        tag_service().get_tags(repository),
    )

    assert [label.full_name for label in labels[head]] == [
        "HEAD",
        "refs/heads/main",
        "refs/tags/v1",
    ]


# --- FR-TAG-05: Push одного тега ---


def test_push_only_selected_tag(make_repo: MakeRepo, tmp_path: Path, git: Git) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)
    remote = make_bare_remote(tmp_path, git)
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "tag", "v1")
    git(repo, "tag", "v2")
    repository = open_repository(repo)

    result = remote_service().push_tag(repository, "origin", "v1")

    assert result.operation == "push-tag"
    assert result.tag == "v1"
    assert refs(git, remote, "refs/tags") == ["refs/tags/v1"]


def test_push_tag_requires_existing_local_tag(
    make_repo: MakeRepo, tmp_path: Path, git: Git
) -> None:
    repo = make_repo(commits=1)
    configure_author(git, repo)
    remote = make_bare_remote(tmp_path, git)
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "tag", "v1")
    local_before = rev(git, repo, "refs/tags/v1")

    with pytest.raises(TagNotFoundError):
        remote_service().push_tag(open_repository(repo), "origin", "missing")

    assert rev(git, repo, "refs/tags/v1") == local_before
    assert refs(git, remote, "refs/tags") == []


# --- FR-TAG-06: Fetch tags ---


def _seed_remote_with_unreachable_tag(
    tmp_path: Path, git: Git, make_repo: MakeRepo
) -> tuple[Path, Path]:
    seed = make_repo("seed", commits=1)
    configure_author(git, seed)
    remote = make_bare_remote(tmp_path, git)
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-q", "origin", "main")
    git(seed, "switch", "-q", "-c", "side")
    commit_file(git, seed, "side\n", "side commit", name="side.txt")
    side_hash = rev(git, seed, "HEAD")
    git(seed, "tag", "side-tag", side_hash)
    git(seed, "switch", "-q", "main")
    # Публикуем только тег: коммит не достижим из полученных веток.
    git(seed, "push", "-q", "origin", "refs/tags/side-tag")
    return seed, remote


def test_plain_fetch_does_not_get_unreachable_tag(
    tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    _seed, remote = _seed_remote_with_unreachable_tag(tmp_path, git, make_repo)
    local = local_repo_without_tags(
        tmp_path, git, remote, name="plain-local"
    )
    assert "refs/tags/side-tag" not in refs(git, local, "refs/tags")

    result = remote_service().fetch(open_repository(local), "origin")

    assert result.operation == "fetch"
    assert "refs/tags/side-tag" not in refs(git, local, "refs/tags")


def test_explicit_fetch_tags_gets_all_remote_tags(
    tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    _seed, remote = _seed_remote_with_unreachable_tag(tmp_path, git, make_repo)
    local = local_repo_without_tags(
        tmp_path, git, remote, name="tags-local"
    )
    assert "refs/tags/side-tag" not in refs(git, local, "refs/tags")

    result = remote_service().fetch(open_repository(local), "origin", tags=True)

    assert result.operation == "fetch-tags"
    assert "refs/tags/side-tag" in refs(git, local, "refs/tags")


def test_fetch_tags_conflict_keeps_local_tag(
    tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    seed = make_repo("conflict-seed", commits=1)
    configure_author(git, seed)
    remote = make_bare_remote(tmp_path, git)
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-q", "-u", "origin", "main")
    git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
    git(seed, "tag", "v1")
    git(seed, "push", "-q", "origin", "refs/tags/v1")
    local = clone_local(tmp_path, git, remote, name="conflict-local")
    own_commit = commit_file(git, local, "own\n", "own commit", name="own.txt")
    git(local, "tag", "-d", "v1")
    git(local, "tag", "v1", own_commit)

    with pytest.raises(GitCommandError) as info:
        remote_service().fetch(open_repository(local), "origin", tags=True)

    assert info.value.kind is GitErrorKind.TAG_FETCH_CONFLICT
    assert rev(git, local, "refs/tags/v1") == own_commit
    # Обычный Fetch по-прежнему работает и локальный тег не перезаписывает.
    remote_service().fetch(open_repository(local), "origin")
    assert rev(git, local, "refs/tags/v1") == own_commit


# --- FR-TAG-07 / R020-IT-31: удаление тега на remote ---


def test_delete_remote_tag_removes_only_selected_ref_r020_it_31(
    tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    repo = make_repo("tag-delete", commits=2)
    configure_author(git, repo)
    remote = make_bare_remote(tmp_path, git)
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "tag", "v1")
    git(repo, "tag", "v2")
    git(repo, "push", "-q", "origin", "refs/tags/v1", "refs/tags/v2")
    git(repo, "push", "-q", "-u", "origin", "main")
    local_commit = rev(git, repo, "refs/tags/v1")
    local_v2 = rev(git, repo, "refs/tags/v2")
    branch_before = rev(git, repo, "refs/heads/main")

    result = remote_service().delete_remote_tag(
        open_repository(repo), "origin", "v1"
    )

    assert result.operation == "delete-tag"
    assert result.tag == "v1"
    # R020-IT-31: на bare remote пропал только выбранный tag ref.
    assert refs(git, remote, "refs/tags") == ["refs/tags/v2"]
    assert refs(git, remote, "refs/heads") == ["refs/heads/main"]
    # Локальный тег и остальные теги/ветки не изменились.
    assert refs(git, repo, "refs/tags") == ["refs/tags/v1", "refs/tags/v2"]
    assert rev(git, repo, "refs/tags/v1") == local_commit
    assert rev(git, repo, "refs/tags/v2") == local_v2
    assert rev(git, repo, "refs/heads/main") == branch_before


def test_delete_missing_remote_tag_keeps_everything(
    tmp_path: Path, git: Git, make_repo: MakeRepo
) -> None:
    repo = make_repo("missing-remote-tag", commits=1)
    configure_author(git, repo)
    remote = make_bare_remote(tmp_path, git)
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "tag", "v1")
    local_before = rev(git, repo, "refs/tags/v1")

    # Git может ответить на удаление отсутствующего ref как на идемпотентный
    # успех (он уже отсутствует) либо как на ошибку «remote ref does not exist»;
    # в обоих случаях локальные и серверные refs не должны измениться.
    try:
        result = remote_service().delete_remote_tag(
            open_repository(repo), "origin", "v1"
        )
    except GitCommandError as error:
        assert error.kind is GitErrorKind.TAG_NOT_FOUND
    else:
        assert result.operation == "delete-tag"
        assert result.tag == "v1"

    assert rev(git, repo, "refs/tags/v1") == local_before
    assert refs(git, remote, "refs/tags") == []


# --- GUI: секция тегов и удаление с подтверждением ---


def wait_until(qt_app, predicate: Callable[[], bool], *, timeout: float = 20.0) -> None:
    deadline = monotonic() + timeout
    while not predicate():
        if monotonic() > deadline:
            raise AssertionError("условие не выполнилось за отведённое время")
        qt_app.processEvents()
        sleep(0.01)
    qt_app.processEvents()


def build_controller():
    from git_visualizer.application.services.changes_service import ChangesService
    from git_visualizer.application.services.commit_service import CommitService
    from git_visualizer.application.services.diff_service import DiffService
    from git_visualizer.application.services.git_environment_service import (
        GitEnvironmentService,
    )
    from git_visualizer.application.services.graph_service import GraphService
    from git_visualizer.application.services.identity_service import IdentityService
    from git_visualizer.application.services.operation_service import GitOperationService
    from git_visualizer.presentation.controllers.repository_controller import (
        RepositoryController,
    )

    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return RepositoryController(
        repository_service=RepositoryService(factory),
        history_service=HistoryService(factory),
        branch_service=BranchService(factory),
        tag_service=TagService(factory),
        graph_service=GraphService(),
        diff_service=DiffService(factory),
        changes_service=ChangesService(factory),
        commit_service=CommitService(factory),
        operation_service=GitOperationService(factory),
        remote_service=RemoteService(factory),
        identity_service=IdentityService(factory),
        git_environment_service=GitEnvironmentService(runner),
    )


def test_gui_tags_section_graph_and_local_delete(
    qt_app, tmp_path: Path, git: Git, make_repo: MakeRepo, monkeypatch, app_settings
) -> None:
    from PySide6.QtWidgets import QFileDialog

    from git_visualizer.presentation.windows.main_window import MainWindow

    repo = make_repo("gui-tags", commits=1)
    configure_author(git, repo)
    git(repo, "tag", "v1")
    git(repo, "tag", "-a", "-m", "Release", "v2")
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(repo)
    )
    window = MainWindow(build_controller(), app_settings)
    shown: list[tuple[str, BaseException]] = []
    monkeypatch.setattr(
        window, "_show_error", lambda title, exc, **kwargs: shown.append((title, exc))
    )
    try:
        window.start_screen.open_button.click()
        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and len(window.workspace_page.workspace_data.tags) == 2,
        )
        panel = window.workspace_page.branches_panel
        assert panel.tree.topLevelItem(2).text(0) == "Теги"
        assert [panel.tree.topLevelItem(2).child(i).text(0) for i in range(2)] == [
            "v1",
            "v2  (annotated)",
        ]
        texts = [
            item.label.text
            for item in window.workspace_page.graph_view.scene().items()
            if hasattr(item, "label")
        ]
        assert "v1 (tag)" in texts
        assert "v2 (tag)" in texts

        monkeypatch.setattr(window, "_confirm_delete_tag", lambda tag: True)
        assert panel.select_tag("v1")
        panel.delete_tag_action.trigger()

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and [tag.name for tag in window.workspace_page.workspace_data.tags]
            == ["v2"],
        )
        assert refs(git, repo, "refs/tags") == ["refs/tags/v2"]
        assert window.statusBar().currentMessage() == "Тег «v1» удалён."
        assert shown == []
    finally:
        window.close()
