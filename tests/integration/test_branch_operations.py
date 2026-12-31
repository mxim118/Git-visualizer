"""Integration-тесты создания и переключения локальных веток на реальном Git."""

from __future__ import annotations

import shlex
import sys
import time
from collections.abc import Callable
from pathlib import Path
from stat import S_IREAD, S_IWRITE
from threading import Event

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QMessageBox

from git_visualizer.application.errors import (
    BranchAlreadyExistsError,
    BranchInUseError,
    MergeUnavailableError,
    OperationNotAvailableError,
    OperationWriteBlockedError,
)
from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.application.services.diff_service import DiffService
from git_visualizer.application.services.git_environment_service import (
    GitEnvironmentService,
)
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.identity_service import IdentityService
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.domain.models import GitOperationKind
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitErrorKind,
    GitTimeoutError,
)
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.controllers.repository_controller import (
    RepositoryController,
)
from git_visualizer.presentation.dialogs.create_branch_dialog import (
    CreateBranchDialog,
)
from git_visualizer.presentation.windows.main_window import MainWindow

Git = Callable[..., str]
MakeRepo = Callable[..., Path]


def make_factory():
    runner = GitRunner(default_timeout=60)

    def factory(path: Path) -> GitRepository:
        return GitRepository(runner, path)

    return factory


def open_repository(path: Path):
    return RepositoryService(make_factory()).open_repository(path)


def branch_service() -> BranchService:
    return BranchService(make_factory())


def configure_author(git: Git, path: Path) -> None:
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "commit.gpgsign", "false")


def rev(git: Git, repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref).strip()


def snapshot(git: Git, repo: Path) -> tuple[str, str, str]:
    """HEAD, текущая ветка и все refs — для проверки «состояние не изменилось»."""
    return (
        rev(git, repo, "HEAD"),
        git(repo, "branch", "--show-current").strip(),
        git(repo, "for-each-ref", "--format=%(refname) %(objectname)").strip(),
    )


# --- создание ветки ---


def test_create_branch_from_current_head(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("create-head", commits=2)
    head_before = rev(git, path, "HEAD")
    repository = open_repository(path)

    branch_service().create_branch(repository, "feature/from-head")

    assert git(path, "branch", "--show-current").strip() == "feature/from-head"
    assert rev(git, path, "HEAD") == head_before
    assert git(path, "status", "--porcelain") == ""

    reopened = open_repository(path)
    branches = {branch.name: branch for branch in branch_service().get_branches(reopened)}
    assert branches["feature/from-head"].is_current
    assert branches["feature/from-head"].commit_hash == head_before
    assert not branches["main"].is_current


def test_create_branch_from_selected_commit(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("create-from-commit", commits=3)
    selected = rev(git, path, "HEAD~1")
    main_head = rev(git, path, "main")
    repository = open_repository(path)

    branch_service().create_branch(repository, "from-old", start_point=selected)

    assert git(path, "branch", "--show-current").strip() == "from-old"
    assert rev(git, path, "HEAD") == selected
    assert rev(git, path, "main") == main_head  # старая ветка не сдвинулась
    assert git(path, "status", "--porcelain") == ""


def test_create_branch_with_existing_name_keeps_state(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("create-existing", commits=1)
    git(path, "branch", "dev")
    before = snapshot(git, path)
    repository = open_repository(path)

    with pytest.raises(GitCommandError) as info:
        branch_service().create_branch(repository, "dev")

    assert info.value.kind is GitErrorKind.BRANCH_ALREADY_EXISTS
    assert snapshot(git, path) == before


# --- переключение ветки ---


def test_switch_to_existing_local_branch(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("switch-local", commits=3)
    git(path, "branch", "dev", "HEAD~1")
    target = rev(git, path, "dev")
    repository = open_repository(path)

    branch_service().switch_branch(repository, "dev")

    assert git(path, "branch", "--show-current").strip() == "dev"
    assert rev(git, path, "HEAD") == target
    assert git(path, "status", "--porcelain") == ""
    assert open_repository(path).current_branch == "dev"


def test_switch_to_missing_branch_reports_ref_not_found(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("switch-missing", commits=1)
    before = snapshot(git, path)

    with pytest.raises(GitCommandError) as info:
        branch_service().switch_branch(open_repository(path), "missing")

    assert info.value.kind is GitErrorKind.REF_NOT_FOUND
    assert snapshot(git, path) == before


# --- некорректное имя ---


@pytest.mark.parametrize(
    ("name", "expected_error"),
    [
        ("", ValueError),
        ("   ", ValueError),
        ("-bad", ValueError),
        ("feature@{1}", ValueError),
        ("bad name", GitCommandError),
        ("bad..name", GitCommandError),
        ("HEAD", GitCommandError),
        ("trailing.", GitCommandError),
        ("feature/", GitCommandError),
        ("feature.lock", GitCommandError),
    ],
)
def test_invalid_branch_name_is_rejected_and_nothing_changes(
    make_repo: MakeRepo,
    git: Git,
    name: str,
    expected_error: type[BaseException],
) -> None:
    path = make_repo("invalid-name", commits=1)
    before = snapshot(git, path)

    with pytest.raises(expected_error) as info:
        branch_service().create_branch(open_repository(path), name)

    if isinstance(info.value, GitCommandError):
        assert info.value.kind is GitErrorKind.INVALID_BRANCH_NAME
    assert snapshot(git, path) == before
    assert git(path, "status", "--porcelain") == ""


# --- переименование локальной ветки (FR-BRANCH-12) ---


def upstream_of(git: Git, repo: Path, branch: str) -> str:
    return git(
        repo,
        "for-each-ref",
        "--format=%(upstream:short)",
        f"refs/heads/{branch}",
    ).strip()


def test_rename_current_branch_keeps_head_and_upstream(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("rename-current", commits=2)
    configure_author(git, path)
    git(path, "branch", "dev", "HEAD~1")
    # Upstream — другая локальная ветка: Git запрещает ветке отслеживать саму себя.
    git(path, "branch", "--set-upstream-to=dev", "main")
    head_before = rev(git, path, "HEAD")

    branch_service().rename_branch(open_repository(path), "main", "renamed")

    assert git(path, "branch", "--show-current").strip() == "renamed"
    assert rev(git, path, "HEAD") == head_before
    refs = git(path, "for-each-ref", "--format=%(refname)").splitlines()
    assert "refs/heads/main" not in refs
    assert rev(git, path, "refs/heads/renamed") == head_before
    assert upstream_of(git, path, "renamed") == "dev"
    assert git(path, "config", "branch.renamed.remote").strip() == "."
    assert git(path, "status", "--porcelain") == ""


def test_rename_non_current_branch_keeps_head_and_upstream(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("rename-non-current", commits=2)
    configure_author(git, path)
    git(path, "branch", "feature", "HEAD~1")
    git(path, "branch", "--set-upstream-to=main", "feature")
    head_before = rev(git, path, "HEAD")
    feature_before = rev(git, path, "feature")

    branch_service().rename_branch(open_repository(path), "feature", "feature/renamed")

    assert git(path, "branch", "--show-current").strip() == "main"
    assert rev(git, path, "HEAD") == head_before
    refs = git(path, "for-each-ref", "--format=%(refname)").splitlines()
    assert "refs/heads/feature" not in refs
    assert rev(git, path, "refs/heads/feature/renamed") == feature_before
    assert upstream_of(git, path, "feature/renamed") == "main"
    assert git(path, "status", "--porcelain") == ""


def test_rename_branch_to_occupied_name_changes_nothing(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("rename-occupied", commits=1)
    git(path, "branch", "dev")
    git(path, "branch", "taken")
    before = snapshot(git, path)
    dev_before = rev(git, path, "dev")

    with pytest.raises(BranchAlreadyExistsError) as info:
        branch_service().rename_branch(open_repository(path), "dev", "taken")

    assert info.value.branch_name == "taken"
    assert snapshot(git, path) == before
    assert rev(git, path, "dev") == dev_before


@pytest.mark.parametrize("new_name", ["bad name", "bad..name", "trailing."])
def test_rename_branch_to_invalid_name_changes_nothing(
    make_repo: MakeRepo, git: Git, new_name: str
) -> None:
    path = make_repo("rename-invalid", commits=1)
    before = snapshot(git, path)

    with pytest.raises(GitCommandError) as info:
        branch_service().rename_branch(open_repository(path), "main", new_name)

    assert info.value.kind is GitErrorKind.INVALID_BRANCH_NAME
    assert snapshot(git, path) == before


# --- безопасное удаление локальной ветки (FR-BRANCH-13) ---


def test_delete_merged_branch_succeeds_and_keeps_other_refs(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("delete-merged", commits=2)
    configure_author(git, path)
    git(path, "switch", "-q", "-c", "feature")
    (path / "feature.txt").write_text("feature\n", encoding="utf-8")
    git(path, "add", "--", "feature.txt")
    git(path, "commit", "-q", "-m", "feature")
    git(path, "switch", "-q", "main")
    git(path, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    head_before = rev(git, path, "HEAD")
    main_before = rev(git, path, "main")

    branch_service().delete_branch(open_repository(path), "feature")

    assert "refs/heads/feature" not in git(
        path, "for-each-ref", "--format=%(refname)"
    )
    assert git(path, "branch", "--show-current").strip() == "main"
    assert rev(git, path, "HEAD") == head_before
    assert rev(git, path, "refs/heads/main") == main_before
    assert git(path, "status", "--porcelain") == ""


def test_delete_unmerged_branch_is_refused_without_force(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("delete-unmerged", commits=1)
    configure_author(git, path)
    git(path, "switch", "-q", "-c", "feature")
    (path / "feature.txt").write_text("feature\n", encoding="utf-8")
    git(path, "add", "--", "feature.txt")
    git(path, "commit", "-q", "-m", "feature")
    feature_before = rev(git, path, "feature")
    git(path, "switch", "-q", "main")
    before = snapshot(git, path)

    with pytest.raises(GitCommandError) as info:
        branch_service().delete_branch(open_repository(path), "feature")

    assert info.value.kind is GitErrorKind.BRANCH_NOT_MERGED
    assert snapshot(git, path) == before
    assert rev(git, path, "refs/heads/feature") == feature_before
    assert git(path, "status", "--porcelain") == ""


def test_delete_current_branch_is_blocked_before_git(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("delete-current", commits=1)
    before = snapshot(git, path)

    with pytest.raises(BranchInUseError) as info:
        branch_service().delete_branch(open_repository(path), "main")

    assert info.value.branch_name == "main"
    assert snapshot(git, path) == before


def test_delete_branch_checked_out_in_another_worktree_is_refused(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("delete-worktree", commits=1)
    git(path, "branch", "feature")
    worktree = path.parent / "delete-worktree-wt"
    git(path, "worktree", "add", "-q", str(worktree), "feature")
    before = snapshot(git, path)
    feature_before = rev(git, path, "feature")

    with pytest.raises(GitCommandError) as info:
        branch_service().delete_branch(open_repository(path), "feature")

    assert info.value.kind is GitErrorKind.BRANCH_IN_USE
    assert snapshot(git, path) == before
    assert rev(git, path, "refs/heads/feature") == feature_before


# --- безопасность рабочей директории ---


def make_conflicting_branches(git: Git, path: Path) -> str:
    """Ветки main и other по-разному меняют один файл; возвращает hash other."""
    configure_author(git, path)
    git(path, "switch", "-q", "-c", "other")
    (path / "file0.txt").write_text("other version\n", encoding="utf-8")
    git(path, "commit", "-q", "-am", "other version")
    other_head = rev(git, path, "HEAD")
    git(path, "switch", "-q", "main")
    (path / "file0.txt").write_text("main version\n", encoding="utf-8")
    git(path, "commit", "-q", "-am", "main version")
    (path / "file0.txt").write_text("dirty worktree\n", encoding="utf-8")
    return other_head


def test_switch_refuses_when_local_changes_would_be_overwritten(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("switch-dirty", commits=1)
    make_conflicting_branches(git, path)
    before = snapshot(git, path)
    status_before = git(path, "status", "--porcelain")

    with pytest.raises(GitCommandError) as info:
        branch_service().switch_branch(open_repository(path), "other")

    assert info.value.kind is GitErrorKind.DIRTY_WORKTREE
    assert snapshot(git, path) == before
    status_after = git(path, "status", "--porcelain")
    assert status_after == status_before
    assert status_after.splitlines() == [" M file0.txt"]
    assert (path / "file0.txt").read_text(encoding="utf-8") == "dirty worktree\n"


def test_create_from_selected_commit_refuses_without_creating_branch(
    make_repo: MakeRepo, git: Git
) -> None:
    path = make_repo("create-dirty", commits=1)
    other_head = make_conflicting_branches(git, path)
    before = snapshot(git, path)
    status_before = git(path, "status", "--porcelain")

    with pytest.raises(GitCommandError) as info:
        branch_service().create_branch(
            open_repository(path), "from-other", start_point=other_head
        )

    assert info.value.kind is GitErrorKind.DIRTY_WORKTREE
    # git switch -c создаёт ref только после успешной проверки рабочей директории:
    # ветки нет, HEAD и изменения на месте.
    assert "refs/heads/from-other" not in git(path, "for-each-ref")
    assert snapshot(git, path) == before
    status_after = git(path, "status", "--porcelain")
    assert status_after == status_before
    assert status_after.splitlines() == [" M file0.txt"]
    assert (path / "file0.txt").read_text(encoding="utf-8") == "dirty worktree\n"


# --- GUI-поток: панель веток, обновление HEAD/графа/refs/Changes ---


def build_controller() -> RepositoryController:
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


def wait_until(
    qt_app,
    predicate: Callable[[], bool],
    *,
    timeout: float = 15.0,
) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("условие не выполнилось за отведённое время")
        qt_app.processEvents()
        time.sleep(0.01)
    qt_app.processEvents()


def open_window(
    qt_app,
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    settings,
) -> MainWindow:
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(path)
    )
    window = MainWindow(build_controller(), settings)
    window.start_screen.open_button.click()
    wait_until(qt_app, lambda: window.workspace_page.workspace_data is not None)
    return window


def test_gui_creates_and_switches_branch_and_refreshes_graph_refs_changes(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    path = make_repo("gui-branches", commits=2)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    panel = window.workspace_page.branches_panel
    seen: list[object] = []
    try:
        def fill_dialog() -> None:
            dialog = window.findChild(CreateBranchDialog) or qt_app.activeModalWidget()
            seen.append(dialog)
            if dialog is None:
                return
            dialog.name_edit.setText("feature/gui")
            dialog.accept()

        QTimer.singleShot(0, fill_dialog)
        panel.create_button.click()
        assert len(seen) == 1
        assert isinstance(seen[0], CreateBranchDialog)

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.workspace_data.repository.current_branch
            == "feature/gui",
        )

        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.current_branch == "feature/gui"
        head = rev(git, path, "HEAD")
        assert data.repository.head_commit == head
        assert any(
            branch.name == "feature/gui" and branch.is_current
            for branch in data.branches
        )
        assert window.workspace_page.graph_view.commit_count == 2
        assert any(
            label.name == "feature/gui"
            for label in data.ref_labels[data.repository.head_commit]
        )
        wait_until(qt_app, lambda: not window.workspace_page.changes_panel.changes)

        assert panel.select_branch("main")
        panel.switch_branch_action.trigger()

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.workspace_data.repository.current_branch
            == "main",
        )
        data = window.workspace_page.workspace_data
        assert data is not None
        assert git(path, "branch", "--show-current").strip() == "main"
        assert any(
            label.name == "main"
            for label in data.ref_labels[data.repository.head_commit]
        )
        assert window.workspace_page.graph_view.commit_count == 2
        wait_until(qt_app, lambda: not window.workspace_page.changes_panel.changes)
    finally:
        window.close()


def test_gui_creates_branch_from_selected_commit(
    qt_app, make_repo: MakeRepo, git: Git, monkeypatch: pytest.MonkeyPatch, app_settings
) -> None:
    path = make_repo("gui-branch-from-commit", commits=3)
    selected = rev(git, path, "HEAD~1")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    panel = window.workspace_page.branches_panel
    dialog_state: dict[str, object] = {}
    try:
        assert window.workspace_page.graph_view.select_commit(
            selected, emit_signal=True
        )

        def fill_dialog() -> None:
            dialog = window.findChild(CreateBranchDialog) or qt_app.activeModalWidget()
            if dialog is None:
                return
            dialog_state["checkbox_enabled"] = (
                dialog.from_commit_checkbox.isEnabled()
            )
            dialog_state["checkbox_text"] = dialog.from_commit_checkbox.text()
            dialog.from_commit_checkbox.setChecked(True)
            dialog.name_edit.setText("from-selected")
            dialog.accept()

        QTimer.singleShot(0, fill_dialog)
        panel.create_button.click()
        assert dialog_state["checkbox_enabled"] is True
        assert selected[:7] in str(dialog_state["checkbox_text"])

        wait_until(
            qt_app,
            lambda: window.workspace_page.workspace_data is not None
            and window.workspace_page.workspace_data.repository.current_branch
            == "from-selected",
        )
        data = window.workspace_page.workspace_data
        assert data is not None
        assert data.repository.head_commit == selected
        assert rev(git, path, "HEAD") == selected
        assert rev(git, path, "main") != selected
        assert any(
            branch.name == "from-selected" and branch.is_current
            for branch in data.branches
        )
        assert window.workspace_page.graph_view.commit_count == 3
        wait_until(qt_app, lambda: not window.workspace_page.changes_panel.changes)
    finally:
        window.close()


# --- R040-06 Merge ---

MERGE_SOURCE = "feature/side"
MERGE_SOURCE_REF = f"refs/heads/{MERGE_SOURCE}"


def make_merge_case(make_repo: MakeRepo, git: Git, case: str) -> tuple[Path, str, str]:
    path = make_repo(f"merge-{case}")
    configure_author(git, path)
    git(path, "checkout", "-qb", MERGE_SOURCE)
    if case == "rename-delete":
        git(path, "mv", "file0.txt", "side.txt")
    elif case == "delete-rename":
        git(path, "rm", "file0.txt")
    elif case == "rename-rename":
        git(path, "mv", "file0.txt", "side.txt")
    else:
        file = "file0.txt" if case == "conflict" else "from side.txt"
        (path / file).write_text("side", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "source change")
    source_tip = rev(git, path, "HEAD")
    git(path, "checkout", "-q", "main")
    if case == "rename-delete":
        git(path, "rm", "file0.txt")
    elif case in ("delete-rename", "rename-rename"):
        git(path, "mv", "file0.txt", "main.txt")
    elif case in ("diverged", "conflict"):
        file = "file0.txt" if case == "conflict" else "from main.txt"
        (path / file).write_text("main", encoding="utf-8")
    if case != "fast-forward":
        git(path, "add", "-A")
        git(path, "commit", "-qm", "target change")
    return path, source_tip, rev(git, path, "HEAD")


@pytest.mark.parametrize("case", ["fast-forward", "diverged"])
def test_merge_updates_only_target_and_reports_already_up_to_date(make_repo, git, case):
    path, source, before = make_merge_case(make_repo, git, case)
    repository = open_repository(path)
    service = branch_service()

    result = service.merge(repository, MERGE_SOURCE_REF)
    head = rev(git, path, "HEAD")
    assert result.snapshot.state is None and not result.snapshot.changes
    assert not result.already_up_to_date
    assert (path / "from side.txt").read_text(encoding="utf-8") == "side"
    assert git(path, "branch", "--show-current").strip() == "main"
    assert rev(git, path, MERGE_SOURCE_REF) == source
    if case == "fast-forward":
        assert head == source
        assert git(path, "rev-list", "--parents", "-1", "HEAD").split() == [head, before]
    else:
        assert head not in (before, source)
        assert git(path, "rev-list", "--parents", "-1", "HEAD").split() == [head, before, source]

    before_repeat = snapshot(git, path)
    result = service.merge(open_repository(path), MERGE_SOURCE_REF)
    assert result.already_up_to_date and result.snapshot.state is None
    assert snapshot(git, path) == before_repeat


def test_merge_refuses_unrelated_histories_without_modifying_repository(make_repo, git):
    path = make_repo("merge-unrelated")
    configure_author(git, path)
    unrelated = git(path, "commit-tree", "HEAD^{tree}", "-m", "unrelated root").strip()
    git(path, "branch", MERGE_SOURCE, unrelated)
    saved_refs = snapshot(git, path)
    saved_index = git(path, "ls-files", "--stage")
    saved_file = (path / "file0.txt").read_bytes()
    repository = open_repository(path)

    with pytest.raises(GitCommandError) as error:
        branch_service().merge(repository, MERGE_SOURCE_REF)
    assert "refusing to merge unrelated histories" in error.value.stderr

    assert snapshot(git, path) == saved_refs
    assert git(path, "ls-files", "--stage") == saved_index
    assert (path / "file0.txt").read_bytes() == saved_file
    current = GitOperationService(make_factory()).get_snapshot(repository)
    assert current.state is None and not current.changes


def test_merge_does_not_resolve_missing_local_source_via_other_refs(make_repo, git):
    path = make_repo("merge-missing")
    git(path, "tag", MERGE_SOURCE_REF)
    git(path, "update-ref", f"refs/remotes/{MERGE_SOURCE}", "HEAD")
    repository = open_repository(path)
    service = branch_service()
    saved_refs = snapshot(git, path)

    with pytest.raises(GitCommandError):
        service.merge(repository, MERGE_SOURCE_REF)
    with pytest.raises(MergeUnavailableError, match="self_merge"):
        service.merge(repository, "refs/heads/main")
    with pytest.raises(MergeUnavailableError, match="invalid_source"):
        service.merge(repository, f"refs/remotes/{MERGE_SOURCE}")
    assert snapshot(git, path) == saved_refs


@pytest.mark.parametrize(("guard", "reason"), [
    ("detached", "detached_head"),
    ("unborn", "no_head"),
    ("staged", "dirty_worktree"),
    ("unstaged", "dirty_worktree"),
    ("untracked", "dirty_worktree"),
    ("read-only", "not_writable"),
])
def test_merge_rechecks_repository_after_preflight(make_repo, git, guard, reason):
    path, source, before = make_merge_case(make_repo, git, "fast-forward")
    repository = open_repository(path)
    service = branch_service()
    service.check_merge(repository, MERGE_SOURCE_REF)
    index = path / ".git" / "index"
    if guard == "detached":
        git(path, "checkout", "-q", "--detach")
    elif guard == "unborn":
        git(path, "symbolic-ref", "HEAD", "refs/heads/unborn")
    elif guard == "read-only":
        index.chmod(S_IREAD)
    elif guard == "untracked":
        (path / "untracked.txt").touch()
    else:
        (path / "file0.txt").write_text("edited", encoding="utf-8")
        if guard == "staged":
            git(path, "add", "file0.txt")
    try:
        if guard == "read-only" and GitRepository(GitRunner(), path).is_patch_operation_writable():
            pytest.skip("This process can still write to the read-only index")
        with pytest.raises(MergeUnavailableError, match=reason):
            service.merge(repository, MERGE_SOURCE_REF)
        assert rev(git, path, "refs/heads/main") == before
        assert rev(git, path, MERGE_SOURCE_REF) == source
        assert not (path / "from side.txt").exists()
    finally:
        if guard == "read-only":
            index.chmod(S_IREAD | S_IWRITE)


@pytest.mark.parametrize(("case", "paths"), [
    ("rename-delete", {"side.txt"}),
    ("delete-rename", {"main.txt"}),
    ("rename-rename", {"file0.txt", "main.txt", "side.txt"}),
])
def test_merge_rename_conflicts_use_common_resolution(make_repo, git, case, paths):
    path, source, before = make_merge_case(make_repo, git, case)
    repository = open_repository(path)
    service = branch_service()
    operations = GitOperationService(make_factory())

    result = service.merge(repository, MERGE_SOURCE_REF)
    state = result.snapshot.state
    assert state.kind is GitOperationKind.MERGE
    assert set(state.conflicted_paths) == paths
    assert state.can_abort and not state.can_continue and not state.can_skip
    for change in result.snapshot.changes:
        if change.is_conflicted:
            assert change.old_path == (None if case == "rename-rename" else "file0.txt")
    with pytest.raises(OperationWriteBlockedError):
        service.merge(repository, MERGE_SOURCE_REF)
    with pytest.raises(OperationNotAvailableError):
        operations.skip_operation(repository)
    assert rev(git, path, "HEAD") == before

    for index, name in enumerate(sorted(paths), start=1):
        (path / name).write_text("resolved", encoding="utf-8")
        marked = operations.mark_resolved(repository, name)
        assert marked.resolved
        assert marked.snapshot.state.can_continue == (index == len(paths))

    completed = operations.continue_operation(repository)
    assert completed.state is None and not completed.changes
    assert git(path, "rev-list", "--parents", "-1", "HEAD").split()[1:] == [before, source]
    assert rev(git, path, MERGE_SOURCE_REF) == source


def test_merge_timeout_from_post_merge_hook_reports_changed_head(
    make_repo, git, monkeypatch
):
    path, source, before = make_merge_case(make_repo, git, "fast-forward")
    hooks = path / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "post-merge"
    # MinGit provides sh for hooks but not the standalone coreutils sleep.
    # The test interpreter gives the hook the same real delay on both Git versions.
    python = shlex.quote(Path(sys.executable).as_posix())
    hook.write_bytes(f"#!/bin/sh\nexec {python} -I -S -B -c 'import time; time.sleep(15)'\n".encode("utf-8"))
    hook.chmod(0o755)
    monkeypatch.setattr(
        "git_visualizer.application.services.branch_service.DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS",
        3.0,
    )
    repository = open_repository(path)

    with pytest.raises(GitTimeoutError) as error:
        branch_service().merge(repository, MERGE_SOURCE_REF)
    assert error.value.timeout == 3.0
    assert error.value.command[-3:] == ("merge", "--no-edit", source)

    assert before != source and rev(git, path, "HEAD") == source
    assert rev(git, path, MERGE_SOURCE_REF) == source
    current = GitOperationService(make_factory()).get_snapshot(repository)
    assert current.state is None and not current.changes


def merge_menu_action(window: MainWindow, monkeypatch: pytest.MonkeyPatch):
    panel = window.workspace_page.branches_panel
    # Правая кнопка на source, пока в дереве выбрана текущая ветка.
    assert panel.select_branch(MERGE_SOURCE)
    source_item = panel.tree.currentItem()
    assert panel.select_branch("main")
    actions = []
    monkeypatch.setattr(panel, "_exec_menu", lambda menu, _position: actions.extend(menu.actions()))
    panel._show_context_menu(panel.tree.visualItemRect(source_item).center())
    assert panel.selected_branch.ref_name == MERGE_SOURCE_REF
    return next(action for action in actions if action.objectName() == "branches_merge_action")


def assert_merge_workspace(window: MainWindow, head: str, source: str) -> None:
    data = window.workspace_page.workspace_data
    assert data.repository.head_commit == head and data.repository.current_branch == "main"
    assert {head, source} <= {commit.hash for commit in data.commits}
    assert any(label.full_name == "refs/heads/main" for label in data.ref_labels[head])
    assert any(label.full_name == MERGE_SOURCE_REF for label in data.ref_labels[source])
    branches = {branch.name: branch for branch in data.branches}
    assert branches["main"].is_current and branches["main"].commit_hash == head
    assert not branches[MERGE_SOURCE].is_current and branches[MERGE_SOURCE].commit_hash == source
    assert window.workspace_page.graph_view.select_commit(head)


def test_gui_merge_confirmation_live_tip_and_already_up_to_date(
    qt_app, make_repo, git, monkeypatch, app_settings
):
    path, old_tip, before = make_merge_case(make_repo, git, "fast-forward")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    window.show()
    controller = window._controller
    prompts, errors, outcomes = [], [], []
    new_tip = None
    controller.operation_action_succeeded.connect(outcomes.append)
    monkeypatch.setattr(window, "_show_error", lambda _title, error, **_kwargs: errors.append(error))

    def confirm(box):
        nonlocal new_tip
        assert box.defaultButton() == box.button(QMessageBox.StandardButton.No)
        prompts.append((box.text(), box.informativeText()))
        if len(prompts) == 1:
            return QMessageBox.StandardButton.No
        if len(prompts) == 2:
            new_tip = git(path, "commit-tree", f"{old_tip}^{{tree}}", "-p", old_tip, "-m", "updated tip").strip()
            git(path, "update-ref", MERGE_SOURCE_REF, new_tip, old_tip)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    try:
        wait_until(qt_app, lambda: not controller.active_task_names())
        action = merge_menu_action(window, monkeypatch)
        assert action.text() == "Слить в текущую ветку" and action.isEnabled()
        action.trigger()
        wait_until(qt_app, lambda: not controller.active_task_names())
        assert len(prompts) == 1 and not outcomes and not errors
        assert MERGE_SOURCE in prompts[0][0] and "main" in prompts[0][0]
        assert "fast-forward" in prompts[0][1] and "коммита слияния" in prompts[0][1]
        assert rev(git, path, "HEAD") == before

        action.trigger()
        wait_until(qt_app, lambda: not controller.active_task_names())
        assert new_tip not in (None, before, old_tip)
        assert rev(git, path, "HEAD") == new_tip
        assert_merge_workspace(window, new_tip, new_tip)
        assert window.workspace_page.changes_panel.is_clean
        assert not errors

        merge_menu_action(window, monkeypatch).trigger()
        wait_until(qt_app, lambda: not controller.active_task_names())
        assert outcomes == ["merge", "merge-up-to-date"]
        assert rev(git, path, "HEAD") == new_tip
        assert_merge_workspace(window, new_tip, new_tip)
        assert "уже содержит все коммиты" in window.statusBar().currentMessage()
    finally:
        window.close()


@pytest.mark.parametrize("finish_action", ["continue", "abort"])
def test_gui_merge_conflict_uses_changes_panel_workflow(
    qt_app, make_repo, git, monkeypatch, app_settings, finish_action
):
    path, source, before = make_merge_case(make_repo, git, "conflict")
    window = open_window(qt_app, path, monkeypatch, app_settings)
    window.show()
    controller = window._controller
    panel = window.workspace_page.changes_panel
    dialog = window.operation_dialog
    errors, abort_commands, prompts = [], [], []
    original = GitRepository.abort_operation

    def abort(self, *, kind, timeout):
        abort_commands.append((kind, timeout))
        return original(self, kind=kind, timeout=timeout)

    def confirm(box):
        assert box.defaultButton() == box.button(QMessageBox.StandardButton.No)
        prompts.append(box.detailedText())
        # При Abort сначала отменяем подтверждение, затем принимаем.
        if len(prompts) == 2:
            return QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(GitRepository, "abort_operation", abort)
    monkeypatch.setattr(QMessageBox, "exec", confirm)
    monkeypatch.setattr(window, "_show_error", lambda _title, error, **_kwargs: errors.append(error))
    try:
        wait_until(qt_app, lambda: not controller.active_task_names())
        merge_menu_action(window, monkeypatch).trigger()
        wait_until(qt_app, lambda: not controller.active_task_names())
        assert not errors
        assert window.workspace_page.operation_button.isVisible() and dialog.isVisible()
        assert panel.operation_state.kind is GitOperationKind.MERGE
        assert panel.operation_state.conflicted_paths == ("file0.txt",)
        assert not dialog.continue_operation_button.isEnabled()
        assert dialog.skip_operation_button.isHidden()
        assert_merge_workspace(window, before, source)

        # Другой write и новый Merge блокируются свежим operation state.
        assert controller.create_branch("blocked")
        wait_until(qt_app, lambda: not controller.active_task_names())
        assert isinstance(errors.pop(), OperationWriteBlockedError)
        assert controller.merge(MERGE_SOURCE_REF)
        wait_until(qt_app, lambda: not controller.active_task_names())
        assert isinstance(errors.pop(), OperationWriteBlockedError)

        (path / "file0.txt").write_text("resolved", encoding="utf-8")
        if finish_action == "continue":
            dialog.conflicts_tree.setCurrentItem(dialog.conflicts_tree.topLevelItem(0))
            dialog.mark_resolved_button.click()
            wait_until(qt_app, lambda: dialog.continue_operation_button.isEnabled())
            dialog.continue_operation_button.click()
        else:
            dialog.abort_operation_button.click()
            assert not abort_commands and panel.operation_state.kind is GitOperationKind.MERGE
            dialog.abort_operation_button.click()

        wait_until(qt_app, lambda: not controller.active_task_names())
        head = rev(git, path, "HEAD")
        assert_merge_workspace(window, head, source)
        assert panel.operation_state is None and panel.is_clean
        assert panel.operation_button.isHidden() and window.workspace_page.operation_button.isHidden() and not dialog.isVisible()
        assert rev(git, path, MERGE_SOURCE_REF) == source and not errors
        if finish_action == "continue":
            assert git(path, "rev-list", "--parents", "-1", "HEAD").split() == [head, before, source]
            assert (path / "file0.txt").read_text(encoding="utf-8") == "resolved"
        else:
            assert abort_commands == [(GitOperationKind.MERGE, 120.0)]
            assert "git merge --abort" in prompts[-1]
            assert head == before
            assert (path / "file0.txt").read_text(encoding="utf-8") == "main"
    finally:
        window.close()


@pytest.mark.parametrize("mode", ["completed", "conflicted", "stale"])
def test_gui_merge_timeout_refreshes_or_rejects_stale_session(
    qt_app, make_repo, git, monkeypatch, app_settings, mode
):
    path, source, before = make_merge_case(
        make_repo, git, "conflict" if mode == "conflicted" else "fast-forward"
    )
    other = make_repo("other") if mode == "stale" else None
    entered, finish = Event(), Event()
    original = GitRepository.merge_commit
    timeout_error = GitTimeoutError(120.0, command=("git", "merge", "--no-edit", source))

    def merge_then_timeout(self, *, source_commit_hash, timeout):
        assert timeout == 120.0 and source_commit_hash == source
        entered.set()
        assert finish.wait(15)
        try:
            original(self, source_commit_hash=source_commit_hash, timeout=timeout)
        except GitCommandError:
            assert mode == "conflicted"
        if mode != "conflicted":
            (path / "external.txt").touch()
        raise timeout_error

    monkeypatch.setattr(GitRepository, "merge_commit", merge_then_timeout)
    window = open_window(qt_app, path, monkeypatch, app_settings)
    window.show()
    controller = window._controller
    errors, reloaded = [], []
    monkeypatch.setattr(window, "_confirm_operation", lambda _prompt: True)
    monkeypatch.setattr(window, "_show_error", lambda _title, error, **_kwargs: errors.append(error))
    controller.repository_loaded.connect(lambda data: reloaded.append(data.repository.path))
    try:
        wait_until(qt_app, lambda: not controller.active_task_names())
        merge_menu_action(window, monkeypatch).trigger()
        wait_until(qt_app, entered.is_set)
        assert not controller.stage_files(("file0.txt",))
        assert not controller.merge(MERGE_SOURCE_REF)
        if other is not None:
            controller.open_repository(str(other))
            wait_until(qt_app, lambda: other in reloaded)
        finish.set()
        wait_until(qt_app, lambda: not controller.active_task_names())
        state = controller.operation_state

        if other is not None:
            assert reloaded == [other] and not errors
            assert state is None and not controller.changes
            assert rev(git, path, "HEAD") == source
        else:
            assert reloaded == [path] and errors == [timeout_error]
            if mode == "conflicted":
                assert_merge_workspace(window, before, source)
                assert state.kind is GitOperationKind.MERGE
                assert state.conflicted_paths == ("file0.txt",)
                assert window.workspace_page.operation_button.isVisible()
            else:
                assert_merge_workspace(window, source, source)
                assert state is None
                assert [change.path for change in controller.changes] == ["external.txt"]
    finally:
        finish.set()
        window.close()
